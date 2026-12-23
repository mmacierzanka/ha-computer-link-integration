"""What the computer gets of a notification written for the companion app."""

from collections.abc import Mapping
from dataclasses import dataclass
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

EVENT_NOTIFICATION_ACTION = "mobile_app_notification_action"

MAX_REMEMBERED = 100
MAX_BUTTONS = 3
MAX_TITLE = 200
MAX_MESSAGE = 2000
MAX_BUTTON_TITLE = 100
MAX_ID = 200  # Of a tag and the action of a button.

APP_COMMAND_PREFIXES = ("command_", "kiosk_")
APP_COMMANDS = {
    "TTS",
    "clear_badge",
    "delete_alert",
    "hide_camera",
    "remove_channel",
    "request_location_update",
    "request_location_updates",
    "show_camera",
    "update_complications",
    "update_widgets",
}

# By the interruption level of the companion app for iOS.
URGENCIES = {"passive": "low", "time-sensitive": "critical", "critical": "critical"}

_REMOVED = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
_LINK = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]{1,1000}")


@dataclass(frozen=True)
class SentNotification:
    """What is needed when a button is clicked."""

    actions: frozenset[str]
    event_data: dict[Any, Any]


# By the ID of the entry and of the notification. Outlives a reload of the entry.
DATA_NOTIFICATIONS: HassKey[dict[str, dict[str, SentNotification]]] = HassKey(
    f"{DOMAIN}_notifications"
)


def _text(value: Any) -> str | None:
    """Return a string or a number as text, None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        text = str(value)
        text.encode()
    except ValueError:  # An integer with too many digits or a lone surrogate.
        return None
    return text


def _clean(text: str, limit: int, line_break: str = " ") -> str:
    """Return plain text of a limited length."""
    text = line_break.join(text.splitlines()).replace("\t", " ")
    text = _REMOVED.sub("", text)
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _link(value: Any) -> str | None:
    """Return a web address or a path in Home Assistant, None for anything else."""
    link = _text(value)
    if link is None or not _LINK.fullmatch(link):
        return None
    if link.startswith("/"):
        segments = re.split("[?#]", link)[0].replace("%2e", ".").replace("%2E", ".")
        if link.startswith("//") or {".", ".."} & set(segments.split("/")):
            return None
        return link
    if not link.startswith(("http://", "https://")):
        return None
    try:
        url = urlsplit(link)
        # Reading the port checks it.
        valid = url.hostname and "@" not in url.netloc and url.port != 0
    except ValueError:  # A wrong port or IPv6 address.
        return None
    return link if valid else None


def _button(item: Any) -> dict[str, str | None] | None:
    """Return a button, None when it can't be shown."""
    if not isinstance(item, Mapping):
        return None
    action = _text(item.get("action"))
    title = _clean(_text(item.get("title")) or "", MAX_BUTTON_TITLE)
    link = _link(item.get("uri"))
    if (
        not action
        or not title
        or len(action) > MAX_ID
        or (action == "URI" and link is None)
        or action.lower() == "reply"
        or (_text(item.get("behavior")) or "").lower() == "textinput"
    ):
        return None
    return {"action": action, "title": title, "link": link}


def _urgency(push: Any) -> str:
    """Return how important the notification is, normal when it isn't known."""
    level = push.get("interruption-level") if isinstance(push, Mapping) else None
    return URGENCIES.get(level, "normal") if isinstance(level, str) else "normal"


def create_command(
    message: str, title: str | None, data: Mapping[Any, Any]
) -> tuple[dict[str, Any], SentNotification | None] | None:
    """Return the command and what to remember, None when there is nothing to send."""
    tag = _text(data.get("tag"))
    if not tag or len(tag) > MAX_ID:
        tag = None
    if message == "clear_notification":
        return ({"action": message, "tag": tag}, None) if tag else None
    if message in APP_COMMANDS or message.startswith(APP_COMMAND_PREFIXES):
        return None

    message = _clean(message, MAX_MESSAGE, "\n")
    title = _clean(title or "", MAX_TITLE) or None
    if not message and not title:
        return None

    # Numbers become text, as on a phone.
    event_data = {
        key: (_text(value) or value) if isinstance(value, (int, float)) else value
        for key, value in data.items()
        if key != "actions"
    }
    buttons: list[dict[str, str | None]] = []
    actions = data.get("actions")
    for item in actions if isinstance(actions, (list, tuple)) else ():
        if (button := _button(item)) is None:
            continue
        buttons.append(button)
        prefix = f"action_{len(buttons)}"
        event_data[f"{prefix}_key"] = button["action"]
        event_data[f"{prefix}_title"] = button["title"]
        # The one from the action, also when the computer can't open it.
        if uri := _text(item.get("uri")):
            event_data[f"{prefix}_uri"] = uri
        if len(buttons) == MAX_BUTTONS:
            break
    if title:
        event_data["title"] = title
    event_data["message"] = message

    notification = {
        "id": secrets.token_hex(16),
        "title": title,
        "message": message,
        "tag": tag,
        "link": _link(data.get("clickAction")) or _link(data.get("url")),
        "buttons": buttons,
        "urgency": _urgency(data.get("push")),
    }
    return (
        {"action": "notify", "notification": notification},
        SentNotification(frozenset(button["action"] for button in buttons), event_data),
    )
