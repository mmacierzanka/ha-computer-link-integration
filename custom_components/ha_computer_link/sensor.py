"""Sensor with the time of the pending shutdown."""

from datetime import datetime
from typing import override

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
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
    """Set up the sensor."""
    async_add_entities(
        [ScheduledShutdownSensor(entry.runtime_data, "scheduled_shutdown")]
    )


class ScheduledShutdownSensor(AgentEntity, SensorEntity):
    """The time of the pending shutdown."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return the time, None when no shutdown is pending."""
        status = self.coordinator.data
        return status.shutdown_at if status else None
