"""Helpers for Meest tests.

fixtures/shipments.json has the shape of a real 24.meest.com answer with every
value replaced: MEEST0000001 is on its way to Київ №7 (status 3), MEEST0000002
waits there (4), CR000000003PL has arrived in Ukraine for Одеса (international
14) and CR000000004CZ was picked up (6). TO_SEND is one made in the account
for someone in Тростянець and not handed over (2).
"""

from __future__ import annotations

import base64
import copy
from datetime import timedelta
import itertools
import json
from pathlib import Path
from typing import Any

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import CONF_ACCESS_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.meest_poshta.const import CONF_REFRESH_TOKEN, DOMAIN

CUSTOMER_ID = "1000001"

SHIPMENTS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "shipments.json").read_text()
)
IN_TRANSIT, READY, ABROAD, RECEIVED = SHIPMENTS
TO_SEND: dict[str, Any] = {
    **IN_TRANSIT,
    "id": 1000005,
    "barcode": "MEEST0000005",
    "status": 2,
    "firstDepartureStatusDate": None,
    "description": "Реле",
    "sender": {"id": 2000001, "name": "Тест Одержувач", "phone": "380000000001"},
    "recipient": {"id": 3000005, "name": "Друг", "phone": "380000000005"},
    "senderNP": "Київ",
    "recipientNP": "Тростянець",
    "destination_address": "Партнерське №5 м.Тростянець, вул. Благовіщенська, 58Б",
}

KYIV_SENSOR = "sensor.meest_poshta_dmytro_delivered_parcels_in_kyiv_7"
IN_TRANSIT_SENSOR = "sensor.meest_poshta_dmytro_incoming_parcels_in_transit"
LAST_UPDATE_SENSOR = "sensor.meest_poshta_dmytro_last_update"
TO_SEND_SENSOR = "sensor.meest_poshta_dmytro_parcels_to_send"

_serial = itertools.count(1)


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def make_token(
    customer: str | None = CUSTOMER_ID, expires_in: timedelta = timedelta(days=7)
) -> str:
    """An unsigned JWT shaped like Meest's, a new one each time."""
    payload: dict[str, Any] = {
        "jti": f"{next(_serial):032x}",
        "exp": int((dt_util.utcnow() + expires_in).timestamp()),
    }
    if customer is not None:
        payload["sub"] = {"customer": int(customer)}
    return f"{_b64({'typ': 'JWT', 'alg': 'HS256'})}.{_b64(payload)}.c2lnbmF0dXJl"


def shipment(base: dict[str, Any] = READY, **changes: Any) -> dict[str, Any]:
    """A copy of a fixture shipment with some fields changed."""
    item = copy.deepcopy(base)
    item.update(changes)
    return item


def add_entry(
    hass: HomeAssistant,
    refresh: str,
    access: str | None = None,
    title: str = "Dmytro",
    customer: str = CUSTOMER_ID,
) -> MockConfigEntry:
    """Add an entry, Dmytro's by default."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        unique_id=customer,
        data={CONF_REFRESH_TOKEN: refresh, CONF_ACCESS_TOKEN: access},
    )
    entry.add_to_hass(hass)
    return entry


async def setup_entry(hass: HomeAssistant, api: Any, **kwargs: Any) -> MockConfigEntry:
    """Add and set up an entry with a session the fake API knows."""
    entry = add_entry(hass, kwargs.pop("refresh", None) or api.new_session(), **kwargs)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
