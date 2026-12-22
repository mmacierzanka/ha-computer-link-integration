"""Coordinator for the HA Computer Link integration."""

from datetime import timedelta
from functools import partial
import logging
from typing import override

import wakeonlan

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_BROADCAST_ADDRESS,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_TOKEN,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    AgentAuthError,
    AgentClient,
    AgentError,
    AgentOfflineError,
    AgentStatus,
)
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

type AgentConfigEntry = ConfigEntry[AgentCoordinator]


class AgentCoordinator(DataUpdateCoordinator[AgentStatus | None]):
    """Polls one computer. The data is None while the computer is off."""

    config_entry: AgentConfigEntry

    def __init__(self, hass: HomeAssistant, entry: AgentConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=entry.title,
            config_entry=entry,
            update_interval=timedelta(seconds=10),
            always_update=False,
        )
        self.client = AgentClient(
            async_get_clientsession(hass, entry.data[CONF_VERIFY_SSL]),
            entry.data[CONF_HOST],
            entry.data[CONF_PORT],
            entry.data[CONF_TOKEN],
            entry.data[CONF_SSL],
        )

    @override
    async def _async_update_data(self) -> AgentStatus | None:
        """Fetch the status and keep the stored MAC address up to date."""
        try:
            status = await self.client.async_get_status()
        except AgentOfflineError:
            return None
        except AgentAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key=err.key
            ) from err
        except AgentError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key=err.key
            ) from err

        if (
            status.mac
            and status.mac != self.config_entry.unique_id
            and not self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN, status.mac
            )
        ):
            self.hass.config_entries.async_update_entry(
                self.config_entry, unique_id=status.mac
            )
        return status

    async def async_wake(self) -> None:
        """Send a magic packet to the computer."""
        address = (
            self.config_entry.data.get(CONF_BROADCAST_ADDRESS) or "255.255.255.255"
        )
        try:
            await self.hass.async_add_executor_job(
                partial(
                    wakeonlan.send_magic_packet,
                    self.config_entry.unique_id,
                    ip_address=address,
                )
            )
        except OSError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="wake_failed",
                translation_placeholders={"error": str(err)},
            ) from err
