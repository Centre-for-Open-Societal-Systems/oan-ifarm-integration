"""Master Data locations (region > zone > woreda > kebele), as the registry holds them.

The registry stores a farmer's location as Master Data codes plus the code hierarchy, so a kebele
code from iFarm is resolved to its full chain here. The geography is read once and cached.
"""
import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from ..config import Settings

_logger = logging.getLogger(__name__)
LEVELS = ("REGION", "ZONE", "WOREDA", "KEBELE")


@dataclass(frozen=True)
class GeoUnit:
    level: str  # region / zone / woreda / kebele
    code: str
    name: str | None
    parent: str | None


class MasterDataUnavailable(Exception):
    pass


def _text(value):
    if isinstance(value, dict):  # translated names: {"en": ..}
        return value.get("en") or value.get("en_US") or next(iter(value.values()), None)
    return value


class MasterData:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self._transport = transport
        self._units: dict[str, GeoUnit] = {}
        self._loaded_at = 0.0
        self._token: tuple[str, float] | None = None
        self._lock = asyncio.Lock()

    async def _bearer(self, client: httpx.AsyncClient) -> dict:
        s = self.settings
        if not (s.master_data_token_url and s.master_data_client_id):
            return {}
        if self._token and self._token[1] > time.time():
            return {"Authorization": f"Bearer {self._token[0]}"}
        response = await client.post(s.master_data_token_url, data={
            "grant_type": "client_credentials", "client_id": s.master_data_client_id,
            "client_secret": s.master_data_client_secret or ""})
        if response.status_code != 200:
            raise MasterDataUnavailable(f"Master Data token: HTTP {response.status_code} {response.text[:200]}")
        body = response.json()
        self._token = (body["access_token"], time.time() + int(body.get("expires_in", 300)) - 30)
        return {"Authorization": f"Bearer {self._token[0]}"}

    async def _call(self, client: httpx.AsyncClient, path: str, payload: dict):
        request = {"request_header": {"sender_app_mnemonic": "gen2-ifarm", "sender_app_url": "gen2-ifarm",
                                      "request_id": str(uuid.uuid4()),
                                      "request_timestamp": datetime.now(timezone.utc).isoformat()},
                   "request_body": {"request_payload": payload}}
        response = await client.post(path, json=request, headers=await self._bearer(client))
        if response.status_code != 200:
            raise MasterDataUnavailable(f"Master Data {path}: HTTP {response.status_code} {response.text[:200]}")
        body = response.json()
        header = body.get("response_header") or {}
        if header.get("response_status") == "ERROR":
            raise MasterDataUnavailable(f"Master Data {path}: {header.get('response_error_message')}")
        return (body.get("response_body") or {}).get("response_payload", body)

    async def _load(self):
        units: dict[str, GeoUnit] = {}
        try:
            async with httpx.AsyncClient(base_url=self.settings.master_data_url, timeout=60.0,
                                         transport=self._transport) as client:
                levels = await self._call(client, "/geo/get_all_geo_levels", {})
                levels = levels.get("geo_levels", levels) if isinstance(levels, dict) else levels
                by_mnemonic = {str(lv.get("level_mnemonic")).upper(): lv.get("level_id") for lv in levels}
                for level in LEVELS:
                    if by_mnemonic.get(level) is None:
                        raise MasterDataUnavailable(f"Master Data has no {level} level")
                    values = await self._call(client, "/geo/get_geo_level_values", {"level_id": by_mnemonic[level]})
                    if isinstance(values, dict):
                        values = values.get("geo_level_values") or values.get("level_values") or []
                    for v in values:
                        code = str(v.get("level_value_id"))
                        name = _text(v.get("level_value_name") or v.get("level_value_mnemonic") or v.get("name"))
                        parent = v.get("parent_level_value_id")
                        # level as the registry writes it in geo_code_hierarchy_json: lowercase,
                        # which its search template and derived fields match.
                        units[f"{level}:{code}"] = GeoUnit(level.lower(), code, name, str(parent) if parent else None)
        except httpx.HTTPError as exc:
            raise MasterDataUnavailable(f"Master Data not reachable: {exc}") from exc
        self._units, self._loaded_at = units, time.time()
        _logger.info("Loaded %s Master Data locations", len(units))

    async def _ensure(self):
        if self._units and time.time() - self._loaded_at < self.settings.geo_cache_seconds:
            return
        async with self._lock:
            if not self._units or time.time() - self._loaded_at >= self.settings.geo_cache_seconds:
                await self._load()

    async def kebele(self, code: str) -> GeoUnit | None:
        await self._ensure()
        return self._units.get(f"KEBELE:{code}")

    async def chain(self, kebele_code: str) -> list[GeoUnit] | None:
        """[region, zone, woreda, kebele] for a kebele code, or None if unknown."""
        await self._ensure()
        unit = self._units.get(f"KEBELE:{kebele_code}")
        if unit is None:
            return None
        chain = [unit]
        for level in ("WOREDA", "ZONE", "REGION"):
            parent = self._units.get(f"{level}:{chain[0].parent}") if chain[0].parent else None
            if parent is None:
                break
            chain.insert(0, parent)
        return chain

    async def kebeles_named(self, name: str) -> list[GeoUnit]:
        await self._ensure()
        wanted = " ".join(name.split()).lower()
        return [u for k, u in self._units.items() if k.startswith("KEBELE:") and
                " ".join((u.name or "").split()).lower() == wanted]
