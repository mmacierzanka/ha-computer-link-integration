"""Base entity for the HA Computer Link integration."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AgentCoordinator


class AgentEntity(CoordinatorEntity[AgentCoordinator]):
    """An entity of one computer."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AgentCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        # The ID of the computer changes when it is replaced, the entry ID can't.
        entry = coordinator.config_entry
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name=entry.title
        )
