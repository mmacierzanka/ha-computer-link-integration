"""The connection to one computer and the state that the entities show."""

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
import itertools
import logging
import re
from typing import Any, override

from aiohttp import WSCloseCode, WSMsgType, web
import wakeonlan

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_BROADCAST_ADDRESS, CONF_MAC
from homeassistant.core import (
    CALLBACK_TYPE,
    EventOrigin,
    HassJob,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_AGENT_ID,
    CONF_BOOT_ENTRY,
    CONF_HOSTNAME,
    CONF_KEY_HASH,
    CONF_OS,
    CONF_STARTUP_TIME,
    DEFAULT_STARTUP_TIME,
    DOMAIN,
)
from .notifications import (
    DATA_NOTIFICATIONS,
    EVENT_NOTIFICATION_ACTION,
    MAX_REMEMBERED,
    SentNotification,
    create_command,
)
from .protocol import (
    CLOSE_PROTOCOL_ERROR,
    CLOSE_REPLACED,
    HASH_PATTERN,
    ProtocolError,
    parse_message,
)
from .systems import (
    async_remove_system,
    async_set_systems,
    find_system,
    get_systems,
    has_key,
    restart_names,
)

_LOGGER = logging.getLogger(__name__)

SETUP_GRACE = 60
RECONNECT_GRACE = 10
STATUS_TIMEOUT = 10
RESULT_TIMEOUT = 10
# How long systemd lets a service stop by default.
RESTART_EXTRA_TIME = 90
# As when pairing.
MAX_HOSTNAME = 64
MAX_OTHER_SYSTEMS = 32

COMMAND_ERRORS = {
    "blocked",
    "internal",
    "lock_unconfirmed",
    "no_boot_entry",
    "no_session",
    "not_shown",
    "unknown_action",
    "unlock_not_allowed",
    "unlock_unconfirmed",
}

# Those with a repair issue of their own.
RESTART_INTO_ERRORS = {"blocked", "boot_next_failed", "no_boot_entry"}

type AgentConfigEntry = ConfigEntry[AgentCoordinator]


def _plain(text: str) -> str:
    """Return the text of an error from the computer in one short line."""
    return " ".join(text.split())[:200]


class NoAnswerError(HomeAssistantError):
    """The computer isn't connected or didn't confirm a command."""

    def __init__(self, key: str) -> None:
        """Initialize with the key of the translated message."""
        super().__init__(translation_domain=DOMAIN, translation_key=key)


class CommandError(HomeAssistantError):
    """The computer refused a command."""

    def __init__(self, code: str, message: str) -> None:
        """Initialize with the error code and message from the computer."""
        self.code = code
        super().__init__(
            translation_domain=DOMAIN,
            translation_key=code if code in COMMAND_ERRORS else "command_failed",
            translation_placeholders={"message": _plain(message)},
        )


@dataclass(frozen=True)
class AgentState:
    """What the entities show. It outlives a short break in the connection."""

    connected: bool | None = None  # None until it is known after the setup.
    shutdown_at: datetime | None = None
    restart: bool = False  # The pending shutdown is a restart.
    os: str | None = None  # None before 0.5.0.
    version: str | None = None
    locked: bool | None = None  # None when there is nothing to lock.
    can_unlock: bool = False  # Whether the user allowed it on the computer.
    asleep: bool = False
    # The agent_id of the systems that the running one can start.
    restart_targets: tuple[str, ...] = ()
    # Why the last restart into another system didn't come, until the next status.
    restart_into_error: dict[str, str] | None = None


class Connection:
    """One WebSocket, opened with the key of one system."""

    def __init__(self, websocket: web.WebSocketResponse, key_hash: str) -> None:
        """Initialize a connection that waits for the first status."""
        self.websocket = websocket
        self.key_hash = key_hash
        self.ready = False
        self.hello: dict[str, Any] | None = None  # The last one sent.
        self.command_ids = itertools.count(1)
        # The result is None when the connection is lost.
        self.commands: dict[int, asyncio.Future[dict[str, Any] | None]] = {}


class AgentCoordinator(DataUpdateCoordinator[AgentState]):
    """Holds the connection of one computer. Nothing is polled."""

    config_entry: AgentConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: AgentConfigEntry, version: str
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, _LOGGER, name=entry.title, config_entry=entry)
        self.data = AgentState()
        self._version = version
        self._connection: Connection | None = None
        self._stopped = False
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._cancel_startup: CALLBACK_TYPE | None = None
        self._cancel_restart: CALLBACK_TYPE | None = None
        self._notifications = hass.data.setdefault(DATA_NOTIFICATIONS, {}).setdefault(
            entry.entry_id, {}
        )
        self._async_disconnect_later(SETUP_GRACE)

    @override
    async def _async_update_data(self) -> AgentState:
        """Return the known state when an update is forced."""
        return self.data

    async def async_handle(
        self, request: web.Request, websocket: web.WebSocketResponse, key_hash: str
    ) -> web.WebSocketResponse:
        """Serve a connection until it ends."""
        await websocket.prepare(request)
        if self._stopped or not has_key(self.config_entry, key_hash):
            await websocket.close(code=WSCloseCode.GOING_AWAY)
            return websocket

        connection = Connection(websocket, key_hash)
        self.async_drop_connection(CLOSE_REPLACED, self._replaced_reason(key_hash))
        self._connection = connection
        failed = False
        try:
            async with asyncio.timeout(STATUS_TIMEOUT) as deadline:
                connection.hello = self._hello(key_hash)
                await websocket.send_str(json_dumps(connection.hello))
                while self._connection is connection:
                    message = await websocket.receive()
                    if message.type is WSMsgType.BINARY:
                        raise ProtocolError("binary frame")
                    if message.type is not WSMsgType.TEXT:
                        break
                    if self._connection is connection:
                        self._async_handle_message(connection, message.data)
                    if connection.ready and not deadline.expired():
                        deadline.reschedule(None)
        except (ProtocolError, TimeoutError) as err:
            _LOGGER.debug("%s broke the protocol: %s", self.name, err or "no status")
            failed = True
        except ConnectionError as err:
            _LOGGER.debug("Lost the connection to %s: %s", self.name, err)
        finally:
            # Home Assistant cancels this when the connection breaks: don't await here.
            self._async_detach(
                connection,
                # A missing pong.
                at_once=isinstance(websocket.exception(), TimeoutError),
            )
        if failed:
            await websocket.close(code=CLOSE_PROTOCOL_ERROR, message=b"protocol_error")
        return websocket

    def _replaced_reason(self, key_hash: str) -> bytes:
        """Tell the old connection which other system takes over, if it is another."""
        system = find_system(self.config_entry, key_hash)
        if (
            system
            and self._connection
            and self._connection.key_hash != key_hash
            and re.match(HASH_PATTERN, system[CONF_AGENT_ID])
        ):
            return f"replaced {system[CONF_AGENT_ID]}".encode()
        return b"replaced"

    def _hello(self, key_hash: str) -> dict[str, Any]:
        """Return the first message for the system with this key."""
        names = restart_names(self.config_entry)
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, self.config_entry.entry_id), self.config_entry.entry_id
        )
        return {
            "type": "hello",
            "version": self._version,
            "device_path": f"/config/devices/device/{device.id}" if device else None,
            "systems": [
                {
                    "agent_id": system[CONF_AGENT_ID],
                    "name": names[system[CONF_AGENT_ID]],
                    "boot_entry": system.get(CONF_BOOT_ENTRY),
                }
                for system in get_systems(self.config_entry)
                if system[CONF_AGENT_ID] in names and system[CONF_KEY_HASH] != key_hash
            ][:MAX_OTHER_SYSTEMS],
        }

    async def async_entry_updated(
        self, _hass: HomeAssistant, entry: AgentConfigEntry
    ) -> None:
        """Show the systems as they are now, also to the connected one."""
        self._async_update_issue()
        self.async_update_listeners()
        connection = self._connection
        if connection is None or not has_key(entry, connection.key_hash):
            return
        if (hello := self._hello(connection.key_hash)) != connection.hello:
            connection.hello = hello
            with suppress(ConnectionError):
                await connection.websocket.send_str(json_dumps(hello))

    @callback
    def _async_handle_message(self, connection: Connection, text: str) -> None:
        """Handle one message."""
        message = parse_message(text)
        match message["type"]:
            case "status":
                # First, because the new state can start an automation at once.
                connection.ready = True
                self._async_handle_status(connection, message)
            case "result":
                command = connection.commands.get(message["id"])
                if command and not command.done():
                    command.set_result(message)
            case "bye":
                self._async_cancel_startup()
                self._async_cancel_restart()
                self.data = replace(
                    self.data,
                    asleep=message["reason"] == "sleep",
                    shutdown_at=None,
                    restart=False,
                )
                if message["reason"] == "restart":
                    self._async_restarting()
                self._async_detach(connection, at_once=True)
                if message["reason"] == "unpaired":
                    self._async_unpair(connection)
            case "notification_action":
                self._async_handle_answer(message["id"], message["action"])

    @callback
    def _async_handle_status(
        self, connection: Connection, status: dict[str, Any]
    ) -> None:
        """Show the new state and remember what is stored in the entry."""
        self._async_cancel_timer()
        self._async_cancel_startup()
        self._async_cancel_restart()
        shutdown = status["shutdown"]
        self.async_set_updated_data(
            AgentState(
                connected=True,
                shutdown_at=shutdown and shutdown["at"],
                restart=shutdown is not None and shutdown["type"] == "reboot",
                os=status.get("os"),
                version=status["version"],
                locked=status["locked"],
                can_unlock=status["can_unlock"],
                restart_targets=tuple(status["restart_targets"]),
                restart_into_error=status["restart_into_error"],
            )
        )
        entry = self.config_entry
        systems = get_systems(entry)
        for system in systems:
            if system.get(CONF_KEY_HASH) == connection.key_hash:
                system[CONF_HOSTNAME] = status["hostname"][:MAX_HOSTNAME]
                for key in (CONF_OS, CONF_BOOT_ENTRY):
                    system.pop(key, None)
                    if value := status.get(key):
                        system[key] = value
        async_set_systems(self.hass, entry, systems)
        self._async_update_issue()
        if status["mac"] and status["mac"] != entry.data.get(CONF_MAC):
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_MAC: status["mac"]}
            )

    @callback
    def _async_update_issue(self) -> None:
        """Tell the user why the computer didn't restart into another system."""
        issue_id = f"restart_into_{self.config_entry.entry_id}"
        error = self.data.restart_into_error
        name = error and restart_names(self.config_entry).get(error["agent_id"])
        if not error or not name:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        code = error["code"] if error["code"] in RESTART_INTO_ERRORS else "failed"
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=f"restart_into_{code}",
            translation_placeholders={
                "name": self.config_entry.title,
                "system": name,
                # Inside backticks the frontend shows it as it is.
                "message": _plain(error["message"].strip() or error["code"]).replace(
                    "`", "'"
                ),
            },
        )

    @callback
    def _async_unpair(self, connection: Connection) -> None:
        """Remove the system, and ask for a new pairing if it was the only one."""
        entry = self.config_entry
        for system in get_systems(entry):
            if system.get(CONF_KEY_HASH) == connection.key_hash:
                async_remove_system(self.hass, entry, system[CONF_AGENT_ID])
        if CONF_KEY_HASH not in entry.data:
            entry.async_start_reauth(self.hass)

    @callback
    def async_check_key(self) -> None:
        """Close the connection if its key isn't valid any more."""
        if self._connection and not has_key(
            self.config_entry, self._connection.key_hash
        ):
            self.async_drop_connection()

    @callback
    def async_drop_connection(
        self, code: int = WSCloseCode.GOING_AWAY, message: bytes = b""
    ) -> None:
        """Close the connection without waiting: a dead one takes seconds."""
        if (connection := self._connection) is None:
            return
        self._async_detach(connection)
        self.hass.async_create_background_task(
            connection.websocket.close(code=code, message=message),
            f"{DOMAIN} close {self.name}",
        )

    @callback
    def async_stop(self, *_: Any) -> None:
        """Close the connection and accept no other."""
        self._stopped = True
        self._async_cancel_timer()
        self._async_cancel_startup()
        self._async_cancel_restart()
        self.async_drop_connection()
        self.data = replace(self.data, restart_into_error=None)
        self._async_update_issue()

    @callback
    def _async_detach(self, connection: Connection, *, at_once: bool = False) -> None:
        """Stop using a connection. The entities keep their state unless at_once."""
        if self._connection is not connection:
            return
        self._connection = None
        for command in connection.commands.values():
            if not command.done():
                command.set_result(None)
        if self._stopped:
            return
        if self.data.restart and self._cancel_restart is None:
            self._async_restarting()
        if at_once:
            self._async_disconnected()
        elif self.data.connected and self._cancel_timer is None:
            self._async_disconnect_later(RECONNECT_GRACE)

    @callback
    def _async_disconnect_later(self, seconds: int) -> None:
        self._cancel_timer = async_call_later(
            self.hass,
            seconds,
            HassJob(self._async_disconnected, cancel_on_shutdown=True),
        )

    @callback
    def _async_cancel_timer(self) -> None:
        if self._cancel_timer:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _async_disconnected(self, _now: datetime | None = None) -> None:
        """Show the computer as disconnected."""
        self._async_cancel_timer()
        self.async_set_updated_data(
            replace(
                self.data,
                connected=False,
                shutdown_at=None,
                restart=False,
                os=None,
                locked=None,
                can_unlock=False,
                restart_targets=(),
            )
        )

    @callback
    def _async_cancel_startup(self) -> None:
        if self._cancel_startup:
            self._cancel_startup()
            self._cancel_startup = None

    @callback
    def _async_startup_over(self, _now: datetime) -> None:
        """Show the actual state of a computer that didn't connect in time."""
        self._async_cancel_startup()
        self.async_update_listeners()

    @callback
    def _async_restarting(self) -> None:
        """Expect the computer back, unless the startup time is turned off."""
        if seconds := self._startup_time:
            self._cancel_restart = async_call_later(
                self.hass,
                seconds + RESTART_EXTRA_TIME,
                HassJob(self._async_restart_over, cancel_on_shutdown=True),
            )

    @callback
    def _async_cancel_restart(self) -> None:
        if self._cancel_restart:
            self._cancel_restart()
            self._cancel_restart = None

    @callback
    def _async_restart_over(self, _now: datetime) -> None:
        """Show the actual state of a computer that didn't come back in time."""
        self._async_cancel_restart()
        self.async_update_listeners()

    @property
    def _startup_time(self) -> float:
        return self.config_entry.options.get(CONF_STARTUP_TIME, DEFAULT_STARTUP_TIME)

    @property
    def is_restarting(self) -> bool:
        """Return whether the computer went to restart and hasn't connected yet."""
        return self._cancel_restart is not None

    @property
    def is_starting(self) -> bool:
        """Return whether the computer was woken and hasn't connected yet."""
        return self._cancel_startup is not None and not self.is_ready

    @property
    def computer_state(self) -> str | None:
        """Return what the computer is doing, None until it is known."""
        state = self.data
        if state.connected:
            if state.shutdown_at is not None:
                return "restarting" if state.restart else "shutting_down"
            return "locked" if state.locked else "on"
        if self.is_restarting:
            return "restarting"
        if self.is_starting:
            return "starting"
        if state.connected is None:
            return None
        return "asleep" if state.asleep else "off"

    @property
    def is_ready(self) -> bool:
        """Return whether a command can be sent now."""
        return self._connection is not None and self._connection.ready

    async def async_command(self, action: str, **fields: Any) -> None:
        """Send a command and wait until the computer confirms it."""
        connection = self._connection
        if connection is None or not connection.ready:
            raise NoAnswerError("not_connected")
        command_id = next(connection.command_ids)
        command = connection.commands[command_id] = self.hass.loop.create_future()
        result = None
        try:
            async with asyncio.timeout(RESULT_TIMEOUT):
                await connection.websocket.send_str(
                    json_dumps(
                        {
                            "type": "command",
                            "id": command_id,
                            "action": action,
                            **fields,
                        }
                    )
                )
                result = await command
        except (TimeoutError, ConnectionError) as err:
            _LOGGER.debug("No result from %s: %s", self.name, err)
        finally:
            del connection.commands[command_id]

        if result is None:
            raise NoAnswerError("no_response")
        if not result["ok"]:
            code, text = result["error"]["code"], result["error"]["message"]
            raise CommandError(code, text)

    @callback
    def async_notify(
        self, message: str, title: str | None, data: Mapping[Any, Any] | None = None
    ) -> None:
        """Send a notification in the background. Never raises, whatever is in data."""
        if (created := create_command(message, title, data or {})) is None:
            return
        command, sent = created
        # The task starts at once, which keeps the order of the calls.
        self.hass.async_create_background_task(
            self._async_send_notification(command, sent), f"{DOMAIN} notify {self.name}"
        )

    async def _async_send_notification(
        self, command: dict[str, Any], sent: SentNotification | None
    ) -> None:
        """Send a notification and log why it wasn't shown."""
        notification_id = command["notification"]["id"] if sent else None
        if sent and self.is_ready:
            self._notifications[notification_id] = sent
            if len(self._notifications) > MAX_REMEMBERED:
                del self._notifications[next(iter(self._notifications))]
        try:
            await self.async_command(**command)
        except HomeAssistantError as err:
            if not isinstance(err, NoAnswerError):
                self._notifications.pop(notification_id, None)
            if isinstance(err, CommandError) and err.code == "notifications_disabled":
                _LOGGER.debug(
                    "Notifications are disabled on %s", self.config_entry.title
                )
            else:
                _LOGGER.warning(
                    "Notification for %s failed: %s", self.config_entry.title, err
                )

    @callback
    def _async_handle_answer(self, notification_id: str, action: str) -> None:
        """Fire the event of the companion app for a button that was sent."""
        sent = self._notifications.get(notification_id)
        if sent is None or action not in sent.actions:
            _LOGGER.warning(
                "Ignored an answer from %s to an unknown notification",
                self.config_entry.title,
            )
            return
        del self._notifications[notification_id]
        self.hass.bus.async_fire(
            EVENT_NOTIFICATION_ACTION,
            {**sent.event_data, "action": action},
            EventOrigin.remote,
        )

    async def async_wake(self) -> None:
        """Send a magic packet to the computer."""
        entry = self.config_entry
        if not (mac := entry.data.get(CONF_MAC)):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="no_mac"
            )
        address = entry.options.get(CONF_BROADCAST_ADDRESS) or "255.255.255.255"
        try:
            await self.hass.async_add_executor_job(
                partial(wakeonlan.send_magic_packet, mac, ip_address=address)
            )
        except OSError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="wake_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        if self._stopped:
            return
        self._async_cancel_startup()
        if seconds := self._startup_time:
            self._cancel_startup = async_call_later(
                self.hass,
                seconds,
                HassJob(self._async_startup_over, cancel_on_shutdown=True),
            )
            self.data = replace(self.data, asleep=False)
        self.async_update_listeners()
