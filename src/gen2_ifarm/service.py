"""iFarm operations on the Gen2 Farmer Registry, through its Partner API.

create  -> signed intake (POST /partner/ingest_data, data model IFARM_TO_FARMER_INTAKE); the registry
           makes a "Farmer registration" intake that staff approve, then the farmer gets an FR- id.
check   -> DCI search by FAN / Farmer ID (registered farmers) + this service's ledger (sent, not yet approved).
pull    -> DCI expression search by the kebele's Master Data code, optionally changed since a time.
"""
import hashlib
import logging
from datetime import datetime, timezone

from . import ledger as L
from .config import Settings
from .mapping import MappingError, build_record, digits, full_name
from .registry.master_data import MasterData
from .registry.partner_api import PartnerApi, RegistryRefused, RegistryUnavailable, canonical
from .schemas import (CheckResponse, CreateRequest, CreateResponse, ExistingFarmer, Kebele, LandCertificate, LandOut,
                      PulledFarmer, PullRequest, PullResponse, SubmissionStatus)

_logger = logging.getLogger(__name__)
STATE_LABELS = {"ACTIVE": "Active", "INACTIVE": "Inactive", "ARCHIVED": "Archived"}


class NotFound(Exception):
    pass


class BadRequest(Exception):
    pass


class Conflict(Exception):
    pass


def _reference(record: dict) -> dict:
    """The farmer_reference block of a DCI search record (templates/farmer_dci_search_response.j2)."""
    return record.get("farmer_reference") or {}


class IFarmService:
    def __init__(self, settings: Settings, partner: PartnerApi, master: MasterData, ledger: L.Ledger):
        self.settings, self.partner, self.master, self.ledger = settings, partner, master, ledger

    # ---------- check ----------

    async def _registered(self, fan: str | None, farmer_id: str | None) -> list[ExistingFarmer]:
        found: dict[str, ExistingFarmer] = {}
        for id_type, value, label in (("FAN", fan, "national_fan"), ("FARMER_ID", farmer_id, "farmer_id")):
            if not value:
                continue
            records, _ = await self.partner.search("idtype-value", {"type": id_type, "value": value}, page_size=5)
            for record in records:
                ref = _reference(record)
                key = ref.get("farmer_id") or ref.get("source_record_id")
                name = " ".join(filter(None, [ref.get("first_name"), ref.get("middle_name"), ref.get("last_name")]))
                if key in found:
                    found[key].matched_by.append(label)
                else:
                    found[key] = ExistingFarmer(farmer_id=ref.get("farmer_id"), full_name=name.upper() or None,
                                                national_fan=ref.get("fan") or ref.get("fin"), state="registered",
                                                matched_by=[label])
        return list(found.values())

    async def check(self, req: CreateRequest) -> CheckResponse:
        fan = digits(req.national_fan)
        matches = await self._registered(fan, req.farmer_id)
        if fan:
            for sub in await self.ledger.open_by_fan(fan):
                matches.append(ExistingFarmer(full_name=sub.full_name, national_fan=sub.national_fan, state="pending",
                                              matched_by=["national_fan"], submission_id=sub.id))
        if not matches:
            return CheckResponse(exists=False, message="Farmer does not exist")
        names = ", ".join(f"{m.full_name} ({m.state})" for m in matches)
        return CheckResponse(exists=True, message=f"Farmer already exists: {names}", matches=matches)

    # ---------- create ----------

    async def create(self, req: CreateRequest, requested_by: str | None) -> CreateResponse:
        if req.import_source and req.import_source.strip().upper() != "IFARM":
            raise BadRequest(f"Invalid import_source '{req.import_source}': this channel's source is IFARM")
        chain = await self.master.chain(req.kebele)
        if chain is None:
            raise NotFound(f"Kebele '{req.kebele}' not found in the registry's Master Data")
        codes_by_level = {u.level.upper(): u.code for u in chain}
        for level, given in (("REGION", req.region), ("ZONE", req.zone), ("WOREDA", req.woreda)):
            if given and given != codes_by_level.get(level):
                raise BadRequest(f"{level.lower()} '{given}' does not match kebele '{req.kebele}', which is in "
                                 f"{level.lower()} {codes_by_level.get(level)}")
        land_kebeles = {}
        for land in req.lands or []:
            if land.land_kebele and land.land_kebele.lower() != "other":
                unit = await self.master.kebele(land.land_kebele)
                if unit:
                    land_kebeles[land.land_kebele] = unit
        try:
            record = build_record(req, chain, land_kebeles)
        except MappingError as exc:
            raise BadRequest(str(exc)) from exc

        fan = digits(req.national_fan)
        existing = await self._registered(fan, None) if fan else []
        if fan:
            existing += [ExistingFarmer(full_name=s.full_name, national_fan=fan, state="pending",
                                        matched_by=["national_fan"], submission_id=s.id)
                         for s in await self.ledger.open_by_fan(fan)]
        if existing:
            m = existing[0]
            raise Conflict(f"Farmer already exists: {m.full_name} ({m.state}"
                           f"{', ' + m.farmer_id if m.farmer_id else ''}"
                           f"{', submission ' + str(m.submission_id) if m.submission_id else ''})")

        digest = hashlib.sha256(canonical(record)).hexdigest()[:12]
        async with self.ledger.session() as s, s.begin():
            sub = L.Submission(message_id="pending", status=L.SEND_FAILED, national_fan=fan, full_name=full_name(req),
                               kebele=req.kebele, record=record, requested_by=requested_by)
            s.add(sub)
            await s.flush()
            sub.message_id = f"ifarm:{sub.id}:{digest}"
        await self._send(sub.id)
        sub = await self._get(sub.id)
        if sub.status == L.REFUSED:
            raise BadRequest(f"The registry refused the farmer: {sub.error}")
        note = ("farmer_id is assigned by the registry when the intake is approved" if req.farmer_id else None)
        message = ("Farmer sent to the Farmer Registry; it is registered when the intake is approved"
                   if sub.status == L.SENT else
                   "Farmer saved; the registry is unavailable, the send is retried automatically")
        return CreateResponse(message=message, submission_id=sub.id, status=sub.status,
                              correlation_id=sub.correlation_id, message_id=sub.message_id, note=note)

    async def _get(self, submission_id: int) -> L.Submission:
        async with self.ledger.session() as s:
            sub = await s.get(L.Submission, submission_id)
            if sub is None:
                raise NotFound(f"Submission {submission_id} not found")
            return sub

    async def _send(self, submission_id: int):
        sub = await self._get(submission_id)
        status, error, correlation = L.SENT, None, sub.correlation_id
        try:
            correlation = await self.partner.ingest(sub.record, sub.message_id)
        except RegistryRefused as exc:
            status, error = L.REFUSED, str(exc)
        except RegistryUnavailable as exc:
            status, error = L.SEND_FAILED, str(exc)
        async with self.ledger.session() as s, s.begin():
            row = await s.get(L.Submission, submission_id)
            row.status, row.error, row.correlation_id = status, error, correlation
            row.attempts = (row.attempts or 0) + 1
        _logger.info("Submission %s %s %s", submission_id, status, error or correlation)

    # ---------- status ----------

    async def status(self, submission_id: int) -> SubmissionStatus:
        sub = await self._get(submission_id)
        if sub.status in (L.SENT, L.APPROVED) and sub.national_fan:
            await self._refresh(sub)
            sub = await self._get(submission_id)
        return SubmissionStatus(submission_id=sub.id, status=sub.status, national_fan=sub.national_fan,
                                full_name=sub.full_name, kebele=sub.kebele, correlation_id=sub.correlation_id,
                                farmer_id=sub.farmer_id, error=sub.error, created_at=sub.created_at,
                                updated_at=sub.updated_at)

    async def _refresh(self, sub: L.Submission):
        """A sent farmer is registered once the registry's partner search finds its FAN."""
        try:
            found = await self._registered(sub.national_fan, None)
        except RegistryUnavailable:
            return
        if found:
            farmer_id = found[0].farmer_id
            async with self.ledger.session() as s, s.begin():
                row = await s.get(L.Submission, sub.id)
                row.farmer_id = farmer_id
                row.status = L.REGISTERED if farmer_id and farmer_id.startswith("FR-") else L.APPROVED

    async def background_pass(self):
        for sub in await self.ledger.due_for_retry():
            await self._send(sub.id)
        for sub in await self.ledger.sent():
            if sub.national_fan:
                await self._refresh(sub)

    # ---------- pull ----------

    async def _kebeles(self, req: PullRequest) -> list[Kebele]:
        if req.kebele_code:
            unit = await self.master.kebele(req.kebele_code)
            if unit is None:
                raise NotFound(f"No kebele found with code '{req.kebele_code}'")
            if req.kebele_name and " ".join(req.kebele_name.split()).lower() != " ".join((unit.name or "").split()).lower():
                raise NotFound(f"No kebele found with code '{req.kebele_code}' and name '{req.kebele_name}'")
            return [Kebele(code=unit.code, name=unit.name)]
        units = await self.master.kebeles_named(req.kebele_name)
        if not units:
            raise NotFound(f"No kebele found with name '{req.kebele_name}'")
        return [Kebele(code=u.code, name=u.name) for u in units]

    async def pull(self, req: PullRequest) -> PullResponse:
        sync_datetime = datetime.now(timezone.utc).replace(tzinfo=None)
        kebeles = await self._kebeles(req)
        conditions = [{"geo_lowest_level_value_id": {"$in": [k.code for k in kebeles]}},
                      {"record_status": {"$in": ["ACTIVE", "INACTIVE"]}}]
        if req.last_sync_datetime:
            conditions.append({"last_approved_at": {"$gt": req.last_sync_datetime.isoformat()}})
        query = {"type": "expression", "value": {"expression": {"query": {"$and": conditions}}}}
        records = await self.partner.search_all("expression", query, self.settings.pull_page_size,
                                                sort=[{"attribute_name": "functional_record_id", "sort_order": "asc"}])
        results = [self._pulled(_reference(r)) for r in records]
        await self._split_other_land_kebeles(results)
        return PullResponse(kebeles=kebeles, last_sync_datetime=req.last_sync_datetime, sync_datetime=sync_datetime,
                            total=len(results), results=results)

    async def _split_other_land_kebeles(self, farmers: list[PulledFarmer]):
        """The registry keeps a land's kebele as text: a Master Data kebele (stored by name), or the
        name typed when the kebele isn't in the list. The latter is iFarm's other_land_kebele."""
        known: dict[str, bool] = {}
        for farmer in farmers:
            for land in farmer.lands:
                value = land.land_kebele
                if not value:
                    continue
                if value not in known:
                    known[value] = bool(await self.master.kebele(value) or await self.master.kebeles_named(value))
                if not known[value]:
                    land.other_land_kebele, land.land_kebele = value, None

    @staticmethod
    def _phone(number):
        """As iFarm shows numbers (0911...): the registry keeps the 9 national digits."""
        number = str(number or "")
        return "0" + number if len(number) == 9 and number.isdigit() else (number or None)

    @staticmethod
    def _pulled(ref: dict) -> PulledFarmer:
        phones = ref.get("phones") or []
        primary = next((p for p in phones if p.get("is_primary")), phones[0] if phones else None)
        secondary = next((p for p in phones if p is not primary), None)
        name = " ".join(filter(None, [ref.get("first_name"), ref.get("middle_name"), ref.get("last_name")]))
        lands = []
        for land in ref.get("lands") or []:
            other = None
            kebele = land.get("land_kebele")
            lands.append(LandOut(
                land_uuid=land.get("land_uuid"),
                land_ownership=land.get("ownership_type"),
                land_kebele=kebele, other_land_kebele=other,
                land_id=land.get("land_id"),
                total_land_area=land.get("area_in_hectare") if land.get("area_in_hectare") is not None else land.get("land_size"),
                land_certificate=LandCertificate(document_id=land.get("certificate_storage_id"),
                                                 provided=land.get("certificate_provided"))
                if land.get("certificate_storage_id") or land.get("certificate_provided") is not None else None,
            ))
        status = ref.get("record_status")
        return PulledFarmer(
            id=ref.get("source_record_id"), farmer_id=ref.get("farmer_id"), fan=ref.get("fan") or ref.get("fin"),
            name=name.upper() or None, gender=ref.get("gender"), marital_status=ref.get("marital_status"),
            family_size=ref.get("family_size"),
            region=ref.get("region_name"), region_code=ref.get("region_id"),
            zone=ref.get("zone_name"), zone_code=ref.get("zone_id"),
            woreda=ref.get("woreda_name"), woreda_code=ref.get("woreda_id"),
            kebele=ref.get("kebele_name"), kebele_code=ref.get("kebele_id") or ref.get("geo_lowest_level_value_id"),
            primary_phone=IFarmService._phone((primary or {}).get("phone_number")),
            secondary_phone=IFarmService._phone((secondary or {}).get("phone_number")),
            active=status == "ACTIVE", state=status, state_label=STATE_LABELS.get(status, status),
            first_name=ref.get("first_name"), father_name=ref.get("middle_name"), grandfather_name=ref.get("last_name"),
            first_name_amharic=ref.get("first_name_amharic"), father_name_amharic=ref.get("father_name_amharic"),
            grandfather_name_amharic=ref.get("grandfather_name_amharic"),
            is_household_head=ref.get("is_household_head"), import_source=ref.get("import_source"),
            approved_at=ref.get("approved_at"), lands=lands,
        )
