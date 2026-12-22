"""Diagnostics for the HA Computer Link integration."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import (
    CONF_BROADCAST_ADDRESS,
    CONF_HOST,
    CONF_MAC,
    CONF_TOKEN,
)
from homeassistant.core import HomeAssistant

from .coordinator import AgentConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AgentConfigEntry
) -> dict[str, Any]:
    """Return the configuration and the last status."""
    status = entry.runtime_data.data
    return async_redact_data(
        {"config": dict(entry.data), "status": asdict(status) if status else None},
        {CONF_BROADCAST_ADDRESS, CONF_HOST, CONF_TOKEN, CONF_MAC, "hostname"},
    )
