"""Client for the network API of HA Computer Link."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import aiohttp
from yarl import URL

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import format_mac

from .const import DOMAIN

# Must stay below the polling interval.
TIMEOUT = aiohttp.ClientTimeout(total=5)


class AgentError(HomeAssistantError):
    """The agent answered with something unexpected."""

    key = "unexpected_response"

    def __init__(self) -> None:
        """Initialize with the translated message of the class."""
        super().__init__(translation_domain=DOMAIN, translation_key=self.key)


class AgentOfflineError(AgentError):
    """Nothing answers at the address."""

    key = "cannot_connect"


class AgentAuthError(AgentError):
    """The agent rejected the token."""

    key = "invalid_auth"


class AgentCertificateError(AgentError):
    """The certificate of the agent can't be trusted."""

    key = "invalid_certificate"


class AgentBlockedError(AgentError):
    """Another program on the computer is blocking shutdown."""

    key = "blocked"


@dataclass(frozen=True)
class AgentStatus:
    """The part of the agent's status that the integration uses."""

    hostname: str
    version: str
    mac: str | None
    shutdown_at: datetime | None


class AgentClient:
    """Client for one computer."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        port: int,
        token: str,
        https: bool,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._host = host
        self._port = port
        self._scheme = "https" if https else "http"
        self._headers = {"Authorization": f"Bearer {token}"}

    async def async_get_status(self) -> AgentStatus:
        """Return the current status."""
        data = await self._async_request("GET", "status")
        try:
            network = data["network"]
            shutdown = data["shutdown"]
            return AgentStatus(
                hostname=data["hostname"],
                version=data["version"],
                # Interfaces without a hardware address, e.g. VPN tunnels.
                mac=format_mac(network["mac"]) if network and network["mac"] else None,
                shutdown_at=datetime.fromisoformat(shutdown["at"])
                if shutdown
                else None,
            )
        except (KeyError, TypeError, ValueError) as err:
            raise AgentError from err

    async def async_shutdown(self) -> None:
        """Schedule a shutdown."""
        await self._async_request("POST", "shutdown")

    async def async_cancel_shutdown(self) -> None:
        """Cancel the pending shutdown."""
        await self._async_request("DELETE", "shutdown")

    async def _async_request(self, method: str, endpoint: str) -> Any:
        """Send a request and return the decoded body, None when there is none."""
        try:
            url = URL.build(
                scheme=self._scheme,
                host=self._host,
                port=self._port,
                path=f"/v1/{endpoint}",
            )
        except ValueError as err:  # Not a host name.
            raise AgentOfflineError from err
        try:
            async with self._session.request(
                method, url, headers=self._headers, timeout=TIMEOUT
            ) as response:
                if response.status == 401:
                    raise AgentAuthError
                if response.status == 409 and method == "POST":
                    raise AgentBlockedError
                response.raise_for_status()
                return None if response.status == 204 else await response.json()
        except aiohttp.ClientConnectorCertificateError as err:
            raise AgentCertificateError from err
        except aiohttp.ClientSSLError as err:
            # Something answers, but not with HTTPS.
            raise AgentError from err
        except (TimeoutError, aiohttp.ClientConnectionError) as err:
            raise AgentOfflineError from err
        except (aiohttp.ClientError, ValueError) as err:
            raise AgentError from err
