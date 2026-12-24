"""Diagnostics for the HA Computer Link integration."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_BROADCAST_ADDRESS, CONF_MAC
from homeassistant.core import HomeAssistant

from .const import CONF_AGENT_ID, CONF_BOOT_ENTRY, CONF_HOSTNAME, CONF_KEY_HASH
from .coordinator import AgentConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AgentConfigEntry
) -> dict[str, Any]:
    """Return the configuration and the last known state."""
    return async_redact_data(
        {
            "config": dict(entry.data),
            "options": dict(entry.options),
            "has_connection": entry.runtime_data.is_ready,
            "state": asdict(entry.runtime_data.data),
        },
        {
            CONF_AGENT_ID,
            CONF_BOOT_ENTRY,
            CONF_BROADCAST_ADDRESS,
            CONF_HOSTNAME,
            CONF_KEY_HASH,
            CONF_MAC,
            "restart_targets",
        },
    )
