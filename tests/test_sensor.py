"""Tests for the Meest sensors, session upkeep, restarts and events."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import aiohttp
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ACCESS_TOKEN, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.meest_poshta.const import (
    CONF_BRANCHES,
    CONF_ENGLISH,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    EVENT_PARCEL_STATUS,
    UPDATE_INTERVAL,
)
from custom_components.meest_poshta.coordinator import SAVE_DELAY
from custom_components.meest_poshta.diagnostics import (
    async_get_config_entry_diagnostics,
)

from . import (
    ABROAD,
    CUSTOMER_ID,
    IN_TRANSIT,
    IN_TRANSIT_SENSOR,
    KYIV_SENSOR,
    LAST_UPDATE_SENSOR,
    READY,
    RECEIVED,
    TO_SEND,
    TO_SEND_SENSOR,
    add_entry,
    make_token,
    setup_entry,
    shipment,
)
from .conftest import FakeApi

ODESA_SENSOR = "sensor.meest_poshta_dmytro_delivered_parcels_in_odesa"


async def _set_options(
    hass: HomeAssistant, entry: MockConfigEntry, options: dict[str, Any]
) -> None:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], options)
    await hass.async_block_till_done()


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(UPDATE_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_sensors(hass: HomeAssistant, api: FakeApi) -> None:
    entry = await setup_entry(hass, api)

    kyiv = hass.states.get(KYIV_SENSOR)
    assert kyiv.state == "1"
    assert (
        kyiv.attributes["friendly_name"] == "Meest Dmytro Delivered parcels in Kyiv 7"
    )
    assert kyiv.attributes["parcels"] == ["MEEST0000002"]
    assert kyiv.attributes["branch_number"] == "7"
    assert kyiv.attributes["address"] == "вул. Хрещатик, 22"
    assert kyiv.attributes["details"][0]["to_pay"] == 320.0

    transit = hass.states.get(IN_TRANSIT_SENSOR)
    assert transit.state == "2"
    assert transit.attributes["parcels"] == ["MEEST0000001", "CR000000003PL"]
    assert hass.states.get(LAST_UPDATE_SENSOR).state != STATE_UNAVAILABLE
    # Only branches with a parcel waiting get a sensor
    assert hass.states.get(ODESA_SENSOR) is None

    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.name == "Meest Dmytro"
    assert device.identifiers == {(DOMAIN, CUSTOMER_ID)}
    assert entry.state is ConfigEntryState.LOADED


async def test_branch_sensor_stays(
    hass: HomeAssistant, api: FakeApi, freezer: FrozenDateTimeFactory
) -> None:
    """Appears with its first ready parcel; 0 once it's picked up."""
    api.items = [IN_TRANSIT, ABROAD]
    await setup_entry(hass, api)
    assert hass.states.get(KYIV_SENSOR) is None

    api.items = [READY, shipment(ABROAD, status=4)]
    await _poll(hass, freezer)
    assert hass.states.get(KYIV_SENSOR).state == "1"
    assert hass.states.get(ODESA_SENSOR).state == "1"

    api.items = [shipment(READY, status=6)]
    await _poll(hass, freezer)
    assert hass.states.get(KYIV_SENSOR).state == "0"
    assert hass.states.get(IN_TRANSIT_SENSOR).state == "0"


async def test_renewed_session_saved(
    hass: HomeAssistant, api: FakeApi, freezer: FrozenDateTimeFactory
) -> None:
    """Every renewal lands in the entry: the old refresh token is dead."""
    entry = await setup_entry(hass, api)
    first = entry.data[CONF_REFRESH_TOKEN]
    assert first in api.refresh_tokens
    assert entry.data[CONF_ACCESS_TOKEN] == api.access

    # Access tokens live a day; the client renews with under an hour left
    freezer.tick(timedelta(hours=23, minutes=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert api.renewals == 2
    assert entry.data[CONF_REFRESH_TOKEN] != first
    assert entry.data[CONF_REFRESH_TOKEN] in api.refresh_tokens
    assert entry.state is ConfigEntryState.LOADED


async def test_restart_reuses_access(hass: HomeAssistant, api: FakeApi) -> None:
    """A stored access token still good: no renewal at setup."""
    refresh = api.new_session()
    api.access = make_token(expires_in=timedelta(hours=20))
    entry = add_entry(hass, refresh, api.access)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert api.renewals == 0
    assert hass.states.get(KYIV_SENSOR).state == "1"


async def test_revoked_starts_reauth(hass: HomeAssistant, api: FakeApi) -> None:
    entry = add_entry(hass, make_token())
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert [
        f["context"]["source"] for f in hass.config_entries.flow.async_progress()
    ] == ["reauth"]


async def test_bad_stored_token(hass: HomeAssistant, api: FakeApi) -> None:
    entry = add_entry(hass, "nope")
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert api.requests == []


async def test_outage_keeps_parcels(
    hass: HomeAssistant, api: FakeApi, freezer: FrozenDateTimeFactory
) -> None:
    await setup_entry(hass, api)
    api.exc = aiohttp.ClientConnectionError()
    await _poll(hass, freezer)
    assert hass.states.get(KYIV_SENSOR).state == "1"

    freezer.tick(timedelta(days=1))
    await _poll(hass, freezer)
    assert hass.states.get(KYIV_SENSOR).state == STATE_UNAVAILABLE
    assert hass.states.get(IN_TRANSIT_SENSOR).state == STATE_UNAVAILABLE
    assert hass.states.get(LAST_UPDATE_SENSOR).state != STATE_UNAVAILABLE


async def test_restart_during_outage(
    hass: HomeAssistant,
    api: FakeApi,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    entry = await setup_entry(hass, api)
    freezer.tick(SAVE_DELAY)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["parcels"]

    await hass.config_entries.async_unload(entry.entry_id)
    api.exc = aiohttp.ClientConnectionError()
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(KYIV_SENSOR).state == "1"


async def test_status_events(
    hass: HomeAssistant, api: FakeApi, freezer: FrozenDateTimeFactory
) -> None:
    events = async_capture_events(hass, EVENT_PARCEL_STATUS)
    await setup_entry(hass, api)
    assert events == []

    api.items = [shipment(IN_TRANSIT, status=4), READY, ABROAD, RECEIVED]
    await _poll(hass, freezer)
    assert len(events) == 1
    data = events[0].data
    assert data["number"] == "MEEST0000001"
    assert data["direction"] == "incoming"
    assert data["previous_status_code"] == "3"
    assert data["status_code"] == "4"
    assert data["to"] == "Kyiv 7"

    await _poll(hass, freezer)
    assert len(events) == 1


async def test_diagnostics(hass: HomeAssistant, api: FakeApi) -> None:
    entry = await setup_entry(hass, api)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    text = str(diagnostics)
    assert entry.data[CONF_REFRESH_TOKEN] not in text
    assert api.access not in text
    assert "MEEST0000002" not in text
    assert diagnostics["ready"] == 1
    assert diagnostics["in_transit"] == 2
    assert diagnostics["statuses"] == [
        "incoming:in_transit:14",
        "incoming:in_transit:3",
        "incoming:ready:4",
        "incoming:received:6",
    ]
    assert diagnostics["records"] == {"incoming": 4, "sent": 0}
    assert diagnostics["to_send"] == 0


async def test_to_send(hass: HomeAssistant, api: FakeApi) -> None:
    """Made in the account, not handed over: its own sensor, no branch sensor."""
    api.to_send = [TO_SEND]
    api.planned["1000005"] = "2026-12-23T00:00:00"
    await setup_entry(hass, api)

    state = hass.states.get(TO_SEND_SENSOR)
    assert state.state == "1"
    assert state.attributes["parcels"] == ["MEEST0000005"]
    [details] = state.attributes["details"]
    assert details["recipient"] == "Друг"
    assert details["description"] == "Реле"
    assert details["expected"] == "2026-12-23T00:00:00+02:00"
    assert state.attributes["next_expected"] == "2026-12-23T00:00:00+02:00"
    assert hass.states.get(IN_TRANSIT_SENSOR).state == "2"
    assert (
        hass.states.get("sensor.meest_poshta_dmytro_delivered_parcels_in_trostianets_5")
        is None
    )


async def test_dates(
    hass: HomeAssistant, api: FakeApi, freezer: FrozenDateTimeFactory
) -> None:
    """Planned delivery for parcels on their way, storage end at a branch."""
    api.planned["1000001"] = "2026-12-23T00:00:00"
    api.storage["1000002"] = "2026-12-24"
    await setup_entry(hass, api)

    transit = hass.states.get(IN_TRANSIT_SENSOR)
    assert [x["expected"] for x in transit.attributes["details"]] == [
        "2026-12-23T00:00:00+02:00",
        None,
    ]
    assert transit.attributes["next_expected"] == "2026-12-23T00:00:00+02:00"
    kyiv = hass.states.get(KYIV_SENSOR)
    assert kyiv.attributes["details"][0]["returns_on"] == "2026-12-24T00:00:00+02:00"

    # A failed page keeps the last dates; the list still updates
    api.details_status = 500
    api.storage.clear()
    await _poll(hass, freezer)
    transit = hass.states.get(IN_TRANSIT_SENSOR)
    assert transit.attributes["details"][0]["expected"] == "2026-12-23T00:00:00+02:00"
    kyiv = hass.states.get(KYIV_SENSOR)
    assert kyiv.attributes["details"][0]["returns_on"] == "2026-12-24T00:00:00+02:00"


async def test_options(hass: HomeAssistant, api: FakeApi) -> None:
    """Branches picked: others' sensors go unavailable and their parcels don't count."""
    entry = await setup_entry(hass, api)
    assert hass.states.get(IN_TRANSIT_SENSOR).state == "2"

    await _set_options(hass, entry, {CONF_BRANCHES: ["Одеса"], CONF_ENGLISH: True})

    assert hass.states.get(KYIV_SENSOR).state == STATE_UNAVAILABLE
    transit = hass.states.get(IN_TRANSIT_SENSOR)
    assert transit.attributes["parcels"] == ["CR000000003PL"]
    assert transit.attributes["details"][0]["status"] == "Arrived in Ukraine"


async def test_saved_token_no_reload(
    hass: HomeAssistant, api: FakeApi, freezer: FrozenDateTimeFactory
) -> None:
    """Saving a renewed token updates the entry; only new options reload it."""
    entry = await setup_entry(hass, api)
    coordinator = entry.runtime_data
    freezer.tick(timedelta(hours=23, minutes=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert api.renewals == 2
    assert entry.runtime_data is coordinator

    await _set_options(hass, entry, {CONF_ENGLISH: True})
    assert entry.runtime_data is not coordinator


async def test_reload(
    hass: HomeAssistant, api: FakeApi, freezer: FrozenDateTimeFactory
) -> None:
    """A reloaded entry still reaches Meest, and so does another account's."""
    api.access = access = make_token(expires_in=timedelta(hours=20))
    entry = await setup_entry(hass, api, access=access)
    other = await setup_entry(
        hass,
        api,
        refresh=make_token(customer="2000002"),
        access=access,
        title="Olena",
        customer="2000002",
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    await _poll(hass, freezer)
    for each in (entry, other):
        assert each.state is ConfigEntryState.LOADED
        assert each.runtime_data.last_update_success
