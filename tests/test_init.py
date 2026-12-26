"""Tests for the connection, the entities and their actions."""

import asyncio
from datetime import timedelta
import logging
from typing import Any
from unittest.mock import MagicMock, patch

from aiohttp import WSMsgType, web
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ha_computer_link.const import DOMAIN
from custom_components.ha_computer_link.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.ha_computer_link.pairing import hash_key
from custom_components.ha_computer_link.systems import async_remove_system
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    AGENT_ID,
    KEY,
    MAC,
    PROTOCOL,
    WINDOWS_ID,
    WINDOWS_KEY,
    FakeAgent,
    pass_time,
    setup,
    stored,
)

SWITCH = "switch.my_pc"
CANCEL = "button.my_pc_cancel_countdown"
STATE = "sensor.my_pc_state"
SCREEN = "lock.my_pc_screen_lock"
POWER = "button.my_pc_power_button"
RESTART = "button.my_pc_restart"
SYSTEM = "sensor.my_pc_operating_system"

AT = "2026-12-22T20:15:30Z"
REBOOT = {"os": "Debian GNU/Linux", "shutdown": {"at": AT, "type": "reboot"}}
UNKNOWN = ("unknown", "unknown", "unavailable")
ON = ("on", "on", "unavailable")
OFF = ("off", "off", "unavailable")
ASLEEP = ("off", "asleep", "unavailable")
STARTING = ("on", "starting", "unavailable")
COUNTDOWN = ("off", "shutting_down", "unknown")
RESTART_COUNTDOWN = ("on", "restarting", "unknown")
RESTARTING = ("on", "restarting", "unavailable")


def _states(hass: HomeAssistant) -> tuple[str, ...]:
    """Return the main states. The attributes of the switch always match the sensors."""
    attributes = hass.states.get(SWITCH).attributes
    for key, sensor in (("computer_state", STATE), ("operating_system", SYSTEM)):
        assert (attributes[key] or "unknown") == hass.states.get(sensor).state
    return tuple(hass.states.get(entity).state for entity in (SWITCH, STATE, CANCEL))


def _act(hass: HomeAssistant, action: str) -> asyncio.Task[None]:
    """Start an action of an entity, so that the test can answer the command."""
    domain, service, entity = {
        "on": ("switch", "turn_on", SWITCH),
        "off": ("switch", "turn_off", SWITCH),
        "cancel": ("button", "press", CANCEL),
        "lock": ("lock", "lock", SCREEN),
        "unlock": ("lock", "unlock", SCREEN),
        "power": ("button", "press", POWER),
        "restart": ("button", "press", RESTART),
    }[action]
    return hass.async_create_task(
        hass.services.async_call(domain, service, {"entity_id": entity}, blocking=True)
    )


async def _fails(call: asyncio.Task[None]) -> str:
    """Return the translation key of the error."""
    with pytest.raises(HomeAssistantError) as error:
        await call
    assert str(error.value) != error.value.translation_key
    return error.value.translation_key


@pytest.fixture
async def loaded(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> MockConfigEntry:
    """Return the entry after its setup, before the computer connects."""
    await setup(hass, entry)
    return entry


async def test_hello(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Home Assistant speaks first and sends the address of the device page."""
    websocket = await agent.open()
    assert websocket.protocol == PROTOCOL
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), loaded.entry_id)
    assert agent.hello == {
        "type": "hello",
        "version": "0.6.2",
        "device_path": f"/config/devices/device/{device.id}",
        "systems": [],
    }
    assert _states(hass) == UNKNOWN


async def test_order_of_checks(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The key comes first, then the entry, the version and the handshake."""
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    assert await async_setup_component(hass, DOMAIN, {})
    for key in (None, "", "unknown", "ż"):
        assert await agent.refused(key, "none") == (401, "invalid_key")
    assert await agent.refused(KEY, "none") == (503, "not_ready")

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    assert await agent.refused(KEY, "none") == (400, "agent_outdated")
    assert await agent.refused() == (400, "websocket_blocked")


@pytest.mark.parametrize("error", ["agent_outdated", "integration_outdated"])
async def test_outdated(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, error: str
) -> None:
    """Only a computer with a valid key creates a repair issue."""
    protocol = "ha-computer-link.v" + ("0" if error == "agent_outdated" else "2")
    issues = ir.async_get(hass).issues
    await agent.refused("unknown", protocol)
    assert not issues

    assert await agent.refused(KEY, protocol) == (400, error)
    [issue] = issues.values()
    assert issue.translation_key == error
    assert issue.translation_placeholders == {"name": "my-pc"}

    await agent.open()
    assert not issues
    await agent.refused(KEY, protocol)
    assert len(issues) == 1
    await hass.config_entries.async_remove(loaded.entry_id)
    assert not issues


async def test_highest_common_version(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """A newer agent that still knows this version is accepted."""
    async with agent.client.ws_connect(
        f"/api/{DOMAIN}/connect",
        headers={"Authorization": f"Bearer {KEY}"},
        protocols=["ha-computer-link.v2", PROTOCOL],
    ) as websocket:
        assert websocket.protocol == PROTOCOL


async def test_countdown(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """Turning off starts the countdown, turning on or the button cancels it."""
    await agent.connect()
    assert _states(hass) == ON

    for start, cancel in (("off", "on"), ("power", "cancel")):
        call = _act(hass, start)
        command = await agent.command()
        assert command["type"] == "command"
        assert command["action"] == "shutdown"
        await agent.status(AT)
        assert not call.done()
        await agent.answer(command)
        await call
        assert _states(hass) == COUNTDOWN

        call = _act(hass, cancel)
        command = await agent.command()
        assert command["action"] == "cancel_shutdown"
        await agent.status()
        await agent.answer(command)
        await call
        assert _states(hass) == ON
    assert command["id"] == 4
    magic_packet.assert_not_called()


async def test_lock(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The lock follows the screen, whether or not unlocking is allowed."""

    def screen() -> str:
        return hass.states.get(SCREEN).state

    assert screen() == "unavailable"
    await agent.connect()
    assert screen() == "unavailable"
    await agent.status(locked=None, can_unlock=True)
    assert _states(hass) == ON
    assert screen() == "unavailable"

    await agent.status(locked=False)  # An older agent.
    assert _states(hass) == ON
    assert screen() == "unlocked"
    attributes = hass.states.get(SCREEN).attributes
    assert attributes["supported_features"] == 0
    assert "code_format" not in attributes

    for action, locked, can_unlock in (
        ("lock", True, False),
        ("unlock", False, True),
        ("lock", True, True),
    ):
        await agent.status(locked=not locked, can_unlock=can_unlock)
        call = _act(hass, action)
        command = await agent.command()
        assert command["action"] == action
        await agent.status(locked=locked, can_unlock=can_unlock)
        await agent.answer(command)
        await call
        assert screen() == ("locked" if locked else "unlocked")

    assert _states(hass) == ("on", "locked", "unavailable")
    await agent.status(AT, locked=True)
    assert _states(hass) == COUNTDOWN
    await agent.bye("shutdown")
    assert _states(hass) == OFF
    assert screen() == "unavailable"


@pytest.mark.parametrize("fields", [{}, {"can_unlock": False}])
async def test_unlock_not_allowed(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    fields: dict[str, bool],
) -> None:
    """Unlocking fails without a command, also with an older agent."""
    await agent.connect(locked=True, **fields)
    assert await _fails(_act(hass, "unlock")) == "unlock_not_allowed"
    assert hass.states.get(SCREEN).state == "locked"

    # The next command is the first one that the computer gets.
    call = _act(hass, "lock")
    command = await agent.command()
    assert (command["id"], command["action"]) == (1, "lock")
    await agent.answer(command)
    await call


@pytest.mark.parametrize(
    "error", ["unlock_not_allowed", "unlock_unconfirmed", "no_session"]
)
async def test_refused_unlock(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, error: str
) -> None:
    """The lock keeps the state that the computer reports."""
    await agent.connect(locked=True, can_unlock=True)
    await hass.async_block_till_done()
    call = _act(hass, "unlock")
    await agent.answer(await agent.command(), {"code": error, "message": "reason"})
    assert await _fails(call) == error
    assert hass.states.get(SCREEN).state == "locked"


async def test_operating_system(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Only a computer that sends its system can be restarted."""

    def states() -> list[str]:
        return [hass.states.get(entity).state for entity in (SYSTEM, RESTART)]

    assert states() == ["unknown", "unavailable"]
    await agent.connect()
    assert _states(hass) == ON
    assert states() == ["unknown", "unavailable"]
    await agent.status(os="Debian GNU/Linux")
    assert states() == ["Debian GNU/Linux", "unknown"]
    assert _states(hass) == ON
    await agent.bye("shutdown")
    assert states() == ["unknown", "unavailable"]


@pytest.mark.parametrize(
    ("language", "name"), [("en", "Computer state"), ("pl", "Stan komputera")]
)
async def test_attribute_translations(
    hass: HomeAssistant, language: str, name: str
) -> None:
    """The attributes match the sensors. One name differs from the built-in state."""
    texts = await async_get_translations(hass, language, "entity", [DOMAIN])
    prefix = f"component.{DOMAIN}.entity"
    for sensor, attribute in (
        ("state", "computer_state"),
        ("operating_system", "operating_system"),
    ):
        old = f"{prefix}.sensor.{sensor}."
        new = f"{prefix}.switch.computer.state_attributes.{attribute}."
        expected = {
            key.removeprefix(old): text
            for key, text in texts.items()
            if key.startswith(old)
        }
        assert expected
        if attribute == "computer_state":
            expected["name"] = name
        assert expected == {
            key.removeprefix(new): text
            for key, text in texts.items()
            if key.startswith(new)
        }


async def test_restart(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """The countdown to a restart leaves the switch on and can be cancelled."""
    await agent.connect(os="Debian GNU/Linux")
    call = _act(hass, "restart")
    command = await agent.command()
    assert command == {"type": "command", "id": 1, "action": "restart"}
    await agent.status(**REBOOT)
    await agent.answer(command)
    await call
    assert _states(hass) == RESTART_COUNTDOWN
    await agent.status(**REBOOT, locked=True)
    assert _states(hass) == RESTART_COUNTDOWN

    # Neither turning it on nor the power button does anything.
    await _act(hass, "on")
    await _act(hass, "power")
    magic_packet.assert_not_called()
    for action, sent in (("off", "shutdown"), ("cancel", "cancel_shutdown")):
        call = _act(hass, action)
        command = await agent.command()
        assert command["action"] == sent
        await agent.answer(command)
        await call

    await agent.status(shutdown={"at": AT, "type": "added_later"})
    assert _states(hass)[:2] == COUNTDOWN[:2]


@pytest.mark.parametrize("how", ["bye", "bye_without_countdown", "lost", "no_pong"])
async def test_restarting(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    how: str,
) -> None:
    """The computer has the startup time and 90 seconds to come back."""
    hass.config_entries.async_update_entry(loaded, options={"startup_time": 20})
    await agent.connect(**({} if how == "bye_without_countdown" else REBOOT))
    if how == "lost":
        await agent.websocket.close(code=1001)
        await agent.settle()
        assert _states(hass) == RESTART_COUNTDOWN
        # Another loss doesn't start the time again.
        cancel = loaded.runtime_data._cancel_restart
        await (await agent.open()).close()
        await agent.settle()
        assert loaded.runtime_data._cancel_restart is cancel
        await pass_time(hass, 11)
    elif how == "no_pong":
        coordinator = loaded.runtime_data
        coordinator._async_detach(coordinator._connection, at_once=True)
    else:
        await agent.bye("restart")
    assert _states(hass) == RESTARTING
    assert await _fails(_act(hass, "off")) == "not_connected"

    # A magic packet doesn't end it.
    await _act(hass, "on")
    magic_packet.assert_called_once()
    assert _states(hass) == RESTARTING
    await pass_time(hass, 108)
    assert _states(hass) == RESTARTING
    await pass_time(hass, 111)
    assert _states(hass) == OFF


@pytest.mark.parametrize("then", ["status", "shutdown", "sleep", "unpaired", "reload"])
async def test_restarting_ends(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, then: str
) -> None:
    """A status, a bye with another reason or a reload ends it at once."""
    await agent.connect(**REBOOT)
    await agent.bye("restart")
    assert _states(hass) == RESTARTING
    coordinator = loaded.runtime_data
    if then == "status":
        await agent.connect()
        assert _states(hass) == ON
    elif then == "reload":
        await hass.config_entries.async_reload(loaded.entry_id)
        assert _states(hass) == UNKNOWN
    else:
        await agent.open()
        await agent.bye(then)
        assert _states(hass) == (ASLEEP if then == "sleep" else OFF)
    assert coordinator._cancel_restart is None


@pytest.mark.parametrize("reason", ["shutdown", "sleep", "unpaired", "added_later"])
async def test_bye_during_countdown_to_restart(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, reason: str
) -> None:
    """Another reason than a restart counts more than the countdown."""
    await agent.connect(**REBOOT)
    await agent.bye(reason)
    assert _states(hass) == (ASLEEP if reason == "sleep" else OFF)


@pytest.mark.parametrize("how", ["bye", "lost"])
async def test_restarting_without_startup_time(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, how: str
) -> None:
    """With 0 the computer is only disconnected."""
    hass.config_entries.async_update_entry(loaded, options={"startup_time": 0})
    await agent.connect(**REBOOT)
    if how == "bye":
        await agent.bye("restart")
    else:
        await agent.websocket.close(code=1001)
        await agent.settle()
        await pass_time(hass, 11)
    assert _states(hass) == OFF


async def test_starting_after_restarting(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """A packet sent late in the restart still has its own startup time."""
    await agent.connect()
    hass.config_entries.async_update_entry(loaded, options={"startup_time": 1})
    await agent.bye("restart")
    hass.config_entries.async_update_entry(loaded, options={"startup_time": 200})
    await _act(hass, "on")
    assert _states(hass) == RESTARTING
    await pass_time(hass, 92)
    assert _states(hass) == STARTING


async def test_renamed_button_keeps_its_id(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Automations of an existing installation still find Cancel countdown."""
    old = er.async_get(hass).async_get_or_create(
        "button",
        DOMAIN,
        f"{entry.entry_id}_cancel_shutdown",
        config_entry=entry,
        suggested_object_id="my_pc_cancel_shutdown",
    )
    await setup(hass, entry)
    state = hass.states.get(old.entity_id)
    assert state.entity_id == "button.my_pc_cancel_shutdown"
    assert state.name == "my-pc Cancel countdown"
    assert hass.states.get(CANCEL) is None


@pytest.mark.parametrize("then", ["dead_connection", "wake_failed", "no_startup"])
async def test_asleep(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    then: str,
) -> None:
    """The computer is asleep until it connects."""
    await agent.connect()
    await agent.bye("sleep")
    if then == "dead_connection":
        await agent.open()
        coordinator = loaded.runtime_data
        coordinator._async_detach(coordinator._connection, at_once=True)
    elif then == "wake_failed":
        magic_packet.side_effect = OSError("Network is unreachable")
        assert await _fails(_act(hass, "on")) == "wake_failed"
    else:
        hass.config_entries.async_update_entry(loaded, options={"startup_time": 0})
        await _act(hass, "on")
    assert _states(hass) == ASLEEP
    await agent.connect()
    assert _states(hass) == ON
    await agent.websocket.close(code=1001)
    await agent.settle()
    await pass_time(hass, 11)
    assert _states(hass) == OFF


async def test_removed_entities(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Entities of earlier versions that are gone don't stay in the registry."""
    registry = er.async_get(hass)
    old = [
        registry.async_get_or_create(
            domain, DOMAIN, f"{entry.entry_id}_{key}", config_entry=entry
        ).entity_id
        for domain, key in (
            ("binary_sensor", "online"),
            ("button", "lock"),
            ("sensor", "scheduled_shutdown"),
            ("switch", "computer"),
        )
    ]
    await setup(hass, entry)
    assert [registry.async_get(entity_id) is None for entity_id in old] == [
        True,
        True,
        True,
        False,
    ]


async def test_unknown_until_connected(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """After the setup the computer has 60 seconds to connect."""
    assert _states(hass) == UNKNOWN
    await pass_time(hass, 58)
    assert _states(hass) == UNKNOWN
    await pass_time(hass, 61)
    assert _states(hass) == OFF
    await agent.connect()
    assert _states(hass) == ON


async def test_connected_after_setup(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The first status ends the waiting."""
    coordinator = loaded.runtime_data
    assert coordinator._cancel_timer
    await agent.connect(at=AT)
    assert _states(hass) == COUNTDOWN
    assert coordinator._cancel_timer is None


@pytest.mark.parametrize("close", ["close", "abort"])
async def test_short_interruption(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    close: str,
) -> None:
    """The entities keep the last state for 10 seconds, but nothing can be sent."""
    websocket = await agent.connect(at=AT, locked=True)
    if close == "close":
        await websocket.close(code=1001)
    else:
        websocket._response.connection.transport.abort()
    await agent.settle()
    assert _states(hass) == COUNTDOWN
    assert hass.states.get(SCREEN).state == "locked"
    for action in ("off", "cancel", "lock", "unlock"):
        assert await _fails(_act(hass, action)) == "not_connected"
    magic_packet.assert_not_called()
    await _act(hass, "power")
    magic_packet.assert_called_once()

    await pass_time(hass, 8)
    # The computer was woken. The button shows when it was pressed.
    assert _states(hass)[:2] == ("on", "shutting_down")
    # A connection without a status changes nothing.
    websocket = await agent.open()
    await websocket.close()
    await agent.settle()

    await agent.connect()
    await pass_time(hass, 12)
    assert _states(hass) == ON
    await agent.websocket.close(code=1001)
    await agent.settle()
    await pass_time(hass, 11)
    assert _states(hass) == OFF


@pytest.mark.parametrize("reason", ["shutdown", "sleep", "unpaired", "added_later"])
async def test_bye(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    reason: str,
) -> None:
    """The computer is off or asleep at once and can be woken."""
    await agent.connect(at=AT)
    # What comes after it doesn't count.
    await agent.websocket.send_json({"type": "bye", "reason": reason})
    await agent.status()
    await agent.websocket.close()
    assert _states(hass) == (ASLEEP if reason == "sleep" else OFF)
    assert ("key_hash" in loaded.data) == (reason != "unpaired")
    await _act(hass, "on")
    magic_packet.assert_called_once_with(MAC, ip_address="255.255.255.255")
    assert _states(hass) == STARTING
    await pass_time(hass, 61)
    assert _states(hass) == OFF
    if reason == "unpaired":
        assert await agent.refused() == (401, "invalid_key")


async def test_missing_pong(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """A dead connection means that the computer is off."""
    with patch("custom_components.ha_computer_link.views.HEARTBEAT", 0.1):
        await agent.open(autoping=False)
    await agent.status()
    assert _states(hass) == ON
    assert (await agent.websocket.receive(timeout=1)).type is WSMsgType.PING
    assert _states(hass) == ON
    await asyncio.sleep(0.1)
    assert _states(hass) == OFF


async def test_second_connection(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The new connection wins and the state stays."""
    old = await agent.connect(at=AT)
    call = _act(hass, "off")
    await agent.command()

    new = await agent.open()
    assert await _fails(call) == "no_response"
    message = await old.receive(timeout=1)
    assert message.type is WSMsgType.CLOSE
    assert (message.data, message.extra) == (4000, "replaced")
    assert _states(hass) == COUNTDOWN
    # No command before the first status.
    assert await _fails(_act(hass, "off")) == "not_connected"

    await agent.status()
    assert _states(hass) == ON
    await pass_time(hass, 11)
    assert _states(hass) == ON
    assert not new.closed


async def test_second_connection_without_status(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """A new connection that says nothing doesn't keep the computer on."""
    await agent.connect()
    websocket = await agent.open()
    await pass_time(hass, 11)
    assert _states(hass) == OFF
    message = await websocket.receive(timeout=1)
    assert (message.data, message.extra) == (4001, "protocol_error")


@pytest.mark.parametrize(
    "message",
    [
        "{",
        "[]",
        "{}",
        '{"type": 1}',
        '{"type": "bye"}',
        '{"type": "bye", "reason": null}',
        '{"type": "result", "id": 1}',
        '{"type": "result", "id": 0, "ok": true}',
        '{"type": "result", "id": "1", "ok": true}',
        '{"type": "result", "id": true, "ok": true}',
        '{"type": "result", "id": 1, "ok": 1}',
        '{"type": "result", "id": 1, "ok": false}',
        '{"type": "result", "id": 1, "ok": false, "error": {"code": "x"}}',
        b"{}",
        {"time": None},
        {"time": "yesterday"},
        {"time": "2026-12-22T20:15:30"},
        {"time": "2026-12-22T20:15:30+01:00"},
        {"version": 1},
        {"hostname": None},
        {"shutdown": {}},
        {"shutdown": {"at": None}},
        {"shutdown": AT},
        {"shutdown": {"at": AT, "type": None}},
        {"os": None},
        {"os": ""},
        {"os": "x" * 101},
        {"os": "\x00\x9f"},
        '{"type": "notification_action", "id": "x"}',
        '{"type": "notification_action", "id": 1, "action": "x"}',
        {"locked": 1},
        {"locked": "no"},
        {"can_unlock": None},
        {"can_unlock": 1},
        {"mac": ""},
        {"mac": "AA:BB:CC:DD:EE:FF"},
        {"mac": f"{MAC}\n"},
        {"boot_entry": ""},
        {"boot_entry": "A" * 64},
        {"restart_targets": None},
        {"restart_targets": [1]},
        {"restart_targets": ["x"]},
        {"restart_targets": [WINDOWS_ID, f"{WINDOWS_ID}\n"]},
        {"restart_targets": [WINDOWS_ID] * 65},
        {"restart_into_error": {}},
        {"restart_into_error": {"agent_id": AGENT_ID, "code": "internal"}},
    ],
)
async def test_protocol_error(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, message: Any
) -> None:
    """An invalid message ends the connection."""
    websocket = await agent.connect()
    if isinstance(message, dict):
        await agent.status(**message)
    elif isinstance(message, bytes):
        await websocket.send_bytes(message)
    else:
        await websocket.send_str(message)
    assert (await websocket.receive(timeout=1)).data == 4001
    assert _states(hass) == ON
    assert await _fails(_act(hass, "off")) == "not_connected"


@pytest.mark.parametrize("trigger", [SWITCH, STATE])
@pytest.mark.parametrize(
    ("action", "command"),
    [("turn_off", "shutdown"), ("turn_on", "cancel_shutdown")],
)
async def test_automation_on_connecting(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    trigger: str,
    action: str,
    command: str,
) -> None:
    """An automation started by the new state can already control the computer."""
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "triggers": {"trigger": "state", "entity_id": trigger, "to": "on"},
                "actions": {
                    "action": f"switch.{action}",
                    "target": {"entity_id": SWITCH},
                },
            }
        },
    )
    await agent.open()
    await agent.status()
    received = await agent.command()
    assert received["action"] == command
    await agent.answer(received)
    magic_packet.assert_not_called()


async def test_too_large_message(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The limit is 32 KiB."""
    websocket = await agent.connect()
    message = '{"type": "added_later"}'.ljust(32 * 1024)
    await websocket.send_str(message)
    await agent.settle()
    assert not websocket.closed
    await websocket.send_str(message + " ")
    assert (await websocket.receive(timeout=1)).data == 1009


async def test_ignored_messages(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Unknown types and late results change nothing."""
    await agent.connect()
    await agent.send(type="added_later", reason=1)
    await agent.send(type="result", id=99, ok=True)
    call = _act(hass, "off")
    await agent.answer(await agent.command())
    await call
    assert _states(hass) == ON


@pytest.mark.parametrize("action", ["off", "power", "on"])
async def test_no_connection(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    action: str,
) -> None:
    """Turning off fails at once, the others wake the computer."""
    if action == "off":
        assert await _fails(_act(hass, action)) == "not_connected"
        magic_packet.assert_not_called()
    else:
        await _act(hass, action)
        magic_packet.assert_called_once()
    # Nothing was kept for later.
    await agent.connect()
    with pytest.raises(TimeoutError):
        await agent.websocket.receive(timeout=0.1)


@pytest.mark.parametrize("how", ["silence", "broken", "bye", "reload"])
@pytest.mark.parametrize("action", ["off", "power", "on"])
async def test_no_result(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    action: str,
    how: str,
) -> None:
    """A command without a result fails after 10 seconds or with the connection."""
    websocket = await agent.connect()
    call = _act(hass, action)
    command = await agent.command()
    if how == "silence":
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=9))
        await asyncio.sleep(0.01)
        assert not call.done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    elif how == "broken":
        websocket._response.connection.transport.abort()
    elif how == "bye":
        await agent.bye("sleep")
    else:
        await hass.config_entries.async_reload(loaded.entry_id)

    async with asyncio.timeout(1):
        if action == "on":
            await call
            magic_packet.assert_called_once()
        else:
            assert await _fails(call) == "no_response"
            magic_packet.assert_not_called()

    if how == "silence":
        # The late result belongs to no command.
        await agent.answer(command)
        call = _act(hass, "off")
        await agent.answer(await agent.command())
        await call


@pytest.mark.parametrize(
    ("code", "key", "text"),
    [
        ("blocked", "blocked", "blocking shutdown"),
        ("unknown_action", "unknown_action", "Update HA Computer Link"),
        ("internal", "internal", "the reason"),
        ("no_session", "no_session", "nobody is logged in"),
        ("lock_unconfirmed", "lock_unconfirmed", "may be locked or not"),
        ("unlock_not_allowed", "unlock_not_allowed", "Make sure that the option"),
        ("unlock_unconfirmed", "unlock_unconfirmed", "may be locked or not"),
        ("not_shown", "not_shown", "the reason"),
        ("no_boot_entry", "no_boot_entry", "tab Other systems"),
        ("added_later", "command_failed", "the reason"),
    ],
)
async def test_refused_command(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    code: str,
    key: str,
    text: str,
) -> None:
    """An error of the computer is shown and doesn't wake it."""
    await agent.connect()
    for action in ("off", "on"):
        call = _act(hass, action)
        await agent.answer(
            await agent.command(),
            {"code": code, "message": "the\r\nreason " + "x" * 500},
        )
        with pytest.raises(HomeAssistantError, match=text) as error:
            await call
        assert error.value.translation_key == key
        assert len(error.value.translation_placeholders["message"]) == 200
    magic_packet.assert_not_called()


async def test_power_button_during_countdown(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """The power button neither cancels nor extends a countdown."""
    await agent.connect(at=AT)
    await _act(hass, "power")
    magic_packet.assert_not_called()
    with pytest.raises(TimeoutError):
        await agent.websocket.receive(timeout=0.1)


async def test_simultaneous_presses(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Presses during an unfinished one are ignored, other entities don't wait."""
    await agent.connect()
    presses = [_act(hass, "power") for _ in range(10)]
    command = await agent.command()
    switch = _act(hass, "off")
    second = await agent.command()
    await agent.answer(command)
    await agent.answer(second)
    await asyncio.gather(switch, *presses)
    with pytest.raises(TimeoutError):
        await agent.websocket.receive(timeout=0.1)


async def test_mac(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """The last known address is stored without a reload."""
    hass.config_entries.async_update_entry(
        entry, data={"key_hash": entry.data["key_hash"]}
    )
    await setup(hass, entry)
    assert await _fails(_act(hass, "on")) == "no_mac"

    await agent.connect(mac=None)
    assert "mac" not in entry.data
    await agent.status(mac="aa:bb:cc:dd:ee:00")
    await agent.status(mac=None)
    await agent.bye("shutdown")
    await _act(hass, "power")
    magic_packet.assert_called_once_with(
        "aa:bb:cc:dd:ee:00", ip_address="255.255.255.255"
    )


async def test_wake_in_another_subnet(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """The packet goes to the address from the options."""
    hass.config_entries.async_update_entry(
        loaded, options={"broadcast_address": "198.51.100.255"}
    )
    await _act(hass, "on")
    magic_packet.assert_called_once_with(MAC, ip_address="198.51.100.255")


async def test_wake_failed(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """A packet that can't be sent is reported."""
    magic_packet.side_effect = OSError("Network is unreachable")
    with pytest.raises(HomeAssistantError, match="Network is unreachable"):
        await _act(hass, "on")
    assert _states(hass) == UNKNOWN


@pytest.mark.parametrize("error", ["no_mac", "wake_failed"])
async def test_wake_failed_during_startup(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
    error: str,
) -> None:
    """A packet that wasn't sent neither ends nor extends the startup time."""
    await agent.connect()
    await agent.bye("shutdown")
    hass.config_entries.async_update_entry(loaded, options={"startup_time": 20})
    await _act(hass, "on")
    data = {"key_hash": loaded.data["key_hash"]} if error == "no_mac" else loaded.data
    hass.config_entries.async_update_entry(loaded, data=data, options={})
    magic_packet.side_effect = OSError("Network is unreachable")
    assert await _fails(_act(hass, "on")) == error
    assert _states(hass) == STARTING
    await pass_time(hass, 21)
    assert _states(hass) == OFF


@pytest.mark.parametrize("action", ["on", "power"])
async def test_startup(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, action: str
) -> None:
    """The computer is starting until the startup time is over."""
    await agent.connect()
    await agent.bye("shutdown")
    await _act(hass, action)
    assert _states(hass) == STARTING
    assert await _fails(_act(hass, "off")) == "not_connected"
    await pass_time(hass, 58)
    assert _states(hass) == STARTING
    await pass_time(hass, 61)
    assert _states(hass) == OFF


@pytest.mark.parametrize(("at", "states"), [(None, ON), (AT, COUNTDOWN)])
async def test_connected_during_startup(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    at: str | None,
    states: tuple[str, ...],
) -> None:
    """The first status ends the startup time."""
    await _act(hass, "on")
    await agent.open()
    assert hass.states.get(SWITCH).state == "on"
    await agent.status(at=at)
    assert _states(hass) == states
    await agent.websocket.close(code=1001)
    await agent.settle()
    await pass_time(hass, 11)
    assert _states(hass) == OFF


async def test_woken_again_during_startup(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    magic_packet: MagicMock,
) -> None:
    """Another packet starts the time again."""
    await agent.connect()
    await agent.bye("shutdown")
    # A shorter first time tells the two timers apart.
    hass.config_entries.async_update_entry(loaded, options={"startup_time": 20})
    await _act(hass, "on")
    hass.config_entries.async_update_entry(loaded, options={})
    await _act(hass, "on")
    assert magic_packet.call_count == 2
    await pass_time(hass, 58)
    assert _states(hass) == STARTING
    await pass_time(hass, 61)
    assert _states(hass) == OFF


async def test_startup_time_from_options(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The next packet uses the new time, 0 turns it off."""
    await agent.connect()
    await agent.bye("shutdown")
    hass.config_entries.async_update_entry(loaded, options={"startup_time": 300})
    await _act(hass, "on")
    await pass_time(hass, 298)
    assert _states(hass) == STARTING
    hass.config_entries.async_update_entry(loaded, options={"startup_time": 0})
    await _act(hass, "on")
    assert _states(hass) == OFF


@pytest.mark.parametrize("then", ["bye", "missing_pong"])
async def test_woken_without_a_result(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, then: str
) -> None:
    """An open connection shows the actual state, a dead one a computer starting."""
    await agent.connect(at=AT)
    with patch("custom_components.ha_computer_link.coordinator.RESULT_TIMEOUT", 0):
        await _act(hass, "on")
    assert _states(hass) == COUNTDOWN
    if then == "bye":
        await agent.bye("shutdown")
        assert _states(hass) == OFF
    else:
        coordinator = loaded.runtime_data
        coordinator._async_detach(coordinator._connection, at_once=True)
        assert _states(hass) == STARTING


@pytest.mark.parametrize("how", ["unload", "remove", "stop"])
async def test_startup_timer_is_cancelled(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, how: str
) -> None:
    """Nothing is left of the startup time, also when the packet is sent later."""
    coordinator = loaded.runtime_data
    await _act(hass, "on")
    assert coordinator._cancel_startup
    if how == "unload":
        await hass.config_entries.async_unload(loaded.entry_id)
    elif how == "remove":
        await hass.config_entries.async_remove(loaded.entry_id)
    else:
        hass.bus.async_fire("homeassistant_stop")
        await hass.async_block_till_done()
    assert coordinator._cancel_startup is None
    await coordinator.async_wake()
    assert coordinator._cancel_startup is None


@pytest.mark.parametrize("how", ["reload", "disable", "remove", "stop"])
async def test_closed_by_home_assistant(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, how: str
) -> None:
    """The agent learns that it should connect again."""
    websocket = await agent.connect()
    entries = hass.config_entries
    if how == "reload":
        await entries.async_reload(loaded.entry_id)
    elif how == "disable":
        await entries.async_set_disabled_by(loaded.entry_id, ConfigEntryDisabler.USER)
    elif how == "remove":
        await entries.async_remove(loaded.entry_id)
    else:
        hass.bus.async_fire("homeassistant_stop")
        await hass.async_block_till_done()
    assert (await websocket.receive(timeout=1)).data == 1001

    if how == "reload":
        assert loaded.state is ConfigEntryState.LOADED
        await agent.connect()
        assert _states(hass) == ON
    elif how == "disable":
        assert await agent.refused() == (503, "not_ready")
    elif how == "remove":
        assert await agent.refused() == (401, "invalid_key")


async def test_unloaded_during_handshake(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """A connection opened at the moment of unloading isn't used."""
    loaded.runtime_data.async_stop()
    with pytest.raises(TypeError):
        await agent.open()
    assert agent.websocket.close_code == 1001


async def test_paired_again_during_handshake(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """A connection opened with a key that was just replaced isn't used."""
    prepare = web.WebSocketResponse.prepare

    async def slow_prepare(*args: Any) -> Any:
        result = await prepare(*args)
        hass.config_entries.async_update_entry(loaded, data={"key_hash": "new"})
        return result

    with (
        patch.object(web.WebSocketResponse, "prepare", slow_prepare),
        pytest.raises(TypeError),
    ):
        await agent.open()
    assert agent.websocket.close_code == 1001


@pytest.fixture
async def dual_loaded(
    hass: HomeAssistant, agent: FakeAgent, dual_boot: MockConfigEntry
) -> MockConfigEntry:
    """Return a computer with two systems after its setup."""
    await setup(hass, dual_boot)
    return dual_boot


async def test_other_system_connects(
    hass: HomeAssistant, agent: FakeAgent, dual_loaded: MockConfigEntry
) -> None:
    """The newest connection wins, as after a power cut."""
    old = await agent.connect(at=AT, os="Debian GNU/Linux")
    await agent.connect(WINDOWS_KEY, os="Windows")
    message = await old.receive(timeout=1)
    assert (message.data, message.extra) == (4000, f"replaced {WINDOWS_ID}")
    assert _states(hass) == ON
    assert hass.states.get(SYSTEM).state == "Windows"
    call = _act(hass, "off")
    command = await agent.command()
    assert command["action"] == "shutdown"
    await agent.answer(command)
    await call


@pytest.mark.parametrize("before", ["restart", "wake", "lost", "setup"])
async def test_other_system_ends_waiting(
    hass: HomeAssistant, agent: FakeAgent, dual_loaded: MockConfigEntry, before: str
) -> None:
    """It doesn't matter which system comes back."""
    if before != "setup":
        await agent.connect(os="Debian GNU/Linux")
    if before == "lost":
        await agent.websocket.close(code=1001)
        await agent.settle()
    elif before != "setup":
        await agent.bye("restart" if before == "restart" else "sleep")
    if before == "wake":
        await _act(hass, "on")
    expected = {
        "restart": RESTARTING,
        "wake": STARTING,
        "lost": ON,
        "setup": UNKNOWN,
    }
    assert _states(hass) == expected[before]

    await agent.connect(WINDOWS_KEY, os="Windows")
    assert _states(hass) == ON
    await pass_time(hass, 200)
    assert _states(hass) == ON


async def test_names_from_status(
    hass: HomeAssistant, agent: FakeAgent, dual_loaded: MockConfigEntry
) -> None:
    """Each system updates its own names, the MAC address is of the entry."""
    mac = "aa:bb:cc:dd:ee:00"
    await agent.connect(WINDOWS_KEY, hostname="x" * 100, os="Windows", mac=mac)
    linux = {
        "key_hash": hash_key(KEY),
        "hostname": "my-pc",
        "os": "Debian GNU/Linux",
        "mac": mac,
    }
    windows = {
        "agent_id": WINDOWS_ID,
        "key_hash": hash_key(WINDOWS_KEY),
        "hostname": "x" * 64,
        "os": "Windows",
    }
    assert stored(dual_loaded) == {**linux, "more_systems": [windows]}

    # An agent that doesn't send its system.
    await agent.connect(hostname="renamed", mac=None)
    del linux["os"]
    linux["hostname"] = "renamed"
    assert stored(dual_loaded) == {**linux, "more_systems": [windows]}
    assert dual_loaded.unique_id == AGENT_ID


async def test_control_characters_in_status(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """They are removed from the names before the length counts."""
    await agent.connect(hostname="\x00my\n-\x7f\x9f" + "ą" * 100, os="\x1b" + "x" * 100)
    assert loaded.data["hostname"] == "my-" + "ą" * 61
    assert loaded.data["os"] == "x" * 100

    await agent.status(hostname="\n", restart_targets=[WINDOWS_ID] * 64)
    assert loaded.data["hostname"] == ""
    assert loaded.runtime_data.is_ready


async def test_entry_from_before_systems(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """There is no migration, the names come with the first status."""
    assert stored(loaded) == {"key_hash": hash_key(KEY), "mac": MAC}
    await agent.connect(os="Debian GNU/Linux")
    assert stored(loaded) == {
        "key_hash": hash_key(KEY),
        "mac": MAC,
        "hostname": "my-pc",
        "os": "Debian GNU/Linux",
    }


@pytest.mark.parametrize("first", [True, False])
async def test_unpaired_system(
    hass: HomeAssistant, agent: FakeAgent, dual_loaded: MockConfigEntry, first: bool
) -> None:
    """Only the last system leads to reauthentication."""
    keys = [(AGENT_ID, KEY), (WINDOWS_ID, WINDOWS_KEY)]
    (_, key), (left, left_key) = keys if first else keys[::-1]
    coordinator = dual_loaded.runtime_data
    await agent.connect(key)
    await agent.bye("unpaired")
    await hass.async_block_till_done()
    assert _states(hass) == OFF
    assert await agent.refused(key) == (401, "invalid_key")
    assert dual_loaded.unique_id == left
    assert dual_loaded.data["key_hash"] == hash_key(left_key)
    assert "more_systems" not in dual_loaded.data
    assert not hass.config_entries.flow.async_progress()

    await agent.connect(left_key)
    assert _states(hass) == ON
    assert dual_loaded.runtime_data is coordinator
    await agent.bye("unpaired")
    await hass.async_block_till_done()
    assert dual_loaded.unique_id == left
    assert stored(dual_loaded) == {"hostname": "my-pc", "mac": MAC}
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"


async def test_bye_of_a_replaced_system(
    hass: HomeAssistant, agent: FakeAgent, dual_loaded: MockConfigEntry
) -> None:
    """What comes on the old connection doesn't count."""
    old = await agent.connect()
    with patch.object(web.WebSocketResponse, "close"):  # It takes a while.
        await agent.connect(WINDOWS_KEY)
        await old.send_json({"type": "bye", "reason": "unpaired"})
    await agent.settle()
    assert dual_loaded.unique_id == AGENT_ID
    assert len(dual_loaded.data["more_systems"]) == 1
    assert _states(hass) == ON


@pytest.mark.parametrize("removed", [AGENT_ID, WINDOWS_ID])
async def test_system_removed_during_handshake(
    hass: HomeAssistant, agent: FakeAgent, dual_loaded: MockConfigEntry, removed: str
) -> None:
    """Only a connection with the key of the removed system isn't used."""
    prepare = web.WebSocketResponse.prepare

    async def slow_prepare(*args: Any) -> Any:
        result = await prepare(*args)
        async_remove_system(hass, dual_loaded, removed)
        return result

    with patch.object(web.WebSocketResponse, "prepare", slow_prepare):
        if removed == AGENT_ID:
            with pytest.raises(TypeError):
                await agent.open()
            assert agent.websocket.close_code == 1001
        else:
            await agent.connect()
            assert _states(hass) == ON


@pytest.mark.parametrize(
    ("changes", "unique_id", "more", "expected"),
    [
        # The first system was unpaired.
        ({"key_hash": None}, AGENT_ID, ["1", "2"], ["1", "2"]),
        # A further one was paired instead of the first, or has an entry of its own.
        ({}, "1", ["1", "2"], ["1", "2"]),
        ({}, AGENT_ID, ["other", "2"], [AGENT_ID, "2"]),
        # Both.
        ({"key_hash": None}, "1", ["1", "2"], ["2"]),
        ({"key_hash": None}, AGENT_ID, ["other", "2"], ["2"]),
        ({"key_hash": None}, AGENT_ID, ["other"], [AGENT_ID]),
        # Nothing to do.
        ({}, AGENT_ID, ["1", "2"], [AGENT_ID, "1", "2"]),
    ],
)
async def test_after_a_downgrade(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    changes: dict[str, None],
    unique_id: str,
    more: list[str],
    expected: list[str],
) -> None:
    """What 0.5.0 did to an entry with several systems is put in order."""
    MockConfigEntry(domain=DOMAIN, unique_id="other").add_to_hass(hass)
    data = {
        "key_hash": "first",
        "mac": MAC,
        "more_systems": [
            {"agent_id": agent_id, "key_hash": f"key {agent_id}", "hostname": agent_id}
            for agent_id in more
        ],
        **changes,
    }
    hass.config_entries.async_update_entry(
        entry,
        unique_id=unique_id,
        data={key: value for key, value in data.items() if value is not None},
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    systems = entry.data.get("more_systems", [])
    assert [entry.unique_id, *(system["agent_id"] for system in systems)] == expected
    assert entry.data["mac"] == MAC
    if expected[0] == unique_id:
        assert entry.data.get("key_hash") == data["key_hash"]
    else:
        assert entry.data["key_hash"] == f"key {expected[0]}"
        assert entry.data["hostname"] == expected[0]
    flows = [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["entry_id"] == entry.entry_id
    ]
    assert len(flows) == ("key_hash" not in entry.data)


async def test_diagnostics_of_several_systems(
    hass: HomeAssistant, agent: FakeAgent, dual_loaded: MockConfigEntry
) -> None:
    """The further systems are as private as the first one."""
    diagnostics = await async_get_config_entry_diagnostics(hass, dual_loaded)
    text = str(diagnostics)
    assert diagnostics["config"]["more_systems"][0]["os"] == "Windows"
    for private in (AGENT_ID, WINDOWS_ID, hash_key(KEY), hash_key(WINDOWS_KEY)):
        assert private not in text
    assert "my-pc" not in text


async def test_removed_after_a_failed_unload(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The computer of a removed entry doesn't stay connected."""
    websocket = await agent.connect()
    with patch(
        "custom_components.ha_computer_link.async_unload_entry", return_value=False
    ):
        await hass.config_entries.async_remove(loaded.entry_id)
    assert (await websocket.receive(timeout=1)).data == 1001


async def test_nothing_is_logged(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A computer that comes and goes is normal, and the key is never logged."""
    caplog.set_level(logging.DEBUG)
    await agent.connect()
    await agent.bye("shutdown")
    await agent.connect()
    await agent.send(type=None)
    await agent.websocket.receive(timeout=1)
    records = [record for record in caplog.records if DOMAIN in record.name]
    assert records
    assert all(record.levelno == logging.DEBUG for record in records)
    server = [record for record in caplog.records if "asyncio" not in record.name]
    assert not any(KEY in record.getMessage() for record in server)


async def test_forced_update(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """An update forced by the user changes nothing."""
    await agent.connect()
    await loaded.runtime_data.async_refresh()
    assert _states(hass) == ON


async def test_diagnostics(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Diagnostics don't reveal the key, addresses or identity."""
    hass.config_entries.async_update_entry(
        loaded, options={"broadcast_address": "198.51.100.255"}
    )
    await agent.connect(at=AT)
    text = str(await async_get_config_entry_diagnostics(hass, loaded))
    assert "0.2.0" in text
    for private in (
        KEY,
        loaded.data["key_hash"],
        loaded.unique_id,
        "198.51.100.255",
        MAC,
        "my-pc",
    ):
        assert private not in text
