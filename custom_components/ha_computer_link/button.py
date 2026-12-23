"""Buttons that restart, lock, cancel a countdown and act as a power button."""

import asyncio
import logging
from typing import override

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AgentConfigEntry, AgentCoordinator
from .entity import AgentEntity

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
            LockButton(entry.runtime_data, "lock"),
            PowerButton(entry.runtime_data, "power"),
            RestartButton(entry.runtime_data, "restart"),
        ]
    )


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


class LockButton(AgentEntity, ButtonEntity):
    """Locks the screen."""

    @property
    @override
    def available(self) -> bool:
        """Return whether there is an unlocked screen."""
        return super().available and self.coordinator.data.locked is False

    @override
    async def async_press(self) -> None:
        """Lock the screen."""
        await self.coordinator.async_command("lock")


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
