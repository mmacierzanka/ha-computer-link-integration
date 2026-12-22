"""Button that cancels a pending shutdown."""

from typing import override

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AgentConfigEntry
from .entity import AgentEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button."""
    async_add_entities([CancelShutdownButton(entry.runtime_data, "cancel_shutdown")])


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
