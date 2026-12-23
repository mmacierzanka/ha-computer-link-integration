"""Lock of the screen. Unlocking must be allowed on the computer."""

from typing import Any, override

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import AgentConfigEntry
from .entity import AgentEntity

# A command that waited for the previous one could come late.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the lock."""
    async_add_entities([ScreenLock(entry.runtime_data, "screen")])


class ScreenLock(AgentEntity, LockEntity):
    """The lock of the screen."""

    @property
    @override
    def available(self) -> bool:
        """Return whether there is a screen to lock or unlock."""
        return super().available and self.coordinator.data.locked is not None

    @property
    @override
    def is_locked(self) -> bool | None:
        """Return whether the screen is locked."""
        return self.coordinator.data.locked

    @override
    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the screen."""
        await self.coordinator.async_command("lock")

    @override
    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock the screen, if the user allowed it on the computer."""
        if self.coordinator.is_ready and not self.coordinator.data.can_unlock:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unlock_not_allowed"
            )
        await self.coordinator.async_command("unlock")
