"""Sensor with the state of the computer."""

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
    async_add_entities([StateSensor(entry.runtime_data, "state")])


class StateSensor(AgentEntity, SensorEntity):
    """What the computer is doing."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["off", "starting", "on", "locked", "shutting_down", "asleep"]  # noqa: RUF012

    @property
    @override
    def native_value(self) -> str | None:
        """Return the state, None until it is known after the setup."""
        state = self.coordinator.data
        if state.connected:
            if state.shutdown_at is not None:
                return "shutting_down"
            return "locked" if state.locked else "on"
        if self.coordinator.is_starting:
            return "starting"
        if state.connected is None:
            return None
        return "asleep" if state.asleep else "off"
