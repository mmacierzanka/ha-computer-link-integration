"""The two addresses that the agent uses."""

import asyncio
from http import HTTPStatus

from aiohttp import hdrs, web
import probatio

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONTENT_TYPE_JSON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util.json import json_loads_object

from .const import DOMAIN
from .coordinator import AgentConfigEntry
from .pairing import (
    DATA_PAIRINGS,
    AlreadyPaired,
    InvalidCode,
    async_is_pending_key,
    async_pair,
    hash_key,
)
from .protocol import MAX_MESSAGE_SIZE, PAIR_REQUEST, VersionError, common_version
from .systems import has_key

MAX_PAIR_REQUEST_SIZE = 4 * 1024
PAIR_REQUEST_TIMEOUT = 10
HEARTBEAT = 15
VERSION_MESSAGES = {
    "agent_outdated": "The program on the computer is too old",
    "integration_outdated": "The integration in Home Assistant is too old",
}


@callback
def async_register_views(hass: HomeAssistant) -> None:
    """Register the views, once."""
    if DATA_PAIRINGS in hass.data:
        return
    hass.data[DATA_PAIRINGS] = set()
    hass.http.register_view(PairView)
    hass.http.register_view(ConnectView)


def outdated_issue_id(entry: AgentConfigEntry) -> str:
    """Return the ID of the repair issue about versions without a common one."""
    return f"outdated_{entry.entry_id}"


def _error(status: HTTPStatus, code: str, message: str) -> web.Response:
    # 401 and 403 must be returned: raising them counts as a failed login.
    return HomeAssistantView.json({"error": {"code": code, "message": message}}, status)


def _version_error(err: VersionError) -> web.Response:
    return _error(HTTPStatus.BAD_REQUEST, err.code, VERSION_MESSAGES[err.code])


class PairView(HomeAssistantView):
    """Exchanges a code for a key."""

    url = f"/api/{DOMAIN}/pair"
    name = f"api:{DOMAIN}:pair"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        """Pair a computer."""
        try:
            data = await self._async_read(request)
        except (
            ValueError,
            TimeoutError,
            probatio.Invalid,
            web.RequestPayloadError,
        ):
            return _error(
                HTTPStatus.BAD_REQUEST, "invalid_request", "Invalid pairing request"
            )
        try:
            common_version(data["protocols"])
        except VersionError as err:
            return _version_error(err)
        try:
            key = async_pair(
                request.app[KEY_HASS],
                data["code"],
                data["agent_id"],
                data["hostname"],
                request.remote,
            )
        except InvalidCode:
            return _error(
                HTTPStatus.FORBIDDEN, "invalid_code", "Wrong, used or expired code"
            )
        except AlreadyPaired:
            return _error(
                HTTPStatus.CONFLICT,
                "already_paired",
                "This computer is already in Home Assistant, pair it again with "
                "Reconfigure in the menu of its entry",
            )
        return self.json({"key": key})

    async def _async_read(self, request: web.Request) -> dict:
        """Return the valid body or raise an error."""
        if request.content_type != CONTENT_TYPE_JSON:
            raise ValueError("Not JSON")
        try:
            async with asyncio.timeout(PAIR_REQUEST_TIMEOUT):
                await request.content.readexactly(MAX_PAIR_REQUEST_SIZE + 1)
        except asyncio.IncompleteReadError as err:
            return PAIR_REQUEST(json_loads_object(err.partial))
        raise ValueError("Too large")


class ConnectView(HomeAssistantView):
    """Opens the WebSocket of a paired computer."""

    url = f"/api/{DOMAIN}/connect"
    name = f"api:{DOMAIN}:connect"
    requires_auth = False

    async def get(self, request: web.Request) -> web.StreamResponse:
        """Check the key and hand the connection over to the coordinator."""
        hass = request.app[KEY_HASS]
        scheme, _, key = request.headers.get(hdrs.AUTHORIZATION, "").partition(" ")
        key_hash = hash_key(key) if scheme.lower() == "bearer" else ""
        entry: AgentConfigEntry | None = next(
            (
                entry
                for entry in hass.config_entries.async_entries(DOMAIN)
                if key_hash and has_key(entry, key_hash)
            ),
            None,
        )
        if entry is None and not async_is_pending_key(hass, key_hash):
            return _error(HTTPStatus.UNAUTHORIZED, "invalid_key", "Unknown key")
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return _error(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "not_ready",
                "The computer isn't set up in Home Assistant yet, or is disabled there",
            )

        try:
            version = common_version(
                request.headers.get(hdrs.SEC_WEBSOCKET_PROTOCOL, "").split(",")
            )
        except VersionError as err:
            ir.async_create_issue(
                hass,
                DOMAIN,
                outdated_issue_id(entry),
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=err.code,
                translation_placeholders={"name": entry.title},
            )
            return _version_error(err)

        websocket = web.WebSocketResponse(
            heartbeat=HEARTBEAT,
            protocols=(version,),
            # aiohttp already refuses a message of exactly this size.
            max_msg_size=MAX_MESSAGE_SIZE + 1,
        )
        if not websocket.can_prepare(request):
            return _error(
                HTTPStatus.BAD_REQUEST,
                "websocket_blocked",
                "Not a WebSocket request, a proxy may have changed it",
            )
        ir.async_delete_issue(hass, DOMAIN, outdated_issue_id(entry))
        return await entry.runtime_data.async_handle(request, websocket, key_hash)
