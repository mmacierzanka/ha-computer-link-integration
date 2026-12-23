"""Notify entity for a title and a message only."""

from typing import override

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AgentConfigEntry
from .entity import AgentEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the notify entity."""
    async_add_entities([ComputerNotifyEntity(entry.runtime_data, "notifications")])


class ComputerNotifyEntity(AgentEntity, NotifyEntity):
    """Shows notifications on the computer."""

    _attr_supported_features = NotifyEntityFeature.TITLE

    @override
    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send a notification."""
        self.coordinator.async_notify(message, title)
