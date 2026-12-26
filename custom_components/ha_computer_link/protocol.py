"""Versions and messages of the protocol between the agent and Home Assistant."""

from collections.abc import Iterable
from datetime import datetime, timedelta
import re
from typing import Any

import probatio

from homeassistant.util.json import json_loads_object

VERSIONS = {1}
VERSION_PATTERN = re.compile(r"ha-computer-link\.v([0-9]{1,9})")

MAX_MESSAGE_SIZE = 32 * 1024
# The form of an agent_id and of the ID of a boot entry.
HASH_PATTERN = r"^[0-9a-f]{64}\Z"
MAX_HOSTNAME = 64
MAX_RESTART_TARGETS = 64
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
CLOSE_REPLACED = 4000
CLOSE_PROTOCOL_ERROR = 4001


class ProtocolError(Exception):
    """The agent sent something that breaks the protocol."""


class VersionError(Exception):
    """There is no common version."""

    def __init__(self, code: str) -> None:
        """Initialize with the error code that tells which side is outdated."""
        super().__init__(code)
        self.code = code


def common_version(protocols: Iterable[str]) -> str:
    """Return the highest version that both sides support."""
    agent = {
        int(match[1])
        for protocol in protocols
        if (match := VERSION_PATTERN.fullmatch(protocol.strip()))
    }
    if common := agent & VERSIONS:
        return f"ha-computer-link.v{max(common)}"
    if all(version < min(VERSIONS) for version in agent):
        raise VersionError("agent_outdated")
    raise VersionError("integration_outdated")


def _utc(value: Any) -> datetime:
    """Validate a timestamp."""
    if not isinstance(value, str):
        raise probatio.Invalid("not a timestamp")
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() != timedelta(0):
        raise probatio.Invalid("not in UTC")
    return timestamp


def _schema(fields: dict[str, Any]) -> probatio.Schema:
    """Require the fields not marked as optional and ignore the ones added later."""
    return probatio.Schema(fields, required=True, extra=probatio.ALLOW_EXTRA)


def _without_control_characters(value: str) -> str:
    return _CONTROL_CHARACTERS.sub("", value)


PAIR_REQUEST = _schema(
    {
        "code": str,
        "agent_id": probatio.All(str, probatio.Length(min=1, max=64)),
        "hostname": probatio.All(
            str,
            _without_control_characters,
            probatio.Length(min=1, max=MAX_HOSTNAME),
        ),
        "protocols": [str],
    }
)


def _command_id(value: Any) -> int:
    """Return a positive integer. A bool is an int for Python."""
    if type(value) is not int or value < 1:
        raise probatio.Invalid("not a positive integer")
    return value


_RESULT = {"id": _command_id}
_MESSAGES = {
    "status": _schema(
        {
            "time": _utc,
            "version": str,
            # Cut, not refused: the agent would only connect again with the same name.
            "hostname": probatio.All(
                str,
                _without_control_characters,
                lambda hostname: hostname[:MAX_HOSTNAME],
            ),
            # Missing before 0.5.0.
            probatio.Optional("os"): probatio.All(
                str, _without_control_characters, probatio.Length(min=1, max=100)
            ),
            "shutdown": probatio.Any(
                None,
                _schema(
                    {
                        "at": _utc,
                        # Missing before 0.5.0.
                        probatio.Optional("type", default="poweroff"): str,
                    }
                ),
            ),
            # Missing before 0.4.0.
            probatio.Optional("locked", default=None): probatio.Any(None, bool),
            # Missing before 0.5.0.
            probatio.Optional("can_unlock", default=False): bool,
            "mac": probatio.Any(
                None,
                probatio.All(str, probatio.Match(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\Z")),
            ),
            # The rest is missing before 0.6.0.
            probatio.Optional("boot_entry", default=None): probatio.Any(
                None, probatio.All(str, probatio.Match(HASH_PATTERN))
            ),
            probatio.Optional("restart_targets", default=list): probatio.All(
                [probatio.All(str, probatio.Match(HASH_PATTERN))],
                probatio.Length(max=MAX_RESTART_TARGETS),
            ),
            probatio.Optional("restart_into_error", default=None): probatio.Any(
                None, _schema({"agent_id": str, "code": str, "message": str})
            ),
        }
    ),
    "result": probatio.Any(
        _schema({**_RESULT, "ok": probatio.All(bool, True)}),
        _schema(
            {
                **_RESULT,
                "ok": probatio.All(bool, False),
                "error": _schema({"code": str, "message": str}),
            }
        ),
    ),
    "bye": _schema({"reason": str}),
    "notification_action": _schema({"id": str, "action": str}),
}


def parse_message(text: str) -> dict[str, Any]:
    """Return a valid message. Unknown types are returned unchecked."""
    try:
        message = json_loads_object(text)
        if not isinstance(message.get("type"), str):
            raise ProtocolError("no type")
        if schema := _MESSAGES.get(message["type"]):
            return schema(message)
    except (ValueError, probatio.Invalid) as err:
        raise ProtocolError(str(err)) from err
    return message
