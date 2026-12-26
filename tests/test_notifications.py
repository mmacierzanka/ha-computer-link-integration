"""Tests for notifications and the answers to them."""

import asyncio
from datetime import timedelta
import logging
import re
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.ha_computer_link.const import DOMAIN
from custom_components.ha_computer_link.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.ha_computer_link.pairing import hash_key
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import EventOrigin, HomeAssistant
from homeassistant.exceptions import ServiceNotFound
from homeassistant.helpers.service import async_get_cached_service_description
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import KEY, FakeAgent, setup

ACTION = "ha_computer_link_my_pc"
EVENT = "mobile_app_notification_action"
OPEN = {"action": "OPEN", "title": "Open"}


@pytest.fixture
async def loaded(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> MockConfigEntry:
    """Return the entry after its setup, before the computer connects."""
    await setup(hass, entry)
    return entry


async def _notify(
    hass: HomeAssistant, message: Any = "Text", action: str = ACTION, **data: Any
) -> None:
    """Call the action, which must neither wait nor fail."""
    async with asyncio.timeout(1):
        await hass.services.async_call(
            "notify", action, {"message": message, **data}, blocking=True
        )


async def _sent(
    hass: HomeAssistant, agent: FakeAgent, message: str = "Text", **data: Any
) -> dict[str, Any]:
    """Send a notification and return what the computer got."""
    await _notify(hass, message, **data)
    command = await agent.command()
    assert command["action"] == "notify"
    await agent.answer(command)
    return command["notification"]


async def _nothing_sent(agent: FakeAgent) -> None:
    with pytest.raises(TimeoutError):
        await agent.websocket.receive(timeout=0.05)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and DOMAIN in record.name
    ]


def _actions(hass: HomeAssistant) -> set[str]:
    return {
        name
        for name in hass.services.async_services_for_domain("notify")
        if name.startswith(DOMAIN)
    }


def _add(hass: HomeAssistant, title: str, age: int) -> MockConfigEntry:
    """Add an entry that is as many days old."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        unique_id=f"{title} {age}",
        data={"key_hash": hash_key(f"{title} {age}")},
    )
    object.__setattr__(entry, "created_at", dt_util.utcnow() - timedelta(days=age))
    entry.add_to_hass(hass)
    return entry


async def test_notification(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Everything the computer can show is sent."""
    await agent.connect()
    await _notify(
        hass,
        "Someone is\nat the door",
        title="Front door",
        target="ignored",
        data={
            "tag": "door",
            "clickAction": "/lovelace/door?kiosk",
            "url": "/other",
            "ttl": 0,
            "actions": [
                {"action": "OPEN_DOOR", "title": "Open", "icon": "sfsymbols:lock"},
                {"action": "URI", "title": "Camera", "uri": "https://example.com/"},
            ],
        },
    )
    command = await agent.command()
    notification_id = command["notification"].pop("id")
    assert re.fullmatch("[0-9a-f]{32}", notification_id)
    assert command == {
        "type": "command",
        "id": 1,
        "action": "notify",
        "notification": {
            "title": "Front door",
            "message": "Someone is\nat the door",
            "tag": "door",
            "link": "/lovelace/door?kiosk",
            "buttons": [
                {"action": "OPEN_DOOR", "title": "Open", "link": None},
                {"action": "URI", "title": "Camera", "link": "https://example.com/"},
            ],
            "urgency": "normal",
        },
    }
    assert (await _sent(hass, agent))["id"] != notification_id


async def test_entity(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The notify entity sends a title and a message, also without a connection."""

    async def send() -> None:
        await hass.services.async_call(
            "notify",
            "send_message",
            {
                "entity_id": "notify.my_pc_notifications",
                "title": "Front door",
                "message": "Text",
            },
            blocking=True,
        )

    await send()
    await agent.connect()
    await _nothing_sent(agent)
    await send()
    notification = (await agent.command())["notification"]
    del notification["id"]
    assert notification == {
        "title": "Front door",
        "message": "Text",
        "tag": None,
        "link": None,
        "buttons": [],
        "urgency": "normal",
    }


@pytest.mark.parametrize(
    ("text", "title", "message"),
    [
        ("a\r\nb\rc\u2028d", "a b c d", "a\nb\nc\nd"),
        ("a\tb\0\x1b\x7f\x9fc\ud800", "a bc", "a bc"),
        ("👩\u200d💻 <b>&amp;", "👩\u200d💻 <b>&amp;", "👩\u200d💻 <b>&amp;"),
        ("ż" * 200, "ż" * 200, "ż" * 200),
        ("ż" * 2000, "ż" * 199 + "…", "ż" * 2000),
        ("ż" * 2001, "ż" * 199 + "…", "ż" * 1999 + "…"),
        ("x\0" * 200, "x" * 200, "x" * 200),
        ("0", "0", "0"),
    ],
)
async def test_text(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    text: str,
    title: str,
    message: str,
) -> None:
    """Texts are plain and not too long."""
    await agent.connect()
    sent = await _sent(hass, agent, text, title=text)
    assert (sent["title"], sent["message"]) == (title, message)


@pytest.mark.parametrize(
    ("message", "data"),
    [
        ("", {}),
        ("\0", {"title": "\n"}),
        ("clear_notification", {}),
        ("clear_notification", {"data": {"tag": ""}}),
        ("clear_notification", {"data": {"tag": "x" * 201}}),
        ("command_screen_on", {}),
        ("kiosk_show_screensaver", {}),
        ("TTS", {"title": "Title", "data": {"tts_text": "Text"}}),
        ("request_location_update", {}),
        ("request_location_updates", {}),
        ("remove_channel", {}),
        ("delete_alert", {}),
        ("clear_badge", {}),
        ("update_complications", {}),
        ("update_widgets", {}),
        ("show_camera", {}),
        ("hide_camera", {}),
    ],
)
async def test_nothing_to_send(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    message: str,
    data: dict[str, Any],
) -> None:
    """Empty notifications and commands for a phone are left out."""
    await agent.connect()
    await _notify(hass, message, **data)
    await _nothing_sent(agent)
    assert not _warnings(caplog)


async def test_empty_message_with_a_title(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """One of the two is enough."""
    await agent.connect()
    sent = await _sent(hass, agent, "", title="Title")
    assert (sent["title"], sent["message"]) == ("Title", "")
    assert (await _sent(hass, agent, "Text", title=""))["title"] is None


@pytest.mark.parametrize("tag", ["door", 7])
async def test_clear_notification(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, tag: Any
) -> None:
    """The tag tells which notification to remove."""
    await agent.connect()
    await _notify(hass, "clear_notification", data={"tag": tag})
    command = {"id": 1, "action": "clear_notification", "tag": str(tag)}
    assert await agent.command() == {"type": "command", **command}


@pytest.mark.parametrize(
    ("link", "valid"),
    [
        ("/", True),
        ("/lovelace/door?a=../b#/./c", True),
        ("/a/.../b..c/%2f", True),
        ("http://192.0.2.1:8080/a?b=c#d", True),
        ("https://[2001:db8::1]:8443/", True),
        ("https://example.com/@user", True),
        ("https://example.com/" + "a" * 980, True),
        ("https://example.com/" + "a" * 981, False),
        ("", False),
        ("noAction", False),
        ("app://com.example", False),
        ("entityId:light.lamp", False),
        ("javascript:alert(1)", False),
        ("//example.com", False),
        ("/\\example.com", False),
        ("/a/../b", False),
        ("/a/%2e%2E", False),
        ("/a/.%2e?b", False),
        ("/.#a", False),
        ("/a b", False),
        ("/ż", False),
        ("/a\n", False),
        ("https://", False),
        ("https:///path", False),
        ("https://:443/", False),
        ("https://user@example.com/", False),
        ("https://user:password@example.com/", False),
        ("https://@example.com/", False),
        ("https://example.com:port/", False),
        ("https://example.com:99999/", False),
        ("https://[::1/", False),
        (7, False),
        (True, False),
        (["/a"], False),
        ({"a": "/a"}, False),
        (None, False),
    ],
)
async def test_links(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    link: Any,
    valid: bool,
) -> None:
    """Only web pages and paths in Home Assistant are opened."""
    await agent.connect()
    data = {"clickAction": link, "actions": [{**OPEN, "uri": link}]}
    sent = await _sent(hass, agent, data=data)
    assert sent["link"] == (link if valid else None)
    assert sent["buttons"][0]["link"] == sent["link"]
    # The first valid one counts.
    sent = await _sent(hass, agent, data={"clickAction": link, "url": "/url"})
    assert sent["link"] == (link if valid else "/url")


@pytest.mark.parametrize(
    "item",
    [
        None,
        "OPEN",
        {},
        {"action": "OPEN"},
        {"title": "Open"},
        {"action": "", "title": "Open"},
        {"action": "OPEN", "title": "\0"},
        {"action": "x" * 201, "title": "Open"},
        {"action": True, "title": "Open"},
        {"action": ["OPEN"], "title": "Open"},
        {"action": "\ud800", "title": "Open"},
        {"action": "OPEN", "title": {"a": "b"}},
        {"action": "URI", "title": "Open"},
        {"action": "URI", "title": "Open", "uri": "app://com.example"},
        {"action": "Reply", "title": "Open"},
        {"action": "OPEN", "title": "Open", "behavior": "TextInput"},
    ],
)
async def test_left_out_buttons(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, item: Any
) -> None:
    """A button that can't be shown gives its place to the next one."""
    await agent.connect()
    buttons = [{"action": str(number), "title": "x" * 101} for number in range(4)]
    sent = await _sent(hass, agent, data={"actions": [item, *buttons]})
    assert sent["buttons"] == [
        {"action": str(number), "title": "x" * 99 + "…", "link": None}
        for number in range(3)
    ]


@pytest.mark.parametrize(
    ("data", "changed"),
    [
        ({"tag": 7, "actions": [{"action": 1, "title": 2.5}]}, True),
        ({"tag": "x" * 201}, False),
        ({"tag": "\ud800"}, False),
        ({"tag": True}, False),
        ({"tag": ["a"], "url": {"_": "/a"}, "actions": "OPEN"}, False),
        ({"tag": 16**9999, "actions": {"action": "OPEN", "title": "Open"}}, False),
        ({"actions": None, 1: object(), None: {"a": [None]}}, False),
        ({"actions": [[[]]] * 10_000, "push": {"sound": {"critical": 1}}}, False),
    ],
)
async def test_malformed_data(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    data: dict[Any, Any],
    changed: bool,
) -> None:
    """What isn't understood is ignored and the rest is shown."""
    await agent.connect()
    sent = await _sent(hass, agent, data=data)
    assert sent["message"] == "Text"
    assert sent["link"] is None
    assert sent["tag"] == ("7" if changed else None)
    assert sent["buttons"] == (
        [{"action": "1", "title": "2.5", "link": None}] if changed else []
    )
    assert not _warnings(caplog)


@pytest.mark.parametrize(
    ("push", "urgency"),
    [
        ({"interruption-level": "passive"}, "low"),
        ({"interruption-level": "active"}, "normal"),
        ({"interruption-level": "time-sensitive"}, "normal"),
        (
            {
                "interruption-level": "critical",
                "sound": {"name": "default", "critical": 1, "volume": 1.0},
            },
            "critical",
        ),
        ({"interruption-level": "Critical"}, "normal"),
        ({"interruption-level": None}, "normal"),
        ({"interruption-level": 1}, "normal"),
        ({"interruption-level": ["critical"]}, "normal"),
        ({"interruption-level": {"critical": 1}}, "normal"),
        ({}, "normal"),
        (None, "normal"),
        ("critical", "normal"),
        (["interruption-level"], "normal"),
    ],
)
async def test_urgency(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    push: Any,
    urgency: str,
) -> None:
    """The level for iOS sets the urgency and stays unchanged in the event."""
    events = async_capture_events(hass, EVENT)
    await agent.connect()
    sent = await _sent(hass, agent, data={"push": push, "actions": [OPEN]})
    assert sent["urgency"] == urgency
    await agent.send(type="notification_action", id=sent["id"], action="OPEN")
    [event] = events
    assert event.data["push"] == push


async def test_largest_notification(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """It fits in a message of the protocol."""
    websocket = await agent.connect()
    button = {"action": "\x01" * 200, "title": "😀" * 100, "uri": "/" + "a" * 999}
    await _notify(
        hass,
        "😀" * 2000,
        title="😀" * 200,
        data={
            "tag": "\x01" * 200,
            "url": "/" + "a" * 999,
            "actions": [button, button, button],
        },
    )
    message = await websocket.receive(timeout=1)
    assert len(message.data.encode()) <= 32 * 1024


async def test_order(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Notifications come in the order of the calls, without waiting for results."""
    await agent.connect()
    for number in range(20):
        await _notify(hass, f"{number}")
    await _notify(hass, "clear_notification", data={"tag": "door"})
    commands = [await agent.command() for _ in range(21)]
    assert [command["id"] for command in commands] == list(range(1, 22))
    assert [command["notification"]["message"] for command in commands[:20]] == [
        f"{number}" for number in range(20)
    ]


@pytest.mark.parametrize("message", ["Private", "clear_notification"])
@pytest.mark.parametrize(
    ("how", "reason"),
    [
        ("not_connected", "isn't connected"),
        ("no_result", "didn't confirm"),
        ("lost", "didn't confirm"),
        ("not_shown", "nobody is logged in"),
        ("unknown_action", "Update HA Computer Link"),
    ],
)
async def test_failures(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    message: str,
    how: str,
    reason: str,
) -> None:
    """A script goes on, and the log tells why nothing was shown."""
    caplog.set_level(logging.INFO)
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "all_devices": {
                    "sequence": [
                        {
                            "action": f"notify.{ACTION}",
                            "data": {"message": message, "data": {"tag": "private"}},
                        },
                        {"event": "next_device"},
                    ]
                }
            }
        },
    )
    events = async_capture_events(hass, "next_device")
    if how != "not_connected":
        await agent.connect()
    with patch(
        "custom_components.ha_computer_link.coordinator.RESULT_TIMEOUT",
        0 if how == "no_result" else 10,
    ):
        await hass.services.async_call("script", "all_devices", blocking=True)
        assert len(events) == 1
        if how == "lost":
            await agent.websocket.close()
        elif how in ("not_shown", "unknown_action"):
            error = {"code": how, "message": "nobody is logged in"}
            await agent.answer(await agent.command(), error)
        await asyncio.sleep(0.05)
    [warning] = _warnings(caplog)
    assert warning.startswith("Notification for my-pc failed: ")
    assert reason in warning
    assert "rivate" not in warning


async def test_notifications_disabled(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Disabled notifications don't fail, don't warn and aren't remembered."""
    caplog.set_level(logging.INFO)
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "all_devices": {
                    "sequence": [
                        {
                            "action": f"notify.{ACTION}",
                            "data": {
                                "message": "Text",
                                "data": {"actions": [OPEN]},
                            },
                        },
                        {"event": "next_device"},
                    ]
                }
            }
        },
    )
    next_events = async_capture_events(hass, "next_device")
    answer_events = async_capture_events(hass, EVENT)
    await agent.connect()

    await hass.services.async_call("script", "all_devices", blocking=True)
    assert len(next_events) == 1
    command = await agent.command()
    await agent.answer(
        command,
        {"code": "notifications_disabled", "message": "Notifications are disabled"},
    )
    await agent.settle()
    await hass.async_block_till_done()
    assert not _warnings(caplog)

    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": "notify.my_pc_notifications", "message": "Text"},
        blocking=True,
    )
    entity_command = await agent.command()
    await agent.answer(
        entity_command,
        {"code": "notifications_disabled", "message": "Notifications are disabled"},
    )
    await agent.settle()
    await hass.async_block_till_done()
    assert not _warnings(caplog)

    await agent.send(
        type="notification_action", id=command["notification"]["id"], action="OPEN"
    )
    assert not answer_events


async def test_answer(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The event has the fields that the companion app sends."""
    events = async_capture_events(hass, EVENT)
    await agent.connect()
    sent = await _sent(
        hass,
        agent,
        "Text\0",
        title="Title",
        data={
            "tag": 7,
            "ttl": 0,
            "sticky": True,
            "action": "overwritten",
            "message": "overwritten",
            "action_data": {"entity_id": "lock.door", "count": 1},
            "actions": [
                {"action": "REPLY", "title": "Left out"},
                {**OPEN, "uri": "/door"},
                {"action": "APP", "title": "App\n", "uri": "app://com.example"},
                {"action": 3, "title": "Three"},
            ],
        },
    )
    await agent.send(type="notification_action", id=sent["id"], action="APP")
    [event] = events
    assert event.data == {
        "action": "APP",
        "title": "Title",
        "message": "Text",
        "tag": "7",
        "ttl": "0",
        "sticky": True,
        "action_data": {"entity_id": "lock.door", "count": 1},
        "action_1_key": "OPEN",
        "action_1_title": "Open",
        "action_1_uri": "/door",
        "action_2_key": "APP",
        "action_2_title": "App",
        "action_2_uri": "app://com.example",
        "action_3_key": "3",
        "action_3_title": "Three",
    }
    assert event.origin is EventOrigin.remote
    assert event.context.user_id is None

    # Without a title there is none in the event.
    sent = await _sent(hass, agent, data={"actions": [OPEN]})
    await agent.send(type="notification_action", id=sent["id"], action="OPEN")
    assert events[1].data == {
        "action": "OPEN",
        "message": "Text",
        "action_1_key": "OPEN",
        "action_1_title": "Open",
    }


async def test_answers_that_do_not_count(
    hass: HomeAssistant,
    agent: FakeAgent,
    loaded: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only the first answer to a notification sent to this computer counts."""
    events = async_capture_events(hass, EVENT)
    other = _add(hass, "other", 1)
    await setup(hass, other)
    computer = FakeAgent(agent.client)
    await computer.connect("other 1")
    await agent.connect()
    sent = await _sent(hass, agent, data={"actions": [OPEN]})

    for sender, notification_id, action in (
        (agent, "0" * 32, "OPEN"),
        (agent, sent["id"], "PRIVATE"),
        (computer, sent["id"], "OPEN"),
    ):
        caplog.clear()
        await sender.send(type="notification_action", id=notification_id, action=action)
        [warning] = _warnings(caplog)
        assert "PRIVATE" not in warning
        assert not events

    for _ in range(2):
        await agent.send(type="notification_action", id=sent["id"], action="OPEN")
        assert len(events) == 1
    assert not agent.websocket.closed


@pytest.mark.parametrize(
    ("how", "count"),
    [("no_result", 1), ("error", 0), ("reload", 1), ("99_later", 1), ("100_later", 0)],
)
async def test_remembered(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry, how: str, count: int
) -> None:
    """A notification can be answered as long as it is remembered."""
    events = async_capture_events(hass, EVENT)
    await agent.connect()
    await _notify(hass, data={"actions": [OPEN]})
    command = await agent.command()
    if how == "no_result":
        await agent.websocket.close(code=1001)
        # What can't be sent doesn't push it out.
        for _ in range(100):
            await _notify(hass)
        await agent.connect()
    elif how == "error":
        await agent.answer(command, {"code": "not_shown", "message": ""})
        await agent.settle()
    elif how == "reload":
        await agent.answer(command)
        await hass.config_entries.async_reload(loaded.entry_id)
        await agent.connect()
    else:
        for _ in range(int(how.removesuffix("_later"))):
            await _sent(hass, agent)
    await agent.send(
        type="notification_action", id=command["notification"]["id"], action="OPEN"
    )
    assert len(events) == count


async def test_names(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The oldest of the entries with the same name keeps it."""
    hass.config_entries.async_update_entry(entry, title="PC")
    newer = _add(hass, "pc", 5)
    oldest = _add(hass, "Pc", 10)
    unnamed = _add(hass, "!", 1)
    # It has this name before anyone else, so the newer one gets the next.
    number = _add(hass, "PC 2", 7)
    await setup(hass, entry)
    prefix = f"{DOMAIN}_pc"
    assert _actions(hass) == {
        DOMAIN,
        prefix,
        f"{prefix}_2",
        f"{prefix}_3",
        f"{prefix}_4",
    }

    async def reaches(action: str) -> None:
        await _notify(hass, action=action)
        assert (await agent.command())["action"] == "notify"

    await agent.connect()
    await reaches(f"{prefix}_4")
    # A disabled one still counts, but has no action.
    await hass.config_entries.async_set_disabled_by(
        oldest.entry_id, ConfigEntryDisabler.USER
    )
    assert _actions(hass) == {DOMAIN, f"{prefix}_2", f"{prefix}_3", f"{prefix}_4"}
    await reaches(f"{prefix}_4")
    # The same name now belongs to another computer.
    await hass.config_entries.async_remove(oldest.entry_id)
    assert _actions(hass) == {DOMAIN, prefix, f"{prefix}_2", f"{prefix}_3"}
    await reaches(f"{prefix}_3")
    hass.config_entries.async_update_entry(newer, title="Laptop")
    assert _actions(hass) == {
        DOMAIN,
        prefix,
        f"{prefix}_2",
        f"{DOMAIN}_laptop",
    }
    await reaches(prefix)
    await hass.config_entries.async_remove(number.entry_id)
    await hass.config_entries.async_unload(unnamed.entry_id)
    assert _actions(hass) == {prefix, f"{DOMAIN}_laptop"}
    _add(hass, "PC", 20)
    await hass.config_entries.async_reload(entry.entry_id)
    await agent.connect()
    await reaches(f"{prefix}_2")


async def test_action_follows_the_entry(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """The action is there also without a connection, but not without the entry."""
    assert _actions(hass) == {ACTION}
    description = async_get_cached_service_description(hass, "notify", ACTION)
    assert set(description["fields"]) == {"message", "title", "data"}
    # Only a legacy platform registers this one.
    assert not hass.services.has_service("notify", "notify")

    hass.config_entries.async_update_entry(loaded, title="Office PC")
    assert _actions(hass) == {f"{DOMAIN}_office_pc"}
    with pytest.raises(ServiceNotFound):
        await _notify(hass)
    await agent.connect()
    await _notify(hass, action=f"{DOMAIN}_office_pc")
    assert (await agent.command())["action"] == "notify"

    await hass.config_entries.async_reload(loaded.entry_id)
    assert _actions(hass) == {f"{DOMAIN}_office_pc"}
    await hass.config_entries.async_remove(loaded.entry_id)
    assert not _actions(hass)
    assert loaded.entry_id not in hass.data[f"{DOMAIN}_notifications"]


async def test_diagnostics(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Diagnostics don't contain notifications."""
    await agent.connect(os="Debian GNU/Linux")
    await _sent(hass, agent, "Private", data={"actions": [OPEN], "tag": "private"})
    text = str(await async_get_config_entry_diagnostics(hass, loaded))
    assert "Debian" in text
    assert "rivate" not in text
    assert "OPEN" not in text


async def test_key_is_not_enough_to_fire_any_event(
    hass: HomeAssistant, agent: FakeAgent, loaded: MockConfigEntry
) -> None:
    """Fields added to an answer don't get into the event."""
    events = async_capture_events(hass, EVENT)
    await agent.connect(KEY)
    sent = await _sent(hass, agent, data={"actions": [OPEN]})
    await agent.send(
        type="notification_action", id=sent["id"], action="OPEN", tag="forged"
    )
    assert "tag" not in events[0].data
