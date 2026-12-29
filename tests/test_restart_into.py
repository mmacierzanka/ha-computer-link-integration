"""Tests for restarting from one system of a computer into another."""

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_computer_link.const import DOMAIN
from custom_components.ha_computer_link.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.ha_computer_link.pairing import hash_key
from custom_components.ha_computer_link.systems import async_remove_system
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.translation import async_get_translations

from .conftest import (
    AGENT_ID,
    KEY,
    MAC,
    WINDOWS_ID,
    WINDOWS_KEY,
    FakeAgent,
    pass_time,
    setup,
    stored,
)

LINUX = "Debian GNU/Linux"
INTO_LINUX = "button.my_pc_restart_into_debian_gnu_linux"
INTO_WINDOWS = "button.my_pc_restart_into_windows"
STATE = "sensor.my_pc_state"
NEW_ID = "2" * 64
BOOT_ENTRY = "b" * 64
REBOOT = {"at": "2026-12-22T20:15:30Z", "type": "reboot"}


@pytest.fixture
async def loaded(
    hass: HomeAssistant, agent: FakeAgent, dual_boot: MockConfigEntry
) -> MockConfigEntry:
    """Return a computer with Linux and Windows after its setup."""
    await setup(hass, dual_boot)
    return dual_boot


def _buttons(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    """Return the names of the buttons, which are the same in the registry."""
    names = {}
    for button in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if "_restart_into_" in button.unique_id:
            name = hass.states.get(button.entity_id).name.removeprefix("my-pc ")
            assert button.original_name == name
            names[button.entity_id] = name
    states = [state for state in hass.states.async_entity_ids() if "into" in state]
    assert sorted(names) == sorted(states)
    return names


def _press(hass: HomeAssistant, button: str) -> asyncio.Task[None]:
    """Press a button, so that the test can answer the command."""
    return hass.async_create_task(
        hass.services.async_call(
            "button", "press", {"entity_id": button}, blocking=True
        )
    )


def _system(agent_id: str, **fields: str) -> dict[str, str]:
    """Return a further system."""
    return {
        "agent_id": agent_id,
        "key_hash": hash_key(agent_id),
        "hostname": "my-pc",
        **fields,
    }


async def _new_code(
    hass: HomeAssistant, entry: MockConfigEntry, step: str, **answer: str
) -> str:
    """Return a code from the menu of Reconfigure."""
    configure = hass.config_entries.flow.async_configure
    result = await entry.start_reconfigure_flow(hass)
    result = await configure(result["flow_id"], {"next_step_id": step})
    if answer:
        result = await configure(result["flow_id"], answer)
    return result["description_placeholders"]["code"]


async def test_hello(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Each system learns of the others, again whenever something changes."""
    windows = {"agent_id": WINDOWS_ID, "name": "Windows", "boot_entry": None}
    linux = {"agent_id": AGENT_ID, "name": LINUX, "boot_entry": BOOT_ENTRY}
    await agent.connect(os=LINUX, boot_entry=BOOT_ENTRY)
    assert agent.hello["systems"] == [windows]
    websocket = await agent.connect(WINDOWS_KEY, os="Windows")
    assert agent.hello["systems"] == [linux]

    # Its own changes are nothing new for it.
    await agent.status(os="Windows", boot_entry="c" * 64, mac="aa:bb:cc:dd:ee:00")
    with pytest.raises(TimeoutError):
        await websocket.receive(timeout=0.1)

    # The same name as that of the other system. The connection stays.
    await agent.status(os=LINUX, hostname="other")
    linux["name"] = f"my-pc ({LINUX})"
    assert await agent.command() == {**agent.hello, "systems": [linux]}
    async_remove_system(hass, loaded, AGENT_ID)
    assert await agent.command() == {**agent.hello, "systems": []}
    assert loaded.runtime_data.is_ready


async def test_boot_entry(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The last one of each system is stored, and forgotten when it isn't known."""
    await agent.connect(os=LINUX, boot_entry=BOOT_ENTRY)
    await agent.connect(WINDOWS_KEY, os="Windows", boot_entry="c" * 64)
    assert loaded.data["boot_entry"] == BOOT_ENTRY
    assert loaded.data["more_systems"][0]["boot_entry"] == "c" * 64
    await agent.status(os="Windows", boot_entry=None)
    assert "boot_entry" not in loaded.data["more_systems"][0]
    await agent.connect(os=LINUX)  # An older agent.
    assert "boot_entry" not in loaded.data


async def test_available(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Only a system that the running one can start has a working button."""

    def states() -> list[str]:
        return [hass.states.get(button).state for button in (INTO_LINUX, INTO_WINDOWS)]

    assert _buttons(hass, loaded) == {
        INTO_LINUX: f"Restart into {LINUX}",
        INTO_WINDOWS: "Restart into Windows",
    }
    assert states() == ["unavailable", "unavailable"]
    await agent.connect(os=LINUX)  # An older agent.
    assert states() == ["unavailable", "unavailable"]
    await agent.status(os=LINUX, restart_targets=[NEW_ID, WINDOWS_ID])
    assert states() == ["unavailable", "unknown"]
    # The running system itself, since 0.6.4.
    await agent.status(os=LINUX, restart_targets=[AGENT_ID, WINDOWS_ID])
    assert states() == ["unknown", "unknown"]
    await agent.status(os=LINUX, restart_targets=[WINDOWS_ID])

    # Nothing can be sent during a short interruption.
    await agent.websocket.close(code=1001)
    await agent.settle()
    assert states() == ["unavailable", "unknown"]
    with pytest.raises(HomeAssistantError) as error:
        await _press(hass, INTO_WINDOWS)
    assert error.value.translation_key == "not_connected"
    await pass_time(hass, 11)
    assert states() == ["unavailable", "unavailable"]

    await agent.connect(WINDOWS_KEY, os="Windows", restart_targets=[AGENT_ID])
    assert states() == ["unknown", "unavailable"]
    await agent.bye("shutdown")
    assert states() == ["unavailable", "unavailable"]


async def test_restart_into(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The computer is restarting until any of its systems connects."""
    await agent.connect(os=LINUX, restart_targets=[WINDOWS_ID])
    call = _press(hass, INTO_WINDOWS)
    command = await agent.command()
    assert command == {
        "type": "command",
        "id": 1,
        "action": "restart_into",
        "agent_id": WINDOWS_ID,
    }
    await agent.status(os=LINUX, restart_targets=[WINDOWS_ID], shutdown=REBOOT)
    await agent.answer(command)
    await call
    assert hass.states.get(STATE).state == "restarting"
    await agent.bye("restart")
    assert hass.states.get(STATE).state == "restarting"
    await agent.connect(WINDOWS_KEY, os="Windows")
    assert hass.states.get(STATE).state == "on"


@pytest.mark.parametrize(
    "code", ["no_boot_entry", "blocked", "internal", "unknown_action"]
)
async def test_refused(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, code: str
) -> None:
    """The reason is shown at once, without a repair issue."""
    await agent.connect(os=LINUX, restart_targets=[WINDOWS_ID])
    call = _press(hass, INTO_WINDOWS)
    await agent.answer(await agent.command(), {"code": code, "message": "reason"})
    with pytest.raises(HomeAssistantError) as error:
        await call
    assert error.value.translation_key == code
    assert not ir.async_get(hass).issues


async def test_equal_names(
    hass: HomeAssistant, agent: FakeAgent, dual_boot: MockConfigEntry
) -> None:
    """Two systems with the same name are told apart as in the menu."""
    hass.config_entries.async_update_entry(
        dual_boot,
        data={
            "key_hash": hash_key(KEY),
            "hostname": "my-pc",
            "os": LINUX,
            "more_systems": [
                _system(WINDOWS_ID, os="Windows"),
                _system(NEW_ID, os=LINUX),
                _system("3" * 64),
            ],
        },
    )
    await setup(hass, dual_boot)
    names = [f"my-pc ({LINUX})", "Windows", f"my-pc ({LINUX}) 2", "my-pc"]
    buttons = _buttons(hass, dual_boot)
    # The last one has no button, because its operating system isn't known.
    assert sorted(buttons.values()) == sorted(
        f"Restart into {name}" for name in names[:3]
    )
    await agent.open()
    assert [system["name"] for system in agent.hello["systems"]] == names[1:]

    # Each button starts its own system.
    await agent.status(os=LINUX, restart_targets=[NEW_ID])
    [button] = [key for key, name in buttons.items() if name.endswith(" 2")]
    call = _press(hass, button)
    command = await agent.command()
    assert command["agent_id"] == NEW_ID
    await agent.answer(command)
    await call


async def test_add_and_remove(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The buttons come and go with the systems, without a reload."""
    await setup(hass, entry)
    coordinator = entry.runtime_data
    websocket = await agent.connect(os=LINUX)
    assert not _buttons(hass, entry)

    code = await _new_code(hass, entry, "add_system")
    key = await agent.pair(code, agent_id=NEW_ID, hostname="laptop")
    await hass.async_block_till_done()
    system = {"agent_id": NEW_ID, "name": "laptop", "boot_entry": None}
    assert (await websocket.receive_json(timeout=1))["systems"] == [system]
    # The entity ID stays for good, so its button waits for the operating system.
    linux = {INTO_LINUX: f"Restart into {LINUX}"}
    assert _buttons(hass, entry) == linux
    await agent.connect(key)  # An agent that doesn't send it.
    assert _buttons(hass, entry) == linux
    await agent.status(os="Windows", restart_targets=[AGENT_ID])
    await hass.async_block_till_done()
    assert _buttons(hass, entry) == {**linux, INTO_WINDOWS: "Restart into Windows"}
    assert hass.states.get(INTO_LINUX).state == "unknown"

    await agent.bye("unpaired")
    await hass.async_block_till_done()
    assert not _buttons(hass, entry)

    # The button of the system that stayed comes back as it was.
    code = await _new_code(hass, entry, "add_system")
    await agent.pair(code, agent_id=WINDOWS_ID)
    await hass.async_block_till_done()
    assert INTO_LINUX in _buttons(hass, entry)
    assert entry.runtime_data is coordinator


@pytest.mark.parametrize("removed", [AGENT_ID, WINDOWS_ID])
async def test_remove_one_of_three(
    hass: HomeAssistant, agent: FakeAgent, dual_boot: MockConfigEntry, removed: str
) -> None:
    """The others keep their buttons, also when the first system goes."""
    data = dict(dual_boot.data)
    data["more_systems"] = [*data["more_systems"], _system(NEW_ID, os="Fedora Linux")]
    hass.config_entries.async_update_entry(dual_boot, data=data)
    await setup(hass, dual_boot)
    before = _buttons(hass, dual_boot)
    assert len(before) == 3

    async_remove_system(hass, dual_boot, removed)
    await hass.async_block_till_done()
    gone = INTO_LINUX if removed == AGENT_ID else INTO_WINDOWS
    del before[gone]
    assert _buttons(hass, dual_boot) == before

    # A button still belongs to the same system.
    key = WINDOWS_KEY if removed == AGENT_ID else KEY
    await agent.connect(key, os="Any", restart_targets=[NEW_ID])
    call = _press(hass, "button.my_pc_restart_into_fedora_linux")
    command = await agent.command()
    assert command["agent_id"] == NEW_ID
    await agent.answer(command)
    await call


@pytest.mark.parametrize("replaced", [AGENT_ID, WINDOWS_ID])
async def test_reinstalled(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, replaced: str
) -> None:
    """A system with a new agent_id keeps its button, but not its boot entry."""
    await agent.connect(os=LINUX, boot_entry=BOOT_ENTRY)
    await agent.connect(WINDOWS_KEY, os="Windows", boot_entry=BOOT_ENTRY)
    code = await _new_code(hass, loaded, "pair_again", system=replaced)
    key = await agent.pair(code, agent_id=NEW_ID)
    first = replaced == AGENT_ID
    old, stays = (INTO_LINUX, INTO_WINDOWS) if first else (INTO_WINDOWS, INTO_LINUX)
    # The operating system isn't known now, also after another setup.
    for _ in range(2):
        buttons = _buttons(hass, loaded)
        assert set(buttons) == {old, stays}
        assert buttons[old] == "Restart into my-pc"
        await hass.config_entries.async_reload(loaded.entry_id)
        await hass.async_block_till_done()
    await agent.connect(key, os="Fedora Linux")

    buttons = _buttons(hass, loaded)
    assert set(buttons) == {old, stays}
    assert buttons[old] == "Restart into Fedora Linux"
    systems = [loaded.data, loaded.data["more_systems"][0]]
    assert ["boot_entry" in system for system in systems] == [not first, first]

    other = WINDOWS_KEY if first else KEY
    await agent.connect(other, os="Any", restart_targets=[NEW_ID])
    call = _press(hass, old)
    command = await agent.command()
    assert command["agent_id"] == NEW_ID
    await agent.answer(command)
    await call


@pytest.mark.parametrize("agent_id", [AGENT_ID, NEW_ID])
async def test_reauthentication(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry, agent_id: str
) -> None:
    """The only system keeps its button for later."""
    await setup(hass, entry)
    button_id = entry.data["button_id"]
    await agent.connect(os=LINUX, boot_entry=BOOT_ENTRY)
    await agent.bye("unpaired")
    await hass.async_block_till_done()
    [flow] = entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    code = result["description_placeholders"]["code"]
    await agent.pair(code, agent_id=agent_id)
    assert entry.data["button_id"] == button_id
    assert ("boot_entry" in entry.data) == (agent_id == AGENT_ID)


@pytest.mark.parametrize(
    ("changes", "unique_id", "left"),
    [
        # 0.5.0 unpaired the first system.
        ({"key_hash": None}, AGENT_ID, ["2" * 32, "3" * 32]),
        # It paired a further one instead of the first.
        ({}, WINDOWS_ID, ["1" * 32, "3" * 32]),
        # Only one is left.
        ({"key_hash": None}, WINDOWS_ID, []),
    ],
)
async def test_after_a_downgrade(
    hass: HomeAssistant,
    dual_boot: MockConfigEntry,
    changes: dict[str, None],
    unique_id: str,
    left: list[str],
) -> None:
    """The buttons follow their systems, and those without one are removed."""
    data = {
        "key_hash": hash_key(KEY),
        "button_id": "1" * 32,
        "more_systems": [
            _system(WINDOWS_ID, button_id="2" * 32),
            _system(NEW_ID, button_id="3" * 32),
        ],
        **changes,
    }
    hass.config_entries.async_update_entry(
        dual_boot,
        unique_id=unique_id,
        data={key: value for key, value in data.items() if value is not None},
    )
    prefix = f"{dual_boot.entry_id}_restart_into_"
    registry = er.async_get(hass)
    for number in "1234":
        registry.async_get_or_create(
            "button", DOMAIN, prefix + number * 32, config_entry=dual_boot
        )
    await setup(hass, dual_boot)
    assert (
        sorted(
            button.unique_id.removeprefix(prefix)
            for button in er.async_entries_for_config_entry(
                registry, dual_boot.entry_id
            )
            if button.unique_id.startswith(prefix)
        )
        == left
    )


async def test_button_ids_are_kept(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """Another setup changes nothing."""
    stored(loaded)
    data = dict(loaded.data)
    assert data["button_id"] != data["more_systems"][0]["button_id"]
    buttons = _buttons(hass, loaded)
    await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done()
    assert loaded.data == data
    assert _buttons(hass, loaded) == buttons


@pytest.mark.parametrize(
    ("agent_id", "reason"),
    [
        (WINDOWS_ID, f"replaced {WINDOWS_ID}"),
        ("not a hash", "replaced"),
        (AGENT_ID, "replaced"),
    ],
)
async def test_replaced(
    hass: HomeAssistant,
    agent: FakeAgent,
    dual_boot: MockConfigEntry,
    agent_id: str,
    reason: str,
) -> None:
    """The reason names another system, but not a clone."""
    if agent_id != AGENT_ID:
        data = {**dual_boot.data, "more_systems": [_system(agent_id, os="Windows")]}
        hass.config_entries.async_update_entry(dual_boot, data=data)
    await setup(hass, dual_boot)
    old = await agent.connect(os=LINUX)
    with patch(
        "custom_components.ha_computer_link.views.hash_key",
        return_value=hash_key(KEY if agent_id == AGENT_ID else agent_id),
    ):
        await agent.open()
    message = await old.receive(timeout=1)
    assert (message.data, message.extra) == (4000, reason)


def _error(
    code: str = "boot_next_failed", agent_id: str = WINDOWS_ID
) -> dict[str, Any]:
    """Return the fields of a status after a failed restart."""
    message = "the\n`reason`" + "x" * 500
    error = {"agent_id": agent_id, "code": code, "message": message}
    return {"os": LINUX, "restart_into_error": error}


@pytest.mark.parametrize(
    ("code", "key"),
    [
        ("no_boot_entry", "restart_into_no_boot_entry"),
        ("boot_next_failed", "restart_into_boot_next_failed"),
        ("blocked", "restart_into_blocked"),
        ("internal", "restart_into_failed"),
        ("added_later", "restart_into_failed"),
    ],
)
async def test_issue(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    code: str,
    key: str,
) -> None:
    """The user learns why the computer stayed on, until the next status without it."""
    issues = ir.async_get(hass).issues
    await agent.connect(os=LINUX, shutdown=REBOOT)
    assert hass.states.get(STATE).state == "restarting"
    await agent.status(**_error(code))
    assert hass.states.get(STATE).state == "on"
    [issue] = issues.values()
    assert issue.translation_key == key
    placeholders = issue.translation_placeholders
    assert (placeholders["name"], placeholders["system"]) == ("my-pc", "Windows")
    assert placeholders["message"].startswith("the 'reason'xxx")
    assert len(placeholders["message"]) == 200
    for language, tab in (("en", "**Other systems**"), ("pl", "**Inne systemy**")):
        texts = await async_get_translations(hass, language, "issues", [DOMAIN])
        title, text = (
            texts[f"component.{DOMAIN}.issues.{key}.{part}"].format(**placeholders)
            for part in ("title", "description")
        )
        assert "my-pc" in title
        assert "Windows" in title
        assert (tab in text) == (code in ("no_boot_entry", "boot_next_failed"))

    await agent.bye("sleep")
    assert issues
    await agent.connect(os=LINUX)
    assert not issues


async def test_issue_without_a_message(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The code stands for it, as plain and as short."""
    error = {"agent_id": WINDOWS_ID, "code": "`a\nb" + "x" * 500, "message": " "}
    await agent.connect(os=LINUX, restart_into_error=error)
    [issue] = ir.async_get(hass).issues.values()
    message = issue.translation_placeholders["message"]
    assert message.startswith("'a bxxx")
    assert len(message) == 200


@pytest.mark.parametrize("how", ["system", "unload", "remove", "failed_unload"])
async def test_issue_disappears(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, how: str
) -> None:
    """Nothing is left of a system or a computer that is gone."""
    issues = ir.async_get(hass).issues
    await agent.connect(**_error(agent_id=NEW_ID))
    assert not issues  # Not a system of this computer.
    await agent.status(**_error())
    assert len(issues) == 1
    if how == "system":
        async_remove_system(hass, loaded, WINDOWS_ID)
    elif how == "unload":
        await hass.config_entries.async_unload(loaded.entry_id)
    elif how == "remove":
        await hass.config_entries.async_remove(loaded.entry_id)
    else:
        with patch(
            "custom_components.ha_computer_link.async_unload_entry", return_value=False
        ):
            await hass.config_entries.async_remove(loaded.entry_id)
    assert not issues


async def test_diagnostics(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The boot entries and the other systems are as private as the agent_id."""
    await agent.connect(
        **_error(), boot_entry=BOOT_ENTRY, restart_targets=[WINDOWS_ID], mac=MAC
    )
    text = str(await async_get_config_entry_diagnostics(hass, loaded))
    assert "boot_next_failed" in text
    for private in (WINDOWS_ID, BOOT_ENTRY, MAC):
        assert private not in text
