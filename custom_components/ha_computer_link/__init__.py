"""The HA Computer Link integration."""

from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .const import CONF_KEY_HASH, DOMAIN
from .coordinator import AgentConfigEntry, AgentCoordinator
from .notifications import DATA_NOTIFICATIONS
from .services import async_register_actions
from .systems import async_repair_systems
from .views import async_register_views, outdated_issue_id

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.BUTTON,
    Platform.LOCK,
    Platform.NOTIFY,
    Platform.SENSOR,
    Platform.SWITCH,
]

# Entities of earlier versions, replaced by the state sensor and the lock.
REMOVED_ENTITIES = [
    (Platform.BINARY_SENSOR, "online"),
    (Platform.BUTTON, "lock"),
    (Platform.SENSOR, "scheduled_shutdown"),
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the addresses that the computers connect to and the actions."""
    async_register_views(hass)
    async_register_actions(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: AgentConfigEntry) -> bool:
    """Set up a computer from a config entry."""
    registry = er.async_get(hass)
    for platform, key in REMOVED_ENTITIES:
        if entity_id := registry.async_get_entity_id(
            platform, DOMAIN, f"{entry.entry_id}_{key}"
        ):
            registry.async_remove(entity_id)

    async_repair_systems(hass, entry)
    integration = await async_get_integration(hass, DOMAIN)
    coordinator = AgentCoordinator(hass, entry, str(integration.version))
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.async_stop)
    entry.async_on_unload(entry.add_update_listener(coordinator.async_entry_updated))
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, coordinator.async_stop)
    )
    entry.async_on_unload(
        lambda: ir.async_delete_issue(hass, DOMAIN, outdated_issue_id(entry))
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if CONF_KEY_HASH not in entry.data:
        entry.async_start_reauth(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AgentConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: AgentConfigEntry) -> None:
    """End what Home Assistant leaves open."""
    # The connection is still there after a failed unload.
    if coordinator := getattr(entry, "runtime_data", None):
        coordinator.async_stop()
    hass.data.get(DATA_NOTIFICATIONS, {}).pop(entry.entry_id, None)
    for flow in list(entry.async_get_active_flows(hass, {SOURCE_RECONFIGURE})):
        hass.config_entries.flow.async_abort(flow["flow_id"])
