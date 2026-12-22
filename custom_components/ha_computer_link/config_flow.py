"""Config flow for the HA Computer Link integration."""

from collections.abc import Mapping
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_BROADCAST_ADDRESS,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_TOKEN,
    CONF_VERIFY_SSL,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util.network import is_ipv4_address

from .api import AgentClient, AgentError, AgentStatus
from .const import DEFAULT_PORT, DOMAIN

TOKEN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
CONNECTION_FIELDS = {
    probatio.Required(CONF_HOST): TextSelector(),
    probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.Port(),
    probatio.Required(CONF_SSL, default=False): bool,
    probatio.Required(CONF_VERIFY_SSL, default=True): bool,
    probatio.Optional(CONF_BROADCAST_ADDRESS): TextSelector(),
}
USER_SCHEMA = probatio.Schema(
    {**CONNECTION_FIELDS, probatio.Required(CONF_TOKEN): TOKEN_SELECTOR}
)
RECONFIGURE_SCHEMA = probatio.Schema(
    {**CONNECTION_FIELDS, probatio.Optional(CONF_TOKEN): TOKEN_SELECTOR}
)
REAUTH_SCHEMA = probatio.Schema({probatio.Required(CONF_TOKEN): TOKEN_SELECTOR})


class AgentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Adds and updates computers."""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a computer."""
        errors: dict[str, str] = {}
        if user_input is not None and (
            status := await self._async_check(user_input, errors)
        ):
            if status.mac:
                await self.async_set_unique_id(status.mac, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=status.hostname, data=user_input)
            errors["base"] = "no_mac"

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or HTTPS of a computer."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        # Only an empty token keeps its value, other empty fields are cleared.
        if user_input is not None and (
            status := await self._async_check(
                data := {CONF_TOKEN: entry.data[CONF_TOKEN], **user_input}, errors
            )
        ):
            # The same computer has another MAC address on another interface.
            mac = status.mac or entry.unique_id
            if mac != entry.unique_id:
                await self.async_set_unique_id(mac, raise_on_progress=False)
                self._abort_if_unique_id_configured()
            return self.async_update_reload_and_abort(entry, unique_id=mac, data=data)

        current = {key: value for key, value in entry.data.items() if key != CONF_TOKEN}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA, user_input or current
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start after the agent rejected the token."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new token."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None and await self._async_check(
            {**entry.data, **user_input}, errors
        ):
            return self.async_update_reload_and_abort(entry, data_updates=user_input)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def _async_check(
        self, data: Mapping[str, Any], errors: dict[str, str]
    ) -> AgentStatus | None:
        """Return the status of the computer, or fill in the errors."""
        address = data.get(CONF_BROADCAST_ADDRESS)
        if address and not is_ipv4_address(address):
            errors[CONF_BROADCAST_ADDRESS] = "invalid_broadcast_address"
            return None
        client = AgentClient(
            async_get_clientsession(self.hass, data[CONF_VERIFY_SSL]),
            data[CONF_HOST],
            data[CONF_PORT],
            data[CONF_TOKEN],
            data[CONF_SSL],
        )
        try:
            return await client.async_get_status()
        except AgentError as err:
            errors["base"] = err.key
            return None
