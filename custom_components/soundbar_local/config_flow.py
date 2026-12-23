"""Config flow for Samsung Soundbar Local."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import Soundbar, SoundbarAuthError, SoundbarError, model_from
from .const import (
    CONF_COVER_LOOKUP,
    CONF_HDMI1_NAME,
    CONF_HDMI2_NAME,
    CONF_OCF_IDENTITY,
    CONF_OCF_KEY,
    CONF_SOURCES,
    DOMAIN,
    SOURCES,
)
from .tracks import parse_identity, parse_key


class SoundbarLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the soundbar address and check that it answers."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> SoundbarOptionsFlow:
        return SoundbarOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            await self.async_set_unique_id(host)
            self._abort_if_unique_id_configured()
            soundbar = Soundbar(
                host, async_get_clientsession(self.hass, verify_ssl=False)
            )
            try:
                identifier = await soundbar.identifier()
            except SoundbarAuthError:
                errors["base"] = "invalid_auth"
            except SoundbarError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=f"Samsung {model_from(identifier) or 'Soundbar'}",
                    data={CONF_HOST: host},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_HOST): str}),
            errors=errors,
        )


class SoundbarOptionsFlow(OptionsFlow):
    """Choose the inputs, name the HDMI ones, set the key for track info."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        options = self.config_entry.options
        errors: dict[str, str] = {}
        if user_input is not None:
            data = dict(user_input)
            identity = data.pop(CONF_OCF_IDENTITY, "").strip()
            # The stored key is never sent back to the form: empty keeps it.
            key = data.pop(CONF_OCF_KEY, "").strip() or options.get(CONF_OCF_KEY, "")
            if identity:
                try:
                    parse_identity(identity)
                except ValueError:
                    errors[CONF_OCF_IDENTITY] = "invalid_identity"
                try:
                    parse_key(key)
                except ValueError:
                    errors[CONF_OCF_KEY] = "invalid_key"
                data |= {CONF_OCF_IDENTITY: identity, CONF_OCF_KEY: key}
            if not errors:
                return self.async_create_entry(data=data)
            options = {**options, **user_input}

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SOURCES, default=options.get(CONF_SOURCES, list(SOURCES))
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=code, label=name)
                            for code, name in SOURCES.items()
                        ],
                        multiple=True,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                vol.Optional(
                    CONF_HDMI1_NAME,
                    description={"suggested_value": options.get(CONF_HDMI1_NAME)},
                ): str,
                vol.Optional(
                    CONF_HDMI2_NAME,
                    description={"suggested_value": options.get(CONF_HDMI2_NAME)},
                ): str,
                vol.Optional(
                    CONF_OCF_IDENTITY,
                    description={"suggested_value": options.get(CONF_OCF_IDENTITY)},
                ): str,
                vol.Optional(CONF_OCF_KEY): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_COVER_LOOKUP, default=options.get(CONF_COVER_LOOKUP, False)
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="init", data_schema=schema, errors=errors
        )
