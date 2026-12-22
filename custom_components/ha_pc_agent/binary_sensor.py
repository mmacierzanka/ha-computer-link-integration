"""Binary sensor that shows whether the computer is online."""

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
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
    """Set up the binary sensor."""
    async_add_entities([OnlineBinarySensor(entry.runtime_data, "online")])


class OnlineBinarySensor(AgentEntity, BinarySensorEntity):
    """Whether the computer answers, also during a countdown."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    @override
    def available(self) -> bool:
        """Return True, because no answer means offline."""
        return True

    @property
    @override
    def is_on(self) -> bool:
        """Return whether the computer answers."""
        # A failed update means a wrong answer, no answer is a successful None.
        return (
            not self.coordinator.last_update_success
            or self.coordinator.data is not None
        )
