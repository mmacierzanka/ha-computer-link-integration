"""Tests for polling, the entities and their actions."""

from datetime import timedelta
import logging
from unittest.mock import MagicMock

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ha_pc_agent.diagnostics import async_get_config_entry_diagnostics
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .conftest import AT, MAC, FakeAgent

SWITCH = "switch.my_pc"
BUTTON = "button.my_pc_cancel_shutdown"
SENSOR = "sensor.my_pc_scheduled_shutdown"
ONLINE = "binary_sensor.my_pc_connectivity"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _poll(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done(wait_background_tasks=True)


async def _switch(hass: HomeAssistant, action: str) -> None:
    await hass.services.async_call(
        "switch", action, {"entity_id": SWITCH}, blocking=True
    )


def _states(hass: HomeAssistant) -> tuple[str, ...]:
    entities = (SWITCH, ONLINE, BUTTON, SENSOR)
    return tuple(hass.states.get(entity).state for entity in entities)


ON = ("on", "on", "unavailable", "unknown")
OFF = ("off", "off", "unavailable", "unknown")
COUNTDOWN = ("off", "on", "unknown", "2026-12-22T20:15:30+00:00")


async def test_turn_off_and_cancel(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """Turning off starts the countdown, turning on or the button cancels it."""
    await _setup(hass, entry)
    assert _states(hass) == ON

    agent.answers(shutdown=AT)
    await _switch(hass, "turn_off")
    assert agent.called("POST")
    assert _states(hass) == COUNTDOWN

    agent.answers()
    await _switch(hass, "turn_on")
    assert agent.called("DELETE")
    assert _states(hass) == ON

    agent.answers(shutdown=AT)
    await _poll(hass)
    assert _states(hass) == COUNTDOWN

    agent.answers()
    await hass.services.async_call(
        "button", "press", {"entity_id": BUTTON}, blocking=True
    )
    assert agent.called("DELETE")
    assert _states(hass) == ON
    magic_packet.assert_not_called()

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_off_at_startup(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    magic_packet: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A computer that is off is a normal state and can be woken."""
    agent.off()
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert _states(hass) == OFF

    await _switch(hass, "turn_off")
    magic_packet.assert_not_called()
    await _switch(hass, "turn_on")
    magic_packet.assert_called_once_with(MAC, ip_address="255.255.255.255")

    agent.answers()
    await _poll(hass)
    assert _states(hass) == ON
    agent.off()
    await _poll(hass)
    assert _states(hass) == OFF

    assert not [
        record
        for record in caplog.records
        if record.levelno > logging.DEBUG and "ha_pc_agent" in record.name
    ]


async def test_turn_on_when_just_gone_off(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """The computer is woken even if the last poll still saw it on."""
    await _setup(hass, entry)
    agent.off()
    await _switch(hass, "turn_on")
    magic_packet.assert_called_once_with(MAC, ip_address="255.255.255.255")
    assert _states(hass) == OFF


async def test_cancel_after_lost_poll(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """A countdown is cancelled even if the last poll got no answer."""
    agent.answers(shutdown=AT)
    await _setup(hass, entry)
    agent.off()
    await _poll(hass)
    assert _states(hass) == OFF

    agent.answers()
    await _switch(hass, "turn_on")
    assert agent.called("DELETE")
    assert _states(hass) == ON
    magic_packet.assert_not_called()


async def test_lost_request(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """A lost request to a computer that is on is an error, not success."""
    await _setup(hass, entry)
    for method, action in (("post", "turn_off"), ("delete", "turn_on")):
        agent.fails(method, "shutdown", exc=aiohttp.ServerDisconnectedError())
        agent.mocker.get(
            "http://192.0.2.10:8127/v1/status",
            json={
                "version": "0.1.0",
                "hostname": "my-pc",
                "shutdown": None,
                "network": None,
            },
        )
        with pytest.raises(HomeAssistantError) as error:
            await _switch(hass, action)
        assert error.value.translation_key == "cannot_connect"
    magic_packet.assert_not_called()


async def test_wake_in_another_subnet(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """The packet goes to the configured broadcast address."""
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "broadcast_address": "198.51.100.255"}
    )
    agent.off()
    await _setup(hass, entry)
    await _switch(hass, "turn_on")
    magic_packet.assert_called_once_with(MAC, ip_address="198.51.100.255")


async def test_wake_failed(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """A packet that can't be sent is reported."""
    agent.off()
    await _setup(hass, entry)
    magic_packet.side_effect = OSError("Network is unreachable")
    with pytest.raises(HomeAssistantError, match="Network is unreachable"):
        await _switch(hass, "turn_on")


async def test_blocked(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """A blocked shutdown gives a translated error."""
    await _setup(hass, entry)
    agent.fails("post", "shutdown", status=409)
    agent.mocker.get("http://192.0.2.10:8127/v1/status", exc=TimeoutError())
    with pytest.raises(HomeAssistantError) as error:
        await _switch(hass, "turn_off")
    assert error.value.translation_key == "blocked"
    assert "blocking shutdown" in str(error.value)


async def test_mac_update(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The stored MAC follows the computer and survives a status without one."""
    await _setup(hass, entry)
    agent.answers(mac="AA:BB:CC:DD:EE:00")
    await _poll(hass)
    assert entry.unique_id == "aa:bb:cc:dd:ee:00"

    agent.answers(mac=None)
    await _poll(hass)
    assert entry.unique_id == "aa:bb:cc:dd:ee:00"
    assert _states(hass) == ON


@pytest.mark.parametrize("during", ["setup", "polling"])
async def test_token_rejected(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry, during: str
) -> None:
    """A rejected token starts reauthentication."""
    if during == "polling":
        await _setup(hass, entry)
    agent.fails(status=401)
    if during == "polling":
        await _poll(hass)
        assert hass.states.get(SWITCH).state == "unknown"
        assert hass.states.get(ONLINE).state == "on"
    else:
        await _setup(hass, entry)

    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_wrong_protocol(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """An agent switched to HTTPS is a problem to report, not a computer that is off."""
    agent.off()
    await _setup(hass, entry)
    assert hass.states.get(ONLINE).state == "off"
    agent.fails(status=400)
    await _poll(hass)
    assert hass.states.get(SWITCH).state == "unknown"
    assert hass.states.get(ONLINE).state == "on"

    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "HTTPS" in entry.reason


async def test_diagnostics(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Diagnostics don't reveal the token, address or identity."""
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "broadcast_address": "198.51.100.255"}
    )
    await _setup(hass, entry)
    text = str(await async_get_config_entry_diagnostics(hass, entry))
    assert "0.1.0" in text
    for private in ("secret", "192.0.2.10", "198.51.100.255", MAC, "my-pc"):
        assert private not in text
