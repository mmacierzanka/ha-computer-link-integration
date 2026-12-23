"""The actions that send a notification, one for each computer."""

from collections.abc import Iterable

from homeassistant.components.notify import (
    ATTR_DATA,
    ATTR_MESSAGE,
    ATTR_TITLE,
    NOTIFY_SERVICE_SCHEMA,
)
from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.service import async_set_service_schema
from homeassistant.util import slugify
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .coordinator import AgentConfigEntry

DATA_ACTIONS: HassKey[dict[str, AgentConfigEntry]] = HassKey(f"{DOMAIN}_actions")

FIELDS = {
    ATTR_MESSAGE: {
        "required": True,
        "example": "Someone is at the door",
        "selector": {"text": {"multiline": True}},
    },
    ATTR_TITLE: {"example": "Front door", "selector": {"text": {}}},
    ATTR_DATA: {
        "example": '{"tag": "door", "url": "/lovelace/door"}',
        "selector": {"object": {}},
    },
}


def _names(entries: Iterable[AgentConfigEntry]) -> dict[str, AgentConfigEntry]:
    """Return the entries by the names of their actions, the oldest chooses first."""
    names: dict[str, AgentConfigEntry] = {}
    for entry in sorted(entries, key=lambda entry: entry.created_at):
        name = base = slugify(f"{DOMAIN}_{entry.title}")
        number = 2
        while name in names:
            name = f"{base}_{number}"
            number += 1
        names[name] = entry
    return names


@callback
def async_register_actions(hass: HomeAssistant) -> None:
    """Keep an action for every loaded entry, once.

    A legacy notify platform would also register notify.notify when it comes first.
    """
    if DATA_ACTIONS in hass.data:
        return
    actions = hass.data[DATA_ACTIONS] = {}

    @callback
    def async_notify(call: ServiceCall) -> None:
        actions[call.service].runtime_data.async_notify(
            call.data[ATTR_MESSAGE],
            call.data.get(ATTR_TITLE),
            call.data.get(ATTR_DATA),
        )

    @callback
    def async_update(_change: ConfigEntryChange, changed: AgentConfigEntry) -> None:
        if changed.domain != DOMAIN:
            return
        current = {
            name: entry
            for name, entry in _names(hass.config_entries.async_entries(DOMAIN)).items()
            if entry.state is ConfigEntryState.LOADED
        }
        old = set(actions)
        actions.clear()
        actions.update(current)
        for name in old - set(current):
            hass.services.async_remove(NOTIFY_DOMAIN, name)
        for name in set(current) - old:
            hass.services.async_register(
                NOTIFY_DOMAIN, name, async_notify, schema=NOTIFY_SERVICE_SCHEMA
            )
            async_set_service_schema(
                hass,
                NOTIFY_DOMAIN,
                name,
                {
                    "name": f"Send a notification via {name}",
                    "description": "Shows a notification on the computer. Takes the"
                    " same data as the action of the companion app.",
                    "fields": FIELDS,
                },
            )

    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, async_update)
