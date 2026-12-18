"""Diagnostics: counts and statuses only, no tokens, IDs or parcels."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .api import Token
from .coordinator import MeestConfigEntry


def _token(token: Token | None) -> dict[str, str] | None:
    if token is None:
        return None
    return {"fingerprint": token.fingerprint, "expires": token.expires.isoformat()}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MeestConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    client = coordinator.client
    parcels = coordinator.data or []
    return {
        "refresh_token": _token(client.refresh),
        "access_token": _token(client.access),
        "renewed": client.renewed.isoformat() if client.renewed else None,
        "last_http_status": client.last_status,
        "records": coordinator.records,
        "last_success": (
            coordinator.last_success.isoformat() if coordinator.last_success else None
        ),
        "last_update_success": coordinator.last_update_success,
        "parcels": len(parcels),
        "ready": sum(len(x) for x in coordinator.ready.values()),
        "in_transit": len(coordinator.in_transit),
        "to_send": len(coordinator.to_send),
        "statuses": sorted(
            {f"{x.direction}:{x.category}:{x.status_code}" for x in parcels}
        ),
        "with_expected": sum(1 for x in parcels if x.expected),
        "with_returns_on": sum(1 for x in parcels if x.returns_on),
        "branches": len(coordinator.known_branches),
    }
