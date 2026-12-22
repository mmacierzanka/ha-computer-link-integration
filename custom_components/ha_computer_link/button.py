"""Buttons that cancel a pending shutdown and act as a power button."""

import asyncio
import logging
from typing import override

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import AgentOfflineError
from .coordinator import AgentConfigEntry, AgentCoordinator
from .entity import AgentEntity

# Queued presses of the power button would act on a state changed by the first one.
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
        ]
    )


class CancelShutdownButton(AgentEntity, ButtonEntity):
    """Cancels the pending shutdown."""

    @property
    @override
    def available(self) -> bool:
        """Return whether there is a shutdown to cancel."""
        status = self.coordinator.data
        return (
            super().available and status is not None and status.shutdown_at is not None
        )

    @override
    async def async_press(self) -> None:
        """Cancel the shutdown."""
        try:
            await self.coordinator.client.async_cancel_shutdown()
        finally:
            await self.coordinator.async_refresh()


class PowerButton(AgentEntity, ButtonEntity):
    """Wakes the computer when it is off, shuts it down when it is on."""

    def __init__(self, coordinator: AgentCoordinator, key: str) -> None:
        """Initialize the button."""
        super().__init__(coordinator, key)
        self._press_lock = asyncio.Lock()

    @property
    @override
    def available(self) -> bool:
        """Return True, because a computer that is off can still be woken."""
        return True

    @override
    async def async_press(self) -> None:
        """Wake or shut down the computer, depending on its current state."""
        if self._press_lock.locked():
            _LOGGER.debug("Ignored a press during the previous one")
            return
        async with self._press_lock:
            await self._async_wake_or_shut_down()

    async def _async_wake_or_shut_down(self) -> None:
        """Read the current state and act on it."""
        client = self.coordinator.client
        # The last poll may be older than another press or a manual shutdown.
        try:
            status = await client.async_get_status()
        except AgentOfflineError:
            await self.coordinator.async_wake()
            return
        if status.shutdown_at is not None:
            return
        try:
            await client.async_shutdown()
        finally:
            await self.coordinator.async_refresh()
