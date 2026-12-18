"""The Meest integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ACCESS_TOKEN, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir

from .api import InvalidToken, MeestClient, Token, decode_token, get_session
from .const import CONF_REFRESH_TOKEN, DOMAIN
from .coordinator import (
    MeestConfigEntry,
    MeestCoordinator,
    auth_failed,
    entry_store,
    issue_id,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: MeestConfigEntry) -> bool:
    """Set up Meest from a config entry."""
    try:
        refresh = decode_token(entry.data[CONF_REFRESH_TOKEN])
    except InvalidToken as err:
        raise auth_failed(hass, entry) from err
    try:
        access = decode_token(entry.data.get(CONF_ACCESS_TOKEN) or "")
    except InvalidToken:
        access = None

    @callback
    def _save_tokens(refresh: Token, access: Token | None) -> None:
        # Each renewal revokes the last refresh token, so keep the new one now
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_REFRESH_TOKEN: refresh.value,
                CONF_ACCESS_TOKEN: access.value if access else None,
            },
        )

    client = MeestClient(get_session(hass), refresh, access, _save_tokens)
    coordinator = MeestCoordinator(hass, entry, client)
    await coordinator.async_load()
    try:
        # Auth failures start reauth
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady as err:
        # Go on with the last known parcels, the coordinator keeps trying.
        # With none, HA retries the setup.
        if not coordinator.async_restore():
            raise
        _LOGGER.warning(
            "Meest doesn't answer (%s), showing the parcels as of %s",
            err,
            coordinator.last_success,
        )
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    options = dict(entry.options)

    async def _async_entry_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
        # Also called for each saved token: reload only for new options
        if entry.options != options:
            await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MeestConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Forget what the entry kept and its repair."""
    await entry_store(hass, entry).async_remove()
    ir.async_delete_issue(hass, DOMAIN, issue_id(entry))
