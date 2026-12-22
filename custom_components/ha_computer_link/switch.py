"""Switch that wakes and shuts down the computer."""

from collections.abc import Awaitable, Callable
from typing import Any, override

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import AgentError, AgentOfflineError
from .coordinator import AgentConfigEntry
from .entity import AgentEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switch."""
    async_add_entities([ComputerSwitch(entry.runtime_data, "computer")])


class ComputerSwitch(AgentEntity, SwitchEntity):
    """The computer itself."""

    _attr_name = None

    @property
    @override
    def available(self) -> bool:
        """Return True, because a computer that is off can still be woken."""
        return True

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the computer is on and not about to shut down."""
        if not self.coordinator.last_update_success:
            return None
        status = self.coordinator.data
        return status is not None and status.shutdown_at is None

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Cancel the pending shutdown, or wake the computer when it is off."""
        # Tried even if the last poll got no answer: a countdown may be running.
        if await self._async_send(self.coordinator.client.async_cancel_shutdown):
            return

        await self.coordinator.async_wake()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Schedule a shutdown."""
        await self._async_send(self.coordinator.client.async_shutdown)

    async def _async_send(self, request: Callable[[], Awaitable[None]]) -> bool:
        """Send a request and refresh. Return False when the computer is off."""
        try:
            await request()
        except AgentOfflineError:
            if self.coordinator.data is not None:
                await self.coordinator.async_refresh()
            if self.coordinator.data is not None:
                raise  # The computer is on, only this request got lost.
            return False
        except AgentError:
            await self.coordinator.async_refresh()
            raise
        await self.coordinator.async_refresh()
        return True
