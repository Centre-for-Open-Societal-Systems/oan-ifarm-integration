"""The Farmer Registry Partner API: signed intake (POST /partner/ingest_data) and DCI search
(POST /dci/sync/search). The partner proves who it is by signing with the key registered for it
in Partner Management; there is no bearer token.
"""
import hashlib
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx
import jwt

from ..config import Settings

_logger = logging.getLogger(__name__)
SIGNATURE_LIFETIME = 300  # the registry refuses exp - iat > 300


class RegistryRefused(Exception):
    """The registry answered with a final refusal (REQ-* codes): resending won't help."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


class RegistryUnavailable(Exception):
    """The registry couldn't be reached or failed: safe to resend the same message later."""


def canonical(message: Any) -> bytes:
    return json.dumps(message, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def private_key(settings: Settings) -> str:
    return settings.signing_private_key_pem.replace("\\n", "\n")


def sign(settings: Settings, message: dict, message_id: str) -> dict:
    """The signed envelope: {signature, header, message} (docs/pula-intake.md, docs/ifarm-intake.md)."""
    now = int(time.time())
    claims = {
        "iss": settings.sender_id,
        "iat": now,
        "exp": now + SIGNATURE_LIFETIME,
        "message_id": message_id,
        "body_sha256": hashlib.sha256(canonical(message)).hexdigest(),
    }
    signature = jwt.encode(claims, private_key(settings), algorithm="RS256", headers={"kid": settings.signing_kid})
    return {
        "signature": signature,
        "header": {"message_id": message_id, "sender_id": settings.sender_id, "signature_algorithm": "RS256"},
        "message": message,
    }


def intake_message(record: dict) -> dict:
    return {"search_response": [{"data": {"reg_type": "Farmer", "reg_record_type": "Farmer", "reg_records": [record]}}]}


def _error(body: Any) -> tuple[str, str] | None:
    if not isinstance(body, dict):
        return None
    errors = body.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0] or {}
        return str(first.get("code") or ""), str(first.get("message") or "")
    message = body.get("message") if isinstance(body.get("message"), dict) else {}
    error = message.get("error") or {}
    if error.get("code"):
        return str(error["code"]), str(error.get("message") or "")
    header = body.get("response_header") or {}
    if header.get("response_status") == "ERROR":
        return str(header.get("response_error_code") or ""), str(header.get("response_error_message") or "")
    return None


def _correlation_id(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    message = body.get("message") if isinstance(body.get("message"), dict) else {}
    return (message.get("correlation_id")
            or ((body.get("response_body") or {}).get("response_payload") or {}).get("correlation_id"))


class PartnerApi:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.settings.partner_api_url, timeout=self.settings.registry_timeout_seconds,
                                 transport=self._transport)

    async def ingest(self, record: dict, message_id: str) -> str:
        """Send one farmer intake; returns the registry's correlation id. The same message_id is
        accepted once: a resend returns the first answer."""
        envelope = sign(self.settings, intake_message(record), message_id)
        try:
            async with self._client() as client:
                response = await client.post("/partner/ingest_data",
                                             params={"data_model": self.settings.intake_data_model}, json=envelope)
        except httpx.HTTPError as exc:
            raise RegistryUnavailable(f"Partner API not reachable: {exc}") from exc
        try:
            body = response.json()
        except ValueError:
            body = None
        error = _error(body)
        if error:
            code, text = error
            if code.startswith("REQ-") or response.status_code == 401:
                raise RegistryRefused(code or str(response.status_code), text)
            raise RegistryUnavailable(f"{code}: {text}")
        if response.status_code == 401:
            raise RegistryRefused("401", "the registry refused the signature (partner, key or clock)")
        if response.status_code != 200:
            raise RegistryUnavailable(f"Partner API answered HTTP {response.status_code}")
        correlation_id = _correlation_id(body)
        if not correlation_id:
            raise RegistryUnavailable(f"Partner API answer without a correlation id: {str(body)[:300]}")
        return correlation_id

    async def search(self, query_type: str, query: dict, *, page: int = 1, page_size: int = 100,
                     sort: list | None = None) -> tuple[list[dict], int]:
        """DCI sync search on the Farmer register: (records, total_count)."""
        now = datetime.now(timezone.utc).isoformat()
        criteria = {"reg_type": "Farmer", "reg_record_type": "Farmer", "query_type": query_type, "query": query,
                    "pagination": {"page_size": page_size, "page_number": page}}
        if sort:
            criteria["sort"] = sort
        header = {"version": "1.0.0", "message_id": str(uuid.uuid4()), "message_ts": now, "action": "search",
                  "sender_id": self.settings.sender_id, "receiver_id": self.settings.receiver_id}
        message = {"transaction_id": str(uuid.uuid4()),
                   "search_request": [{"reference_id": str(uuid.uuid4()), "search_criteria": criteria}]}
        # Detached signature over {header, message}, checked when the registry enables signature validation.
        signature = jwt.encode({"iss": self.settings.sender_id, "iat": int(time.time()),
                                "exp": int(time.time()) + SIGNATURE_LIFETIME,
                                "body_sha256": hashlib.sha256(canonical({"header": header, "message": message})).hexdigest()},
                               private_key(self.settings), algorithm="RS256", headers={"kid": self.settings.signing_kid})
        try:
            async with self._client() as client:
                response = await client.post("/dci/sync/search",
                                             json={"signature": signature, "header": header, "message": message})
        except httpx.HTTPError as exc:
            raise RegistryUnavailable(f"Partner API not reachable: {exc}") from exc
        if response.status_code != 200:
            raise RegistryUnavailable(f"DCI search answered HTTP {response.status_code}: {response.text[:300]}")
        body = response.json()
        status = ((body.get("header") or {}).get("status") or "").lower()
        if status == "rjct":
            raise RegistryUnavailable(f"DCI search rejected: {json.dumps(body.get('header'))[:400]}")
        results = (body.get("message") or {}).get("search_response") or []
        if not results:
            return [], 0
        first = results[0]
        if (first.get("status") or "").lower() == "rjct":
            raise RegistryUnavailable(f"DCI search rejected: {first.get('status_reason_message') or first}")
        data = first.get("data") or {}
        records = data.get("reg_records") or []
        total = ((first.get("pagination") or data.get("pagination") or {}).get("total_count"))
        return records, int(total if total is not None else len(records))

    async def search_all(self, query_type: str, query: dict, page_size: int, sort: list | None = None) -> list[dict]:
        """Every page of a search (no limit)."""
        records, page = [], 1
        while True:
            batch, total = await self.search(query_type, query, page=page, page_size=page_size, sort=sort)
            records.extend(batch)
            if not batch or len(records) >= total or len(batch) < page_size:
                return records
            page += 1
