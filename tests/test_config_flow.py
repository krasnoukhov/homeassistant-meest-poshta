"""Tests for the Meest config and reauth flows."""

from __future__ import annotations

from datetime import timedelta

import aiohttp
import pytest

from homeassistant import config_entries
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

from custom_components.meest_poshta.const import (
    CONF_BRANCHES,
    CONF_ENGLISH,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)

from . import CUSTOMER_ID, KYIV_SENSOR, add_entry, make_token, setup_entry
from .conftest import FakeApi


async def _user_step(hass: HomeAssistant, token: str):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "Dmytro", CONF_REFRESH_TOKEN: token}
    )


async def test_setup(hass: HomeAssistant, api: FakeApi) -> None:
    """The whole Cookie line pasted; the entry keeps the renewed session."""
    pasted = api.new_session()
    result = await _user_step(hass, f"_ga=GA1.1.1; refresh_token={pasted}; _clck=x")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Dmytro"
    assert result["result"].unique_id == CUSTOMER_ID
    data = result["data"]
    assert data[CONF_REFRESH_TOKEN] in api.refresh_tokens
    assert data[CONF_REFRESH_TOKEN] != pasted
    assert data[CONF_ACCESS_TOKEN] == api.access
    # English unless Home Assistant speaks Ukrainian
    assert result["result"].options == {CONF_ENGLISH: True}
    await hass.async_block_till_done()
    # Setup reads with the stored access token, no second renewal
    assert api.renewals == 1
    assert hass.states.get(KYIV_SENSOR).state == "1"


@pytest.mark.parametrize(
    ("token", "error"),
    [
        ("nope", "invalid_token"),
        (make_token(customer=None), "invalid_token"),
        (make_token(expires_in=timedelta(seconds=-1)), "token_expired"),
    ],
)
async def test_bad_token_never_sent(
    hass: HomeAssistant, api: FakeApi, token: str, error: str
) -> None:
    result = await _user_step(hass, token)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_REFRESH_TOKEN: error}
    assert api.requests == []


async def test_revoked(hass: HomeAssistant, api: FakeApi) -> None:
    """Already renewed by the browser: Meest answers 403."""
    result = await _user_step(hass, make_token())
    assert result["errors"] == {"base": "invalid_auth"}


@pytest.mark.parametrize(
    ("status", "exc", "error"),
    [
        (500, None, "api_error"),
        (200, aiohttp.ClientConnectionError(), "cannot_connect"),
        (200, ValueError(), "unknown"),
    ],
)
async def test_errors(
    hass: HomeAssistant,
    api: FakeApi,
    status: int,
    exc: BaseException | None,
    error: str,
) -> None:
    api.refresh_status, api.exc = status, exc
    result = await _user_step(hass, api.new_session())
    assert result["errors"] == {"base": error}


async def test_already_configured(hass: HomeAssistant, api: FakeApi) -> None:
    """Aborts before renewing, so the pasted session stays usable."""
    add_entry(hass, api.new_session())
    pasted = api.new_session()
    result = await _user_step(hass, pasted)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert pasted in api.refresh_tokens


async def test_reauth(hass: HomeAssistant, api: FakeApi) -> None:
    entry = await setup_entry(hass, api)
    api.refresh_tokens.clear()
    api.access = None
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"reauth_{entry.entry_id}")
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1

    pasted = api.new_session()
    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {CONF_REFRESH_TOKEN: pasted}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_REFRESH_TOKEN] in api.refresh_tokens
    assert not ir.async_get(hass).async_get_issue(DOMAIN, f"reauth_{entry.entry_id}")
    assert hass.states.get(KYIV_SENSOR).state == "1"


async def test_reauth_after_failed_setup(hass: HomeAssistant, api: FakeApi) -> None:
    """The session ended while Home Assistant was off."""
    entry = await setup_entry(hass, api, refresh=make_token())
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_REFRESH_TOKEN: api.new_session()}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_reauth_wrong_account(hass: HomeAssistant, api: FakeApi) -> None:
    entry = await setup_entry(hass, api)
    result = await entry.start_reauth_flow(hass)
    other = make_token(customer="2000002")
    api.refresh_tokens.add(other)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_REFRESH_TOKEN: other}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert other in api.refresh_tokens


async def test_new_entry_in_ukrainian(hass: HomeAssistant, api: FakeApi) -> None:
    hass.config.language = "uk"
    result = await _user_step(hass, api.new_session())
    assert result["result"].options == {CONF_ENGLISH: False}


async def test_options(hass: HomeAssistant, api: FakeApi) -> None:
    entry = await setup_entry(hass, api)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    [branches] = [key for key in schema if key == CONF_BRANCHES]
    options = schema[branches].config["options"]
    # Every branch parcels came to, not only ones with a parcel waiting
    assert [x["label"] for x in options] == [
        "Kyiv 7 · вул. Хрещатик, 22",
        "Odesa",
    ]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_BRANCHES: ["7@Київ"], CONF_ENGLISH: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_BRANCHES: ["7@Київ"], CONF_ENGLISH: True}


async def test_options_not_loaded(hass: HomeAssistant, api: FakeApi) -> None:
    entry = add_entry(hass, make_token())
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"
