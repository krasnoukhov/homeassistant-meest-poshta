"""Config flow for the Meest integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    ApiError,
    AuthFailed,
    CannotConnect,
    InvalidToken,
    MeestClient,
    Token,
    clean,
    create_session,
    decode_token,
)
from .const import (
    CONF_BRANCHES,
    CONF_ENGLISH,
    CONF_REFRESH_TOKEN,
    COOKIE_SITE,
    DOMAIN,
    LOGIN_URL,
)
from .coordinator import issue_id
from .parcels import UNKNOWN_BRANCH_ID

_LOGGER = logging.getLogger(__name__)

TOKEN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_REFRESH_TOKEN): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
)
USER_SCHEMA = vol.Schema({vol.Required(CONF_NAME, default="Meest"): str}).extend(
    TOKEN_SCHEMA.schema
)


def _decode(user_input: dict[str, Any]) -> tuple[Token | None, dict[str, str]]:
    """Check the pasted token offline."""
    try:
        token = decode_token(clean(user_input[CONF_REFRESH_TOKEN]))
    except InvalidToken:
        return None, {CONF_REFRESH_TOKEN: "invalid_token"}
    if token.expired:
        return None, {CONF_REFRESH_TOKEN: "token_expired"}
    return token, {}


async def _async_renew(
    hass: HomeAssistant, token: Token
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """Renew the token: proves it, and makes the session ours.

    Returns the data to store, or the form errors.
    """
    client = MeestClient(create_session(hass), token)
    try:
        await client.async_validate()
    except AuthFailed:
        return None, {"base": "invalid_auth"}
    except CannotConnect:
        return None, {"base": "cannot_connect"}
    except ApiError:
        return None, {"base": "api_error"}
    except Exception:
        _LOGGER.exception("Unexpected error renewing the token")
        return None, {"base": "unknown"}
    assert client.access is not None
    return {
        CONF_REFRESH_TOKEN: client.refresh.value,
        CONF_ACCESS_TOKEN: client.access.value,
    }, {}


class MeestConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per Meest account."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return MeestOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            token, errors = _decode(user_input)
            if token is not None:
                await self.async_set_unique_id(token.customer_id)
                self._abort_if_unique_id_configured()
                data, errors = await _async_renew(self.hass, token)
                if data is not None:
                    return self.async_create_entry(
                        title=user_input[CONF_NAME],
                        data=data,
                        options={CONF_ENGLISH: self.hass.config.language != "uk"},
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, {CONF_NAME: (user_input or {}).get(CONF_NAME)}
            ),
            errors=errors,
            description_placeholders={
                "login_url": LOGIN_URL,
                "cookie_site": COOKIE_SITE,
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token, errors = _decode(user_input)
            if token is not None:
                await self.async_set_unique_id(token.customer_id)
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                data, errors = await _async_renew(self.hass, token)
                if data is not None:
                    ir.async_delete_issue(self.hass, DOMAIN, issue_id(entry))
                    return self.async_update_reload_and_abort(entry, data=data)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=TOKEN_SCHEMA,
            errors=errors,
            description_placeholders={
                "login_url": LOGIN_URL,
                "cookie_site": COOKIE_SITE,
                "name": entry.title,
            },
        )


class MeestOptionsFlow(OptionsFlowWithReload):
    """Pick the branches to have sensors for, and the language."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_BRANCHES: user_input.get(CONF_BRANCHES, []),
                    CONF_ENGLISH: user_input.get(CONF_ENGLISH, False),
                }
            )

        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")

        selected: list[str] = entry.options.get(CONF_BRANCHES, [])
        branches = entry.runtime_data.known_branches
        options = sorted(
            (
                SelectOptionDict(
                    value=branch.id,
                    label=" · ".join(x for x in (branch.title, branch.address) if x),
                )
                for branch in branches.values()
                # Nothing to pick: parcels Meest names no place for
                if branch.id != UNKNOWN_BRANCH_ID
            ),
            key=lambda x: x["label"],
        )
        # A picked branch Meest no longer lists stays pickable
        options += [
            SelectOptionDict(value=x, label=x) for x in selected if x not in branches
        ]
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_BRANCHES, default=selected): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    ),
                    vol.Optional(
                        CONF_ENGLISH, default=entry.options.get(CONF_ENGLISH, False)
                    ): bool,
                }
            ),
        )
