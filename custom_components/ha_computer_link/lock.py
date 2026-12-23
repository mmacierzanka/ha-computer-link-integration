"""Lock that also unlocks the screen, for users who allowed it on the computer."""

from typing import Any, override

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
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
    """Set up the lock, or wait until unlocking is allowed for the first time."""
    coordinator = entry.runtime_data
    lock = ScreenLock(coordinator, "screen")
    added = False

    @callback
    def async_add(known: bool = False) -> None:
        nonlocal added
        if not added and (known or coordinator.data.can_unlock):
            added = True
            async_add_entities([lock])

    entry.async_on_unload(coordinator.async_add_listener(async_add))
    async_add(
        er.async_get(hass).async_get_entity_id(LOCK_DOMAIN, DOMAIN, lock.unique_id)
        is not None
    )


class ScreenLock(AgentEntity, LockEntity):
    """The lock of the screen."""

    @property
    @override
    def available(self) -> bool:
        """Return whether there is a screen that may be unlocked."""
        state = self.coordinator.data
        return super().available and state.can_unlock and state.locked is not None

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
        """Unlock the screen."""
        await self.coordinator.async_command("unlock")
