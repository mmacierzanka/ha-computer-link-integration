"""Codes shown by the config flows and the keys given out for them."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
import hmac
import logging
import secrets

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_AGENT_ID,
    CONF_BUTTON_ID,
    CONF_HOSTNAME,
    CONF_KEY_HASH,
    DOMAIN,
)
from .systems import (
    async_find_entry,
    async_set_systems,
    get_systems,
    system_names,
)

_LOGGER = logging.getLogger(__name__)

DATA_PAIRINGS: HassKey[set[Pairing]] = HassKey(DOMAIN)

CODE_LIFETIME = 600
MAX_WRONG_CODES = 5


@dataclass(frozen=True)
class PairedComputer:
    """The computer that used a code."""

    agent_id: str
    hostname: str
    key_hash: str
    is_new: bool


class PairingError(Exception):
    """The code can't be used."""


class InvalidCode(PairingError):
    """No open config flow shows this code."""


class AlreadyPaired(PairingError):
    """The code can't be used for a computer that already has an entry."""


def hash_key(key: str) -> str:
    """Return the only form in which a key is stored."""
    return hashlib.sha256(key.encode(errors="surrogateescape")).hexdigest()


class Pairing:
    """The code of one config flow. It exists as long as the flow."""

    def __init__(
        self,
        hass: HomeAssistant,
        flow_id: str,
        entry_id: str | None,
        replace: str | None,
    ) -> None:
        """Create a code, valid from now on.

        It lets an unknown system take the place of the one with the agent_id replace.
        """
        self._hass = hass
        self.flow_id = flow_id
        self.entry_id = entry_id
        self.replace = replace
        self.computer: PairedComputer | None = None
        self.wrong_codes = 0
        # None when a computer was paired, otherwise why the code is no longer valid.
        self.outcome: asyncio.Future[str | None] = hass.loop.create_future()

        pairings = hass.data[DATA_PAIRINGS]
        used = {pairing.code for pairing in pairings}
        while (code := f"{secrets.randbelow(10**8):08}") in used:
            pass
        self.code = code
        pairings.add(self)
        self._cancel_expiry = async_call_later(
            hass, CODE_LIFETIME, HassJob(self._async_expire, cancel_on_shutdown=True)
        )

    @callback
    def async_finish(self, outcome: str | None) -> None:
        """Make the code invalid."""
        self._cancel_expiry()
        if not self.outcome.done():
            self.outcome.set_result(outcome)

    @callback
    def _async_expire(self, _now: datetime) -> None:
        self.async_finish("code_expired")

    @callback
    def async_remove(self) -> None:
        """Forget the code, and the key if no entry has it."""
        self._cancel_expiry()
        self._hass.data[DATA_PAIRINGS].discard(self)


@callback
def async_pair(
    hass: HomeAssistant, code: str, agent_id: str, hostname: str, remote: str | None
) -> str:
    """Use up a code and return the new key of the computer."""
    active = [
        pairing
        for pairing in hass.data[DATA_PAIRINGS]
        if not pairing.outcome.done()
        # Removed while its Reconfigure was open.
        and (
            pairing.entry_id is None
            or hass.config_entries.async_get_entry(pairing.entry_id)
        )
    ]
    for pairing in active:
        if hmac.compare_digest(pairing.code.encode(), code.encode()):
            break
    else:
        # Without an open code anyone could flood the log.
        if active:
            _LOGGER.warning("Wrong pairing code from %s", remote)
        for pairing in active:
            pairing.wrong_codes += 1
            if pairing.wrong_codes >= MAX_WRONG_CODES:
                pairing.async_finish("too_many_attempts")
        raise InvalidCode

    entry = async_find_entry(hass, agent_id)
    if pairing.entry_id is not None:
        if entry is not None and entry.entry_id != pairing.entry_id:
            raise AlreadyPaired
        entry = hass.config_entries.async_get_known_entry(pairing.entry_id)
    elif entry is not None and agent_id in system_names(entry):
        # Anyone with a code for a new computer could pretend to be this one.
        raise AlreadyPaired

    key = secrets.token_urlsafe(32)
    pairing.computer = PairedComputer(
        agent_id, hostname, hash_key(key), is_new=entry is None
    )
    if entry is not None:
        _async_set_key(hass, entry, pairing.computer, pairing.replace)
    pairing.async_finish(None)

    for flow_id in _obsolete_flows(hass, agent_id, entry) - {pairing.flow_id}:
        hass.config_entries.flow.async_abort(flow_id)
    return key


@callback
def _async_set_key(
    hass: HomeAssistant,
    entry: ConfigEntry,
    computer: PairedComputer,
    replace: str | None,
) -> None:
    """Give the key to a system of the entry, a new one or a replaced one."""
    new = {
        CONF_AGENT_ID: computer.agent_id,
        CONF_KEY_HASH: computer.key_hash,
        CONF_HOSTNAME: computer.hostname,
    }
    systems = get_systems(entry)
    ids = [system[CONF_AGENT_ID] for system in systems]
    if all(CONF_KEY_HASH not in system for system in systems):
        replace = entry.unique_id
    if computer.agent_id in ids:
        systems[ids.index(computer.agent_id)] |= new
    elif replace in ids:
        index = ids.index(replace)
        if CONF_BUTTON_ID in systems[index]:
            new[CONF_BUTTON_ID] = systems[index][CONF_BUTTON_ID]
        systems[index] = new
    else:
        systems.append(new)
    async_set_systems(hass, entry, systems)


def _obsolete_flows(
    hass: HomeAssistant, agent_id: str, entry: ConfigEntry | None
) -> set[str]:
    """Return other flows that would add the same computer or ask for its key."""
    flows = {
        other.flow_id
        for other in hass.data[DATA_PAIRINGS]
        if other.computer
        and other.computer.is_new
        and other.computer.agent_id == agent_id
    }
    if entry is not None:
        flows |= {
            flow["flow_id"]
            for flow in entry.async_get_active_flows(hass, {SOURCE_REAUTH})
        }
    return flows


@callback
def async_is_pending_key(hass: HomeAssistant, key_hash: str) -> bool:
    """Return whether the key belongs to a computer that has no entry yet."""
    return any(
        pairing.computer is not None
        and pairing.computer.is_new
        and pairing.computer.key_hash == key_hash
        for pairing in hass.data[DATA_PAIRINGS]
    )
