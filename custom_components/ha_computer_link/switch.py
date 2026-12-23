"""Switch that wakes and shuts down the computer."""

from typing import Any, override

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AgentConfigEntry, NoAnswerError
from .entity import AgentEntity

# A command that waited for the previous one could come late.
PARALLEL_UPDATES = 0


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
    def is_on(self) -> bool | None:
        """Return whether the computer is on or will be, not about to shut down."""
        if self.coordinator.is_restarting or self.coordinator.is_starting:
            return True
        state = self.coordinator.data
        return state.connected and (state.shutdown_at is None or state.restart)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return what the sensors show: a tile card has attributes of one entity."""
        return {
            "computer_state": self.coordinator.computer_state,
            "operating_system": self.coordinator.data.os,
        }

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Cancel the pending shutdown, or wake the computer when it is off."""
        if self.coordinator.is_ready and self.coordinator.data.restart:
            return
        try:
            await self.coordinator.async_command("cancel_shutdown")
        except NoAnswerError:
            await self.coordinator.async_wake()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Schedule a shutdown."""
        await self.coordinator.async_command("shutdown")
