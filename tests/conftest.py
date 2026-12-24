"""Fixtures for the HA Computer Link tests."""

import asyncio
from collections.abc import Awaitable, Callable, Generator
from datetime import timedelta
import re
from typing import Any
from unittest.mock import MagicMock, patch

from aiohttp import ClientResponse, ClientWebSocketResponse
from aiohttp.test_utils import TestClient
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ha_computer_link.const import DOMAIN
from custom_components.ha_computer_link.pairing import hash_key
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

AGENT_ID = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
KEY = "k" * 43
WINDOWS_ID = "1" * 64
WINDOWS_KEY = "w" * 43
MAC = "aa:bb:cc:dd:ee:ff"
PROTOCOL = "ha-computer-link.v1"


class FakeAgent:
    """The program on the computer."""

    def __init__(self, client: TestClient) -> None:
        """Initialize a computer that isn't connected."""
        self.client = client
        self.websocket: ClientWebSocketResponse | None = None

    async def post(self, **changes: Any) -> ClientResponse:
        """Send a pairing request."""
        body = {
            "code": "00000000",
            "agent_id": AGENT_ID,
            "hostname": "my-pc",
            "protocols": [PROTOCOL],
            **changes,
        }
        return await self.client.post(f"/api/{DOMAIN}/pair", json=body)

    async def pair(self, code: str, **changes: Any) -> str:
        """Pair and return the key."""
        response = await self.post(code=code.replace("-", ""), **changes)
        assert response.status == 200
        return (await response.json())["key"]

    async def open(self, key: str = KEY, **kwargs: Any) -> ClientWebSocketResponse:
        """Open the connection and return it after the hello."""
        self.websocket = await self.client.ws_connect(
            f"/api/{DOMAIN}/connect",
            headers={"Authorization": f"Bearer {key}"},
            protocols=[PROTOCOL],
            **kwargs,
        )
        self.hello = await self.websocket.receive_json(timeout=1)
        return self.websocket

    async def refused(
        self, key: str | None = KEY, protocol: str = PROTOCOL, **headers: str
    ) -> tuple[int, str]:
        """Return the answer to an attempt that isn't a WebSocket handshake."""
        headers = {"Sec-WebSocket-Protocol": protocol, **headers}
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        response = await self.client.get(f"/api/{DOMAIN}/connect", headers=headers)
        return response.status, (await response.json())["error"]["code"]

    async def status(self, at: str | None = None, **changes: Any) -> None:
        """Report the state."""
        await self.websocket.send_json(
            {
                "type": "status",
                "time": dt_util.utcnow().isoformat(),
                "version": "0.2.0",
                "hostname": "my-pc",
                "shutdown": {"at": at} if at else None,
                "mac": MAC,
                "added_later": True,
                **changes,
            }
        )
        await self.settle()

    async def connect(self, key: str = KEY, **status: Any) -> ClientWebSocketResponse:
        """Open the connection and report the state."""
        await self.open(key)
        await self.status(**status)
        return self.websocket

    async def command(self) -> dict[str, Any]:
        """Return the next command."""
        return await self.websocket.receive_json(timeout=1)

    async def answer(self, command: dict[str, Any], error: Any = None) -> None:
        """Answer a command."""
        result = {"type": "result", "id": command["id"], "ok": error is None}
        if error:
            result["error"] = error
        await self.websocket.send_json(result)

    async def send(self, **message: Any) -> None:
        """Send any message."""
        await self.websocket.send_json(message)
        await self.settle()

    async def bye(self, reason: str) -> None:
        """Say goodbye and close the connection."""
        await self.websocket.send_json({"type": "bye", "reason": reason})
        await self.websocket.close()
        await self.settle()

    async def settle(self) -> None:
        """Let Home Assistant handle what was sent: an answer comes after it."""
        await self.client.get("/")


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from this repository."""


@pytest.fixture
def expected_lingering_timers() -> bool:
    """Allow the heartbeat that aiohttp starts again after closing a WebSocket.

    It happens when the other side still sends something, e.g. its close frame.
    """
    return True


@pytest.fixture(autouse=True)
def magic_packet() -> Generator[MagicMock]:
    """Never send a real magic packet."""
    with patch("wakeonlan.send_magic_packet") as mock:
        yield mock


@pytest.fixture
async def agent(
    hass: HomeAssistant,
    aiohttp_client: Callable[..., Awaitable[TestClient]],
    socket_enabled: None,
) -> FakeAgent:
    """Return a computer that can reach Home Assistant."""
    assert await async_setup_component(hass, "http", {})
    # Two plugins have the fixture aiohttp_client, and the order in which they are
    # loaded varies. Only one lets views be registered after the server has started.
    hass.http.app._router.freeze = lambda: None
    return FakeAgent(await aiohttp_client(hass.http.app))


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a paired computer that isn't set up yet."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="my-pc",
        unique_id=AGENT_ID,
        data={"key_hash": hash_key(KEY), "mac": MAC},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def dual_boot(hass: HomeAssistant, entry: MockConfigEntry) -> MockConfigEntry:
    """Return the same computer with a second system."""
    hass.config_entries.async_update_entry(
        entry,
        data={
            "key_hash": hash_key(KEY),
            "hostname": "my-pc",
            "os": "Debian GNU/Linux",
            "mac": MAC,
            "more_systems": [
                {
                    "agent_id": WINDOWS_ID,
                    "key_hash": hash_key(WINDOWS_KEY),
                    "hostname": "my-pc",
                    "os": "Windows",
                }
            ],
        },
    )
    return entry


def stored(entry: MockConfigEntry) -> dict[str, Any]:
    """Return the data of an entry without the random button_id of every system."""

    def without_button(system: dict[str, Any]) -> dict[str, Any]:
        assert re.fullmatch("[0-9a-f]{32}", system["button_id"])
        return {key: value for key, value in system.items() if key != "button_id"}

    data = without_button(entry.data)
    if "more_systems" in data:
        data["more_systems"] = [
            without_button(system) for system in data["more_systems"]
        ]
    return data


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the entry."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def pass_time(hass: HomeAssistant, seconds: float) -> None:
    """Run the timers of the next seconds."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await asyncio.sleep(0.01)  # Background tasks aren't waited for below.
    await hass.async_block_till_done()
