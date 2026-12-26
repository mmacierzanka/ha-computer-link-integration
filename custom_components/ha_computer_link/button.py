"""Buttons that restart, cancel a countdown and act as a power button."""

import asyncio
import logging
from typing import override

from homeassistant.components.button import ButtonEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_AGENT_ID, CONF_BUTTON_ID, CONF_OS, DOMAIN
from .coordinator import AgentConfigEntry, AgentCoordinator
from .entity import AgentEntity
from .systems import get_systems, restart_names

# A command that waited for the previous one could come late.
PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""
    async_add_entities(
        [
            CancelShutdownButton(entry.runtime_data, "cancel_shutdown"),
            PowerButton(entry.runtime_data, "power"),
            RestartButton(entry.runtime_data, "restart"),
        ]
    )
    coordinator = entry.runtime_data
    registry = er.async_get(hass)
    added: set[str] = set()

    @callback
    def update_restart_into_buttons() -> None:
        """Add the buttons of new systems and remove those of the systems gone."""
        names = restart_names(entry)
        buttons = [
            button
            for system in get_systems(entry)
            if system[CONF_AGENT_ID] in names
            and (button := RestartIntoButton(coordinator, system[CONF_BUTTON_ID]))
            # The entity ID comes from the first name and stays, so wait for the os.
            and (
                CONF_OS in system
                or registry.async_get_entity_id(
                    Platform.BUTTON, DOMAIN, button.unique_id
                )
            )
        ]
        unique_ids = {button.unique_id for button in buttons}
        for old in er.async_entries_for_config_entry(registry, entry.entry_id):
            if (
                old.unique_id.startswith(f"{entry.entry_id}_restart_into_")
                and old.unique_id not in unique_ids
            ):
                registry.async_remove(old.entity_id)
        if new := [button for button in buttons if button.unique_id not in added]:
            async_add_entities(new)
        added.clear()
        added.update(unique_ids)

    update_restart_into_buttons()
    entry.async_on_unload(coordinator.async_add_listener(update_restart_into_buttons))


class CancelShutdownButton(AgentEntity, ButtonEntity):
    """Cancels the pending shutdown or restart."""

    @property
    @override
    def available(self) -> bool:
        """Return whether there is a countdown to cancel."""
        return super().available and self.coordinator.data.shutdown_at is not None

    @override
    async def async_press(self) -> None:
        """Cancel the countdown."""
        await self.coordinator.async_command("cancel_shutdown")


class PowerButton(AgentEntity, ButtonEntity):
    """Wakes the computer when it is off, shuts it down when it is on."""

    def __init__(self, coordinator: AgentCoordinator, key: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, key)
        self._press_lock = asyncio.Lock()

    @override
    async def async_press(self) -> None:
        """Wake or shut down the computer, depending on its current state."""
        if self._press_lock.locked():
            _LOGGER.debug("Ignored a press during the previous one")
            return
        async with self._press_lock:
            if not self.coordinator.is_ready:
                await self.coordinator.async_wake()
            elif self.coordinator.data.shutdown_at is None:
                await self.coordinator.async_command("shutdown")


class RestartButton(AgentEntity, ButtonEntity):
    """Restarts the computer."""

    @property
    @override
    def available(self) -> bool:
        """Return whether the computer is connected and its agent can restart it."""
        return super().available and self.coordinator.data.os is not None

    @override
    async def async_press(self) -> None:
        """Schedule a restart."""
        await self.coordinator.async_command("restart")


class RestartIntoButton(AgentEntity, ButtonEntity):
    """Restarts the computer into one of its systems."""

    def __init__(self, coordinator: AgentCoordinator, button_id: str) -> None:
        """Initialize the button of the system with this button_id."""
        super().__init__(coordinator, "restart_into")
        self._attr_unique_id = f"{self._attr_unique_id}_{button_id}"
        self._button_id = button_id
        self._agent_id: str | None = None
        self._update_system()

    @callback
    def _update_system(self) -> None:
        """Follow the system, whose name and agent_id can change."""
        entry = self.coordinator.config_entry
        names = restart_names(entry)
        for system in get_systems(entry):
            agent_id = system[CONF_AGENT_ID]
            if system.get(CONF_BUTTON_ID) == self._button_id and agent_id in names:
                self._agent_id = agent_id
                self._attr_translation_placeholders = {"system": names[agent_id]}
                # Home Assistant expects that the name never changes and caches it.
                self.__dict__.pop("name", None)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Show the new state and name."""
        self._update_system()
        super()._handle_coordinator_update()

    @property
    @override
    def available(self) -> bool:
        """Return whether the running system can start this one."""
        return (
            super().available
            and self._agent_id in self.coordinator.data.restart_targets
        )

    @override
    async def async_press(self) -> None:
        """Schedule a restart into this system."""
        await self.coordinator.async_command("restart_into", agent_id=self._agent_id)
