"""Tests for the 24.meest.com client."""

from __future__ import annotations

from datetime import timedelta

import aiohttp
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant

from custom_components.meest_poshta.api import (
    PAGE_SIZE,
    TO_SEND as TO_SEND_FILTER,
    USER_AGENT,
    ApiError,
    AuthFailed,
    CannotConnect,
    InvalidToken,
    MeestClient,
    Token,
    TokenExpired,
    clean,
    create_session,
    decode_token,
)

from . import CUSTOMER_ID, TO_SEND, make_token, shipment
from .conftest import FakeApi


def _client(
    hass: HomeAssistant, refresh: str, access: str | None = None, saved=None
) -> MeestClient:
    def on_tokens(refresh: Token, access: Token | None) -> None:
        if saved is not None:
            saved.append((refresh.value, access.value if access else None))

    return MeestClient(
        create_session(hass),
        decode_token(refresh),
        decode_token(access) if access else None,
        on_tokens,
    )


def test_decode() -> None:
    token = decode_token(make_token())
    assert token.customer_id == CUSTOMER_ID
    assert not token.expired
    assert decode_token(make_token(expires_in=timedelta(seconds=-1))).expired


@pytest.mark.parametrize(
    "value", ["", "nope", "a.b.c", make_token(customer=None), "x." + "e30" + ".y"]
)
def test_decode_invalid(value: str) -> None:
    with pytest.raises(InvalidToken):
        decode_token(value)


def test_clean() -> None:
    token = make_token()
    assert clean(f'  "{token}" ') == token
    assert clean(f"refresh_token={token}") == token
    # The whole Cookie line from the browser
    assert clean(f"_ga=GA1.1.1; refresh_token={token}; _clsk=1y%5E2") == token


async def test_renew_rotates(hass: HomeAssistant, api: FakeApi) -> None:
    pasted = api.new_session()
    saved: list = []
    client = _client(hass, pasted, saved=saved)

    await client.async_renew()

    assert client.refresh.value != pasted
    assert client.access.value == api.access
    assert saved == [(client.refresh.value, api.access)]
    # Meest revoked the pasted one
    with pytest.raises(AuthFailed):
        await _client(hass, pasted).async_renew()


async def test_renew_sends_only_the_token(
    hass: HomeAssistant, api: FakeApi, aioclient_mock: AiohttpClientMocker
) -> None:
    pasted = api.new_session()
    await _client(hass, pasted).async_renew()
    headers = aioclient_mock.mock_calls[-1][3]
    assert headers["Cookie"] == f"refresh_token={pasted}"
    assert headers["User-Agent"] == USER_AGENT


async def test_expired_never_sent(hass: HomeAssistant, api: FakeApi) -> None:
    client = _client(hass, make_token(expires_in=timedelta(seconds=-1)))
    with pytest.raises(TokenExpired):
        await client.async_renew()
    assert api.requests == []


async def test_renew_errors(hass: HomeAssistant, api: FakeApi) -> None:
    api.refresh_status = 500
    with pytest.raises(ApiError):
        await _client(hass, api.new_session()).async_renew()
    api.refresh_status = 200
    api.exc = aiohttp.ClientConnectionError()
    with pytest.raises(CannotConnect):
        await _client(hass, api.new_session()).async_renew()


async def test_parcels_renew_first(hass: HomeAssistant, api: FakeApi) -> None:
    """Without an access token, the first read renews the session."""
    client = _client(hass, api.new_session())
    items = await client.async_get_parcels()
    assert [x["barcode"] for x in items][:2] == ["MEEST0000001", "MEEST0000002"]
    assert api.renewals == 1

    await client.async_get_parcels()
    assert api.renewals == 1


async def test_access_due_renewed(hass: HomeAssistant, api: FakeApi) -> None:
    """An access token with under an hour left is renewed, as the site does."""
    refresh = api.new_session()
    api.access = make_token(expires_in=timedelta(minutes=59))
    client = _client(hass, refresh, api.access)
    await client.async_get_parcels()
    assert api.renewals == 1

    client = _client(
        hass, client.refresh.value, make_token(expires_in=timedelta(hours=2))
    )
    api.access = client.access.value
    await client.async_get_parcels()
    assert api.renewals == 1


async def test_rejected_access_renewed_once(hass: HomeAssistant, api: FakeApi) -> None:
    saved: list = []
    client = _client(hass, api.new_session(), make_token(), saved)
    await client.async_get_parcels()
    assert api.renewals == 1
    assert len(saved) == 1


async def test_rejected_after_renewal(hass: HomeAssistant, api: FakeApi) -> None:
    client = _client(hass, api.new_session())
    await client.async_renew()
    api.reject_access = True
    with pytest.raises(AuthFailed):
        await client.async_get_parcels()
    # One renewal for the retry, not a loop
    assert api.renewals == 2


async def test_revoked_session(hass: HomeAssistant, api: FakeApi) -> None:
    """The refresh token was renewed elsewhere: 403, so sign in again."""
    client = _client(hass, make_token())
    with pytest.raises(AuthFailed):
        await client.async_get_parcels()


async def test_paging(hass: HomeAssistant, api: FakeApi) -> None:
    api.items = [shipment(id=n, barcode=f"MEEST{n:07d}") for n in range(PAGE_SIZE + 5)]
    items = await _client(hass, api.new_session()).async_get_parcels()
    assert len(items) == PAGE_SIZE + 5
    assert [url.query["page"] for url in api.requests[1:]] == ["1", "2"]


@pytest.mark.parametrize(("status", "error"), [(500, ApiError), (429, ApiError)])
async def test_parcels_errors(
    hass: HomeAssistant, api: FakeApi, status: int, error: type[Exception]
) -> None:
    client = _client(hass, api.new_session())
    await client.async_renew()
    api.status = status
    with pytest.raises(error):
        await client.async_get_parcels()


async def test_unexpected_body(
    hass: HomeAssistant, api: FakeApi, aioclient_mock: AiohttpClientMocker
) -> None:
    client = _client(hass, api.new_session())
    await client.async_renew()
    api.items = ["nope"]  # type: ignore[list-item]
    with pytest.raises(ApiError):
        await client.async_get_parcels()


async def test_to_send_list(hass: HomeAssistant, api: FakeApi) -> None:
    api.to_send = [TO_SEND]
    items = await _client(hass, api.new_session()).async_get_parcels(TO_SEND_FILTER)
    assert [x["barcode"] for x in items] == ["MEEST0000005"]
    assert api.requests[-1].query["from_me"] == "1"


async def test_details(hass: HomeAssistant, api: FakeApi) -> None:
    api.planned["1000001"] = "2026-12-23T00:00:00"
    client = _client(hass, api.new_session())
    details = await client.async_get_details("internal", "1000001")
    assert details["delivery_date"] == "2026-12-23T00:00:00"
    await client.async_get_details("external", "1000003")
    assert api.requests[-1].path.endswith("/parcel/get-parcel-ext")


async def test_details_renew_on_rejected_access(
    hass: HomeAssistant, api: FakeApi
) -> None:
    client = _client(hass, api.new_session(), make_token())
    await client.async_get_details("internal", "1000001")
    assert api.renewals == 1


async def test_storage(hass: HomeAssistant, api: FakeApi) -> None:
    api.storage["1000002"] = "2026-12-24"
    client = _client(hass, api.new_session())
    assert (await client.async_get_storage("internal", "1000002"))["dateNow"] == (
        "2026-12-24"
    )
    # Not at a branch yet
    with pytest.raises(ApiError):
        await client.async_get_storage("internal", "1000001")
