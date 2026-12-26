"""Config flow for the HA Computer Link integration."""

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime
from typing import Any, override

import probatio

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_BROADCAST_ADDRESS
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
)
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_setup_component
from homeassistant.util.network import is_ipv4_address

from . import PLATFORMS
from .const import (
    CONF_HOSTNAME,
    CONF_KEY_HASH,
    CONF_STARTUP_TIME,
    DEFAULT_STARTUP_TIME,
    DOMAIN,
)
from .pairing import Pairing
from .systems import async_find_entry, async_remove_system, system_names

CONF_SYSTEM = "system"
BROWSER_TIMEOUT = 10
OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_BROADCAST_ADDRESS): TextSelector(),
        probatio.Required(
            CONF_STARTUP_TIME, default=DEFAULT_STARTUP_TIME
        ): NumberSelector(
            NumberSelectorConfig(
                min=0,
                max=600,
                mode=NumberSelectorMode.BOX,
                unit_of_measurement="s",
            )
        ),
    }
)


def _system_schema(names: dict[str, str]) -> probatio.Schema:
    """Return the form that asks for one of the systems."""
    options = [
        SelectOptionDict(value=agent_id, label=name) for agent_id, name in names.items()
    ]
    return probatio.Schema(
        {
            probatio.Required(CONF_SYSTEM): SelectSelector(
                SelectSelectorConfig(options=options)
            )
        }
    )


def _example_address(hass: HomeAssistant) -> str:
    """Return an address of this Home Assistant, a configured https:// one first."""
    with suppress(NoURLAvailableError):
        return get_url(hass, require_ssl=True, allow_cloud=False, allow_ip=True)
    with suppress(NoURLAvailableError):
        return get_url(hass)
    return "http://homeassistant.local:8123"


async def _async_prepare(hass: HomeAssistant) -> None:
    """Set up the views and load what the first entry needs.

    Adding the entry would do it too, but in the request of the browser. If it
    disconnects then, the setup stays cancelled until Home Assistant restarts.
    """
    await async_setup_component(hass, DOMAIN, {})
    integration = await async_get_integration(hass, DOMAIN)
    await integration.async_get_platforms(PLATFORMS)


class AgentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Shows a code and waits until a computer uses it."""

    def __init__(self) -> None:
        """Initialize the flow."""
        self._pairing: Pairing | None = None
        self._replace: str | None = None  # The system chosen to be paired again.
        self._progress_task: asyncio.Task[Any] | None = None
        self._reauth_error: str | None = None
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._removed = asyncio.Event()

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> AgentOptionsFlow:
        """Return the flow that changes the options."""
        return AgentOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a computer."""
        return await self.async_step_pair()

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask what to do with the systems of a computer."""
        names = system_names(self._get_reconfigure_entry())
        if not names:
            return await self.async_step_pair_again()
        options = ["pair_again", "add_system"]
        if len(names) > 1:
            options.append("remove_system")
        return self.async_show_menu(step_id="reconfigure", menu_options=options)

    async def async_step_pair_again(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pair a system again, or its replacement."""
        entry = self._get_reconfigure_entry()
        names = system_names(entry)
        if user_input is None and len(names) > 1:
            return self.async_show_form(
                step_id="pair_again", data_schema=_system_schema(names)
            )
        self._replace = user_input[CONF_SYSTEM] if user_input else entry.unique_id
        return await self.async_step_pair()

    async def async_step_add_system(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pair another system of the same computer."""
        return await self.async_step_pair()

    async def async_step_remove_system(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Remove a system, which may be off, but not the last one."""
        entry = self._get_reconfigure_entry()
        names = system_names(entry)
        errors: dict[str, str] = {}
        if user_input is not None:
            if list(names) != [user_input[CONF_SYSTEM]]:
                async_remove_system(self.hass, entry, user_input[CONF_SYSTEM])
                return self.async_abort(reason="system_removed")
            errors["base"] = "last_system"
        elif len(names) < 2:
            # Another one was removed while the menu was open.
            return await self.async_step_reconfigure()
        return self.async_show_form(
            step_id="remove_system", data_schema=_system_schema(names), errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start after the computer was disconnected by its user."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a code only when the user is there to use it."""
        if user_input is not None:
            self._reauth_error = None
            return await self.async_step_pair()
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={"name": self._get_reauth_entry().title},
            errors={"base": self._reauth_error} if self._reauth_error else None,
        )

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the code until it is used or no longer valid."""
        if self._pairing is None:
            await asyncio.shield(self.hass.async_create_task(_async_prepare(self.hass)))
            self._pairing = Pairing(
                self.hass, self.flow_id, self.context.get("entry_id"), self._replace
            )
            self._progress_task = self.hass.async_create_background_task(
                asyncio.wait({self._pairing.outcome}), f"{DOMAIN} pairing"
            )
        if not self._pairing.outcome.done():
            code = self._pairing.code
            return self.async_show_progress(
                step_id="pair",
                progress_action="pair",
                description_placeholders={
                    "code": f"{code[:4]}-{code[4:]}",
                    "example": _example_address(self.hass),
                },
                progress_task=self._progress_task,
            )
        # The next step runs only when someone asks for it. A sleeping phone doesn't.
        # A failed attempt to add a computer waits, so that it can show the reason.
        failed = self._pairing.outcome.result() is not None
        if self._cancel_timer is None and not (failed and self.source == SOURCE_USER):
            self._cancel_timer = async_call_later(
                self.hass,
                BROWSER_TIMEOUT,
                HassJob(self._async_continue, cancel_on_shutdown=True),
            )
        return self.async_show_progress_done(next_step_id="finish")

    async def _async_continue(self, _now: datetime) -> None:
        """Run the last step in place of the browser."""
        with suppress(UnknownFlow):
            await self.hass.config_entries.flow.async_configure(self.flow_id)

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the result. The browser and the timer may run it at the same time."""
        assert self._pairing is not None
        if error := self._pairing.outcome.result():
            if self.source != SOURCE_REAUTH:
                return self.async_abort(reason=error)
            self._async_forget_pairing()
            self._reauth_error = error
            return await self.async_step_reauth_confirm()

        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if CONF_KEY_HASH not in entry.data:
                # Disconnected on the computer again before this step.
                self._async_forget_pairing()
                return await self.async_step_reauth_confirm()
            return self.async_update_and_abort(entry)
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(self._get_reconfigure_entry())

        computer = self._pairing.computer
        assert computer is not None
        await self.async_set_unique_id(computer.agent_id, raise_on_progress=False)
        entry = async_find_entry(self.hass, computer.agent_id)
        if not computer.is_new:
            return self.async_abort(
                reason="paired_again",
                description_placeholders={"name": entry.title if entry else ""},
            )
        if entry is None:
            return self.async_create_entry(
                title=computer.hostname,
                data={
                    CONF_KEY_HASH: computer.key_hash,
                    CONF_HOSTNAME: computer.hostname,
                },
            )

        # The other one is adding the entry and removes this flow when it is done,
        # unless it was the browser and has disconnected meanwhile.
        try:
            async with asyncio.timeout(BROWSER_TIMEOUT):
                await self._removed.wait()
        except TimeoutError:
            if entry.state is not ConfigEntryState.LOADED:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason="added")

    @callback
    def _async_forget_pairing(self) -> None:
        """Drop the code and the timer."""
        if self._cancel_timer:
            self._cancel_timer()
            self._cancel_timer = None
        if self._pairing:
            self._pairing.async_remove()
            self._pairing = None

    @callback
    @override
    def async_remove(self) -> None:
        """Clean up after the flow has ended or was closed."""
        self._removed.set()
        self._async_forget_pairing()
        if (
            self.source == SOURCE_RECONFIGURE
            and (
                entry := self.hass.config_entries.async_get_entry(
                    self.context["entry_id"]
                )
            )
            and entry.state is ConfigEntryState.LOADED
            and CONF_KEY_HASH not in entry.data
        ):
            # Ignored by Home Assistant as long as this flow was open.
            entry.async_start_reauth(self.hass)


class AgentOptionsFlow(OptionsFlow):
    """Changes how the computer is woken."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the broadcast address and the startup time."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input.get(CONF_BROADCAST_ADDRESS)
            if not address or is_ipv4_address(address):
                return self.async_create_entry(data=user_input)
            errors[CONF_BROADCAST_ADDRESS] = "invalid_broadcast_address"
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA,
                self.config_entry.options if user_input is None else user_input,
            ),
            errors=errors,
        )
