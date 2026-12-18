"""Client for the Meest Office (24.meest.com) API.

The session is the site's `refresh_token` cookie. Each renewal returns a new
one and revokes the old at once, so every new one must be kept. Errors carry
only status codes and exception types: never tokens or parcel data.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
import re
from typing import Any

import aiohttp
from aiohttp import hdrs

from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

API_URL = "https://24.meest.com/api/v1"
REFRESH_URL = f"{API_URL}/jwt/refresh"
PARCELS_URL = f"{API_URL}/all-shipment"
DETAILS_URL = f"{API_URL}/parcel/get-parcel"
DETAILS_EXT_URL = f"{API_URL}/parcel/get-parcel-ext"
STORAGE_URL = f"{API_URL}/continued-storage/parcel-extension-date"
INCOMING: dict[str, Any] = {"to_me": 1}
# Made in the account, not handed over yet
TO_SEND: dict[str, Any] = {"from_me": 1, "status": 2}
COOKIE = "refresh_token"
# The API takes only 10, 50 or 100
PAGE_SIZE = 100
MAX_PAGES = 5
TIMEOUT = aiohttp.ClientTimeout(total=30)
USER_AGENT = f"HomeAssistant/{HA_VERSION} homeassistant-meest-poshta"
# Renew the access token this long before it expires, as the site does
RENEW_BEFORE = timedelta(hours=1)
# 419 is what the site treats as an expired session too
SESSION_EXPIRED = frozenset({401, 419})


class MeestError(Exception):
    """Base error."""


class InvalidToken(MeestError):
    """Not a Meest token: a JWT with an expiry and a customer."""


class AuthFailed(MeestError):
    """Meest rejected the session."""


class TokenExpired(AuthFailed):
    """The refresh token is past its expiry; nothing was sent."""


class CannotConnect(MeestError):
    """Network, TLS or timeout error."""


class ApiError(MeestError):
    """Any other answer than the expected one: 4xx, 5xx, bad body."""

    def __init__(self, status: int, reason: str = "") -> None:
        super().__init__(f"HTTP {status}{f' ({reason})' if reason else ''}")
        self.status = status


@dataclass(frozen=True)
class Token:
    """A decoded refresh or access token; the signature isn't checked."""

    value: str
    customer_id: str
    expires: datetime

    @property
    def expired(self) -> bool:
        return self.expires <= dt_util.utcnow()

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.value.encode()).hexdigest()[:8]


def clean(value: str) -> str:
    """The refresh token from what was pasted: its value or a whole Cookie header."""
    value = value.strip().strip('"').strip()
    if match := re.search(rf"(?:^|[;\s]){COOKIE}=([^;\s]+)", value):
        return match.group(1).strip('"')
    return value


def decode_token(value: str) -> Token:
    """Read the customer and expiry from a token."""
    parts = value.split(".")
    if len(parts) != 3:
        raise InvalidToken
    try:
        payload = json.loads(
            base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        )
    except ValueError as err:
        raise InvalidToken from err

    if not isinstance(payload, dict):
        raise InvalidToken
    exp = payload.get("exp")
    sub = payload.get("sub")
    customer = sub.get("customer") if isinstance(sub, dict) else None
    if isinstance(exp, bool) or not isinstance(exp, int | float) or not customer:
        raise InvalidToken
    try:
        expires = datetime.fromtimestamp(exp, UTC)
    except (OverflowError, OSError, ValueError) as err:
        raise InvalidToken from err
    return Token(value, str(customer), expires)


type TokensCallback = Callable[[Token, Token | None], None]

SESSION: HassKey[aiohttp.ClientSession] = HassKey("meest_poshta_session")


def get_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """The integration's session, without cookies.

    HA's shared session keeps cookies, so it would also send the
    refresh_token Meest set last, revoked or another entry's.
    """
    if (session := hass.data.get(SESSION)) is None:
        session = hass.data[SESSION] = async_create_clientsession(
            hass, cookie_jar=aiohttp.DummyCookieJar()
        )
    return session


class MeestClient:
    """Reads the account's parcels; renews the session as needed."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        refresh: Token,
        access: Token | None = None,
        on_tokens: TokensCallback | None = None,
    ) -> None:
        self._session = session
        self.refresh = refresh
        self.access = access
        self._on_tokens = on_tokens
        self._lock = asyncio.Lock()
        self.last_status: int | None = None
        self.renewed: datetime | None = None

    @property
    def _headers(self) -> dict[str, str]:
        return {hdrs.ACCEPT: "application/json", hdrs.USER_AGENT: USER_AGENT}

    async def async_renew(self) -> None:
        """Swap the refresh token for a new one and a new access token."""
        async with self._lock:
            await self._async_renew()

    async def _async_renew(self) -> None:
        if self.refresh.expired:
            raise TokenExpired
        try:
            async with self._session.post(
                REFRESH_URL,
                params={"lang": "uk"},
                headers={
                    **self._headers,
                    hdrs.COOKIE: f"{COOKIE}={self.refresh.value}",
                },
                timeout=TIMEOUT,
            ) as response:
                self.last_status = response.status
                # 403 "Недійсний або відкликаний токен": revoked or replaced
                if response.status in (401, 403):
                    raise AuthFailed
                if response.status != 200:
                    raise ApiError(response.status)
                cookie = response.cookies.get(COOKIE)
                try:
                    data = await response.json(content_type=None)
                except ValueError:
                    data = None
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(type(err).__name__) from err

        # The old one is revoked by now: keep the new one before anything else
        if cookie is not None and cookie.value:
            try:
                self.refresh = decode_token(cookie.value)
            except InvalidToken as err:
                raise ApiError(200, "bad refresh token") from err
        result = data.get("result") if isinstance(data, dict) else None
        access = result.get("access") if isinstance(result, dict) else None
        try:
            self.access = decode_token(access) if isinstance(access, str) else None
        except InvalidToken:
            self.access = None
        self.renewed = dt_util.utcnow()
        if self._on_tokens is not None:
            self._on_tokens(self.refresh, self.access)
        if self.access is None:
            raise ApiError(200, "no access token")

    async def _async_access(self, failed: Token | None = None) -> Token:
        """A usable access token, renewing first if it's due or `failed` was it."""
        async with self._lock:
            access = self.access
            if (
                access is None
                or access == failed
                or access.expires - dt_util.utcnow() < RENEW_BEFORE
            ):
                await self._async_renew()
            assert self.access is not None
            return self.access

    async def async_validate(self) -> None:
        """Renew the session: proves the token, and makes it ours."""
        await self.async_renew()

    async def async_get_parcels(
        self, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """The account's parcels, page by page: incoming ones unless `filters` say."""
        items: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            batch = await self._async_get_page(filters or INCOMING, page)
            items.extend(batch)
            if len(batch) < PAGE_SIZE:
                break
        return items

    async def async_get_details(self, kind: str, shipment_id: str) -> dict[str, Any]:
        """What the parcel's page shows: its planned delivery date among others."""
        url = DETAILS_URL if kind != "external" else DETAILS_EXT_URL
        return await self._async_result(url, {"id": shipment_id, "type": kind})

    async def async_get_storage(self, kind: str, shipment_id: str) -> dict[str, Any]:
        """Until when a parcel at its branch is kept (`dateNow`).

        What the storage extension dialog shows before anything is paid; it
        extends nothing.
        """
        return await self._async_result(
            STORAGE_URL, {"parcelID": shipment_id, "type": kind}
        )

    async def _async_result(self, url: str, form: dict[str, str]) -> dict[str, Any]:
        status, data = await self._async_call(hdrs.METH_POST, url, form=form)
        if status != 200:
            raise ApiError(status)
        result = data.get("result") if isinstance(data, dict) else None
        if not isinstance(result, dict):
            raise ApiError(200, "unexpected response")
        return result

    async def _async_get_page(
        self, filters: dict[str, Any], page: int
    ) -> list[dict[str, Any]]:
        status, data = await self._async_call(
            hdrs.METH_GET,
            PARCELS_URL,
            params={**filters, "page": page, "resultsPerPage": PAGE_SIZE},
        )
        if status != 200:
            raise ApiError(status)

        result = data.get("result") if isinstance(data, dict) else None
        items = result.get("list") if isinstance(result, dict) else None
        if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
            raise ApiError(200, "unexpected response")
        return items

    async def _async_call(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        form: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        """Call with the access token, renewing it once if it's turned down."""
        access = await self._async_access()
        status, data = await self._async_send(access, method, url, params, form)
        if status in SESSION_EXPIRED:
            access = await self._async_access(failed=access)
            status, data = await self._async_send(access, method, url, params, form)
            if status in SESSION_EXPIRED:
                raise AuthFailed
        return status, data

    async def _async_send(
        self,
        access: Token,
        method: str,
        url: str,
        params: dict[str, Any] | None,
        form: dict[str, str] | None,
    ) -> tuple[int, Any]:
        try:
            async with self._session.request(
                method,
                url,
                params={"lang": "uk", **(params or {})},
                data=form,
                headers={**self._headers, hdrs.AUTHORIZATION: f"Bearer {access.value}"},
                timeout=TIMEOUT,
            ) as response:
                self.last_status = response.status
                if response.status != 200:
                    return response.status, None
                try:
                    return 200, await response.json(content_type=None)
                except ValueError as err:
                    raise ApiError(200, "not JSON") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(type(err).__name__) from err
