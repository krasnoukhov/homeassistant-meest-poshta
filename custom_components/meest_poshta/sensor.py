"""Sensors: parcels ready at each branch, on their way, to send; last update."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import DOMAIN
from .coordinator import MeestConfigEntry, MeestCoordinator
from .parcels import Branch, Parcel

CARRIER = re.compile("meest|міст", re.IGNORECASE)


def _unique_id(coordinator: MeestCoordinator, key: str) -> str:
    return f"{coordinator.client.refresh.customer_id}_{key}"


def device_name(title: str) -> str:
    """The entry's name with the carrier, unless it has it.

    Without the carrier, "Dmytro Last update" reads like Nova Poshta's.
    """
    if CARRIER.search(title):
        return title
    return f"Meest {title}"


def object_id(title: str, name: str) -> str:
    """The entity's ID starts with the domain: meest_poshta_dmytro_…"""
    return slugify(f"{DOMAIN} {CARRIER.sub(' ', title)} {name}")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MeestConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a branch's sensor once it first has a ready parcel, and keep it."""
    coordinator = entry.runtime_data
    registry = er.async_get(hass)
    added: set[str] = set()

    async_add_entities(
        [
            InTransitSensor(coordinator),
            ToSendSensor(coordinator),
            LastUpdateSensor(coordinator),
        ]
    )

    @callback
    def _add_new() -> None:
        ready = coordinator.ready
        new = [
            branch
            for branch_id, branch in coordinator.known_branches.items()
            if branch_id not in added
            and (
                branch_id in ready
                or registry.async_get_entity_id(
                    Platform.SENSOR, DOMAIN, _unique_id(coordinator, branch_id)
                )
            )
        ]
        if new:
            added.update(branch.id for branch in new)
            async_add_entities(DeliveredParcelsSensor(coordinator, b) for b in new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class MeestSensor(CoordinatorEntity[MeestCoordinator], SensorEntity):
    """A sensor of the account's device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: MeestCoordinator, key: str, name: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = _unique_id(coordinator, key)
        self._attr_name = name
        # Only suggests it: a registered entity keeps its ID
        self.entity_id = f"sensor.{object_id(coordinator.config_entry.title, name)}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.client.refresh.customer_id)},
            name=device_name(coordinator.config_entry.title),
            manufacturer="Meest",
            entry_type=DeviceEntryType.SERVICE,
        )


class ParcelsSensor(MeestSensor):
    """Counts parcels; lists their numbers and details."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    # One entry per parcel is too much to keep with every state change
    _unrecorded_attributes = frozenset({"details"})

    @property
    def _parcels(self) -> list[Parcel]:
        raise NotImplementedError

    @property
    def native_value(self) -> int:
        return len(self._parcels)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        english = self.coordinator.english
        return {
            "parcels": [parcel.number for parcel in self._parcels],
            "details": [parcel.details(english) for parcel in self._parcels],
        }


class DeliveredParcelsSensor(ParcelsSensor):
    """Parcels waiting at a branch; 0 while there are none."""

    _attr_icon = "mdi:package-down"

    def __init__(self, coordinator: MeestCoordinator, branch: Branch) -> None:
        super().__init__(coordinator, branch.id, f"Delivered parcels in {branch.title}")
        self._branch_id = branch.id

    @property
    def _parcels(self) -> list[Parcel]:
        return self.coordinator.ready.get(self._branch_id, [])

    @property
    def available(self) -> bool:
        """Keep the last known parcels through outages (see STALE_AFTER).

        A branch not picked in options is unavailable.
        """
        return self.coordinator.fresh and self.coordinator.is_tracked(self._branch_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        branch = self.coordinator.known_branches[self._branch_id]
        return {
            **super().extra_state_attributes,
            "branch_number": branch.number,
            "address": branch.address,
        }


class SummarySensor(ParcelsSensor):
    """Parcels not at a branch yet; 0 rather than unavailable."""

    @property
    def available(self) -> bool:
        return self.coordinator.fresh

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        expected = [parcel.expected for parcel in self._parcels if parcel.expected]
        return {
            **super().extra_state_attributes,
            "next_expected": min(expected).isoformat() if expected else None,
        }


class InTransitSensor(SummarySensor):
    """Incoming parcels on their way."""

    _attr_icon = "mdi:truck-delivery"

    def __init__(self, coordinator: MeestCoordinator) -> None:
        super().__init__(
            coordinator, "incoming_parcels_in_transit", "Incoming parcels in transit"
        )

    @property
    def _parcels(self) -> list[Parcel]:
        return self.coordinator.in_transit


class ToSendSensor(SummarySensor):
    """Parcels made in the account and not handed over yet."""

    _attr_icon = "mdi:package-variant-closed"

    def __init__(self, coordinator: MeestCoordinator) -> None:
        super().__init__(coordinator, "parcels_to_send", "Parcels to send")

    @property
    def _parcels(self) -> list[Parcel]:
        return self.coordinator.to_send


class LastUpdateSensor(MeestSensor):
    """When Meest last answered: how old the other sensors' parcels are."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: MeestCoordinator) -> None:
        super().__init__(coordinator, "last_update", "Last update")

    @property
    def available(self) -> bool:
        """Stays past STALE_AFTER and on a rejected session: that's when it helps."""
        return self.coordinator.last_success is not None

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.last_success
