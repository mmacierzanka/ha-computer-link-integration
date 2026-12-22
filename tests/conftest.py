"""Fixtures for the HA Computer Link tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.ha_computer_link.const import DOMAIN
from homeassistant.core import HomeAssistant

MAC = "aa:bb:cc:dd:ee:ff"
URL = "http://192.0.2.10:8127/v1"
AT = "2026-12-22T20:15:30Z"
DATA = {
    "host": "192.0.2.10",
    "port": 8127,
    "ssl": False,
    "verify_ssl": True,
    "token": "secret",
}


class FakeAgent:
    """Answers for the computer through the mocked aiohttp session."""

    def __init__(self, mocker: AiohttpClientMocker) -> None:
        """Start with a computer that is on."""
        self.mocker = mocker
        self.answers()

    def answers(
        self, *, shutdown: str | None = None, mac: str | None = MAC, url: str = URL
    ) -> None:
        """Let the computer be on."""
        self.mocker.clear_requests()
        self.mocker.get(
            f"{url}/status",
            json={
                "version": "0.1.0",
                "hostname": "my-pc",
                "shutdown": {"at": shutdown} if shutdown else None,
                "network": {"interface": "eth0", "mac": mac} if mac else None,
                "added_later": True,
            },
        )
        self.mocker.post(f"{url}/shutdown", status=202, json={"at": AT})
        self.mocker.delete(f"{url}/shutdown", status=204)

    def fails(self, method: str = "get", path: str = "status", **kwargs) -> None:
        """Replace all answers with one failing endpoint."""
        self.mocker.clear_requests()
        self.mocker.request(method, f"{URL}/{path}", **kwargs)

    def off(self) -> None:
        """Turn the computer off."""
        self.mocker.clear_requests()
        for method, path in (
            ("get", "status"),
            ("post", "shutdown"),
            ("delete", "shutdown"),
        ):
            self.mocker.request(
                method, f"{URL}/{path}", exc=aiohttp.ServerTimeoutError()
            )

    def called(self, method: str) -> bool:
        """Return whether a request with the method was sent."""
        return any(call[0].upper() == method for call in self.mocker.mock_calls)


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from this repository."""


@pytest.fixture(autouse=True)
def magic_packet() -> Generator[MagicMock]:
    """Never send a real magic packet."""
    with patch("wakeonlan.send_magic_packet") as mock:
        yield mock


@pytest.fixture
def agent(aioclient_mock: AiohttpClientMocker) -> FakeAgent:
    """Return the agent of a computer that is on."""
    return FakeAgent(aioclient_mock)


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry that isn't set up yet."""
    entry = MockConfigEntry(domain=DOMAIN, title="my-pc", unique_id=MAC, data=DATA)
    entry.add_to_hass(hass)
    return entry
