"""Tests for the config flow."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_computer_link.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import DATA, MAC, FakeAgent

ERRORS = [
    ({"exc": TimeoutError()}, "cannot_connect"),
    ({"exc": aiohttp.ServerDisconnectedError()}, "cannot_connect"),
    ({"status": 401}, "invalid_auth"),
    (
        {"exc": aiohttp.ClientConnectorCertificateError(MagicMock(), Exception())},
        "invalid_certificate",
    ),
    (
        {"exc": aiohttp.ClientConnectorSSLError(MagicMock(), OSError())},
        "unexpected_response",
    ),
    ({"status": 400}, "unexpected_response"),
    ({"status": 409}, "unexpected_response"),
    ({"text": "<html>"}, "unexpected_response"),
    ({"json": {"status": "ok"}}, "unexpected_response"),
    (
        {
            "json": {
                "version": "0.1.0",
                "hostname": "my-pc",
                "shutdown": None,
                "network": None,
            }
        },
        "no_mac",
    ),
]


async def _start_user_flow(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    return result["flow_id"]


async def test_user(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A computer can be added."""
    flow_id = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, DATA)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "my-pc"
    assert result["data"] == DATA
    assert result["result"].unique_id == MAC


@pytest.mark.parametrize(("answer", "error"), ERRORS)
async def test_user_errors(
    hass: HomeAssistant, agent: FakeAgent, answer: dict, error: str
) -> None:
    """Every problem has its own message and can be fixed in the same form."""
    flow_id = await _start_user_flow(hass)
    agent.fails(**answer)
    result = await hass.config_entries.flow.async_configure(flow_id, DATA)
    assert result["errors"] == {"base": error}

    agent.answers()
    result = await hass.config_entries.flow.async_configure(flow_id, DATA)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("verify", [True, False])
async def test_certificate_verification(
    hass: HomeAssistant, agent: FakeAgent, verify: bool
) -> None:
    """The check and polling verify the certificate unless the user turned it off."""
    component = "custom_components.ha_computer_link"
    flow_id = await _start_user_flow(hass)
    with (
        patch(
            f"{component}.config_flow.async_get_clientsession",
            wraps=async_get_clientsession,
        ) as check,
        patch(
            f"{component}.coordinator.async_get_clientsession",
            wraps=async_get_clientsession,
        ) as polling,
    ):
        await hass.config_entries.flow.async_configure(
            flow_id, {**DATA, "verify_ssl": verify}
        )
        await hass.async_block_till_done()
    check.assert_called_once_with(hass, verify)
    polling.assert_called_once_with(hass, verify)


async def test_invalid_host(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A URL in place of the host is reported in the form."""
    flow_id = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**DATA, "host": "http://192.0.2.10/"}
    )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_broadcast_address(hass: HomeAssistant, agent: FakeAgent) -> None:
    """Only an IPv4 address is accepted."""
    flow_id = await _start_user_flow(hass)
    for address in ("192.0.2.256", "2001:db8::1", "my-pc"):
        result = await hass.config_entries.flow.async_configure(
            flow_id, {**DATA, "broadcast_address": address}
        )
        assert result["errors"] == {"broadcast_address": "invalid_broadcast_address"}

    data = {**DATA, "broadcast_address": "192.0.2.255"}
    result = await hass.config_entries.flow.async_configure(flow_id, data)
    assert result["data"] == data


async def test_reconfigure_clears_broadcast_address(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Clearing the field removes the address and keeps the token."""
    hass.config_entries.async_update_entry(
        entry, data={**DATA, "broadcast_address": "192.0.2.255"}
    )
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {key: value for key, value in DATA.items() if key != "token"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == DATA


async def test_already_configured(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The same computer can't be added twice."""
    flow_id = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, DATA)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Reauthentication replaces only the token."""
    result = await entry.start_reauth_flow(hass)
    assert list(result["data_schema"].schema) == ["token"]

    agent.fails(status=401)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"token": "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    agent.answers()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"token": "new"}
    )
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**DATA, "token": "new"}


async def test_no_mac_after_setup(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """A configured computer keeps its MAC when the agent reports none."""
    agent.answers(mac=None)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"token": "new"}
    )
    assert result["reason"] == "reauth_successful"

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {key: value for key, value in DATA.items() if key != "token"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["token"] == "new"
    assert entry.unique_id == MAC


@pytest.mark.parametrize("token", [{}, {"token": "new"}])
async def test_reconfigure(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry, token: dict
) -> None:
    """The address, HTTPS and optionally the token change; the MAC may follow."""
    result = await entry.start_reconfigure_flow(hass)
    new = {"host": "192.0.2.20", "port": 8443, "ssl": True, "verify_ssl": False}
    agent.answers(mac="aa:bb:cc:dd:ee:00", url="https://192.0.2.20:8443/v1")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**new, **token}
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {**DATA, **new, **token}
    assert entry.unique_id == "aa:bb:cc:dd:ee:00"


async def test_reconfigure_errors(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """A failed check and the address of another configured computer change nothing."""
    other = MockConfigEntry(domain=DOMAIN, unique_id="aa:bb:cc:dd:ee:00")
    other.add_to_hass(hass)
    address = {key: value for key, value in DATA.items() if key != "token"}

    result = await entry.start_reconfigure_flow(hass)
    agent.off()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], address)
    assert result["errors"] == {"base": "cannot_connect"}

    agent.answers(mac="aa:bb:cc:dd:ee:00")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], address)
    assert result["reason"] == "already_configured"
    assert entry.unique_id == MAC


def test_translations_have_the_same_keys() -> None:
    """Both languages are complete."""

    def keys(value: dict | str) -> dict | None:
        if isinstance(value, str):
            return None
        return {key: keys(item) for key, item in value.items()}

    path = (
        Path(__file__).parent.parent / "custom_components/ha_computer_link/translations"
    )
    english, polish = (
        json.loads((path / f"{language}.json").read_text()) for language in ("en", "pl")
    )
    assert keys(english) == keys(polish)
