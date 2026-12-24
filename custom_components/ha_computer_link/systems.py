"""The operating systems of a computer, stored in its config entry.

The first one is the unique ID and fields of the entry itself, as in 0.5.0, the others
are in a list. Here all of them look the same.
"""

from collections import Counter
from collections.abc import Iterable
import secrets

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_AGENT_ID,
    CONF_BOOT_ENTRY,
    CONF_BUTTON_ID,
    CONF_HOSTNAME,
    CONF_KEY_HASH,
    CONF_MORE_SYSTEMS,
    CONF_OS,
    DOMAIN,
)

type System = dict[str, str]

FIRST_SYSTEM = (
    CONF_KEY_HASH,
    CONF_HOSTNAME,
    CONF_OS,
    CONF_BOOT_ENTRY,
    CONF_BUTTON_ID,
)


def get_systems(entry: ConfigEntry) -> list[System]:
    """Return copies of all systems. The only one may have no key."""
    first = {key: entry.data[key] for key in FIRST_SYSTEM if key in entry.data}
    return [
        {CONF_AGENT_ID: entry.unique_id, **first},
        *(dict(system) for system in entry.data.get(CONF_MORE_SYSTEMS, [])),
    ]


def find_system(entry: ConfigEntry, key_hash: str) -> System | None:
    """Return a copy of the system that the key belongs to."""
    return next(
        (
            system
            for system in get_systems(entry)
            if system.get(CONF_KEY_HASH) == key_hash
        ),
        None,
    )


def has_key(entry: ConfigEntry, key_hash: str) -> bool:
    """Return whether the key belongs to a system of this entry."""
    return find_system(entry, key_hash) is not None


@callback
def async_find_entry(hass: HomeAssistant, agent_id: str) -> ConfigEntry | None:
    """Return the entry that a system belongs to."""
    # The unique ID first: 0.5.0 may have added a system of a disabled entry again.
    return hass.config_entries.async_entry_for_domain_unique_id(
        DOMAIN, agent_id
    ) or next(
        (
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if any(system[CONF_AGENT_ID] == agent_id for system in get_systems(entry))
        ),
        None,
    )


def system_names(entry: ConfigEntry) -> dict[str, str]:
    """Return what the user sees for each system with a key, by its agent_id."""
    names: dict[str, str] = {}
    for system in get_systems(entry):
        if CONF_KEY_HASH not in system:
            continue
        base = system.get(CONF_HOSTNAME) or entry.title
        if CONF_OS in system:
            base = f"{base} ({system[CONF_OS]})"
        name = base
        number = 2
        while name in names.values():
            name = f"{base} {number}"
            number += 1
        names[system[CONF_AGENT_ID]] = name
    return names


def restart_names(entry: ConfigEntry) -> dict[str, str]:
    """Return the shorter names used for a restart into a system, by its agent_id.

    Empty when there is only one system.
    """
    names = system_names(entry)
    if len(names) < 2:
        return {}
    count = Counter(system.get(CONF_OS) for system in get_systems(entry))
    return names | {
        system[CONF_AGENT_ID]: system[CONF_OS]
        for system in get_systems(entry)
        if CONF_OS in system and count[system[CONF_OS]] == 1
    }


@callback
def async_set_systems(
    hass: HomeAssistant, entry: ConfigEntry, systems: Iterable[System]
) -> None:
    """Store all systems in one change and disconnect one that lost its key."""
    systems = list(systems)
    first, *more = systems
    for system in systems:
        system.setdefault(CONF_BUTTON_ID, secrets.token_hex(16))
    data = {
        key: value
        for key, value in entry.data.items()
        if key not in (*FIRST_SYSTEM, CONF_MORE_SYSTEMS)
    }
    data |= {key: first[key] for key in FIRST_SYSTEM if key in first}
    if more:
        data[CONF_MORE_SYSTEMS] = more
    hass.config_entries.async_update_entry(
        entry, unique_id=first[CONF_AGENT_ID], data=data
    )
    # Not only when loaded: the connection outlives a failed unload.
    if coordinator := getattr(entry, "runtime_data", None):
        coordinator.async_check_key()


@callback
def async_remove_system(hass: HomeAssistant, entry: ConfigEntry, agent_id: str) -> None:
    """Remove a system. The next one takes the place of the first.

    The only one just loses its key, so that the computer can be paired again.
    """
    systems = get_systems(entry)
    remaining = [system for system in systems if system[CONF_AGENT_ID] != agent_id]
    if not remaining:
        systems[0].pop(CONF_KEY_HASH, None)
        remaining = systems
    async_set_systems(hass, entry, remaining)


@callback
def async_repair_systems(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Put in order what 0.5.0 leaves behind, because it knows only the first system."""
    entries = hass.config_entries.async_entries(DOMAIN)
    unique_ids = {other.unique_id for other in entries}
    first, *more = get_systems(entry)
    more = [system for system in more if system[CONF_AGENT_ID] not in unique_ids]
    if more and CONF_KEY_HASH not in first:
        first, *more = more
    async_set_systems(hass, entry, [first, *more])
