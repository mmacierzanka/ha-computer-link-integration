"""Tests for pairing and the config flows."""

import asyncio
from collections.abc import Generator
from datetime import timedelta
import json
from pathlib import Path
import sys
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ha_computer_link import async_setup
from custom_components.ha_computer_link.const import DOMAIN
from custom_components.ha_computer_link.pairing import hash_key
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData, UnknownFlow
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import AGENT_ID, KEY, MAC, PROTOCOL, FakeAgent, pass_time, setup

OTHER_ID = "0" * 64


async def _add(hass: HomeAssistant) -> tuple[str, str]:
    """Start adding a computer and return the flow and its code."""
    return _shown_code(
        await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    )


def _shown_code(result: ConfigFlowResult) -> tuple[str, str]:
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    return result["flow_id"], result["description_placeholders"]["code"]


async def _browser(hass: HomeAssistant, flow_id: str) -> ConfigFlowResult:
    """Do what the page does when it learns that the flow has changed."""
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(flow_id)


def _wrong(code: str) -> str:
    """Return a code that differs from the shown one."""
    return f"{(int(code.replace('-', '')) + 1) % 10**8:08}"


async def _error(agent: FakeAgent, **changes: Any) -> tuple[int, str]:
    response = await agent.post(**changes)
    return response.status, (await response.json())["error"]["code"]


def _sources(hass: HomeAssistant) -> list[str]:
    return [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ]


@pytest.fixture
def other(hass: HomeAssistant) -> MockConfigEntry:
    """Return the entry of another computer."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="other", unique_id=OTHER_ID, data={"key_hash": "other"}
    )
    entry.add_to_hass(hass)
    return entry


async def test_add(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A computer is added with the code and can connect only afterwards."""
    flow_id, code = await _add(hass)
    assert len(code) == 9
    assert code[4] == "-"

    key = await agent.pair(code)
    assert len(key) == 43
    assert await agent.refused(key) == (503, "not_ready")

    result = await _browser(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "my-pc"
    assert result["data"] == {"key_hash": hash_key(key)}
    assert result["result"].unique_id == AGENT_ID
    assert key not in str(result["result"].as_dict())

    # The request without an upgrade gets past the key now.
    assert await agent.refused(key) == (400, "websocket_blocked")
    assert await _error(agent, code=code.replace("-", "")) == (403, "invalid_code")
    await agent.connect(key)
    assert hass.states.get("switch.my_pc").state == "on"


async def test_add_without_the_browser(hass: HomeAssistant, agent: FakeAgent) -> None:
    """The integration adds the computer when nobody runs the last step."""
    _, code = await _add(hass)
    key = await agent.pair(code)
    await pass_time(hass, 9)
    assert not hass.config_entries.async_entries(DOMAIN)

    await pass_time(hass, 10)
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress()
    await agent.connect(key)


@pytest.fixture
def slow_setup() -> Generator[asyncio.Event]:
    """Hold the setup of an entry until the event is set."""
    finish = asyncio.Event()

    async def wait(*_: Any) -> bool:
        await finish.wait()
        return True

    with patch("custom_components.ha_computer_link.async_setup_entry", wait):
        yield finish


@pytest.mark.parametrize("first", ["browser", "integration"])
async def test_last_step_at_the_same_time(
    hass: HomeAssistant, agent: FakeAgent, slow_setup: asyncio.Event, first: str
) -> None:
    """The browser and the integration together add one entry."""
    flow_id, code = await _add(hass)
    await agent.pair(code)
    await hass.async_block_till_done()

    if first == "integration":
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        await asyncio.sleep(0.05)
    configure = hass.config_entries.flow.async_configure
    browser = hass.async_create_task(configure(flow_id))
    await asyncio.sleep(0.05)
    if first == "browser":
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        await asyncio.sleep(0.05)
    assert not browser.done()
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    slow_setup.set()
    result = await browser
    await hass.async_block_till_done()

    if first == "browser":
        assert result["type"] is FlowResultType.CREATE_ENTRY
    else:
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "added"
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED
    assert not hass.config_entries.flow.async_progress()


async def test_browser_disconnects_while_adding(
    hass: HomeAssistant, agent: FakeAgent, slow_setup: asyncio.Event
) -> None:
    """A last step that was cancelled halfway is finished by the integration."""
    flow_id, code = await _add(hass)
    key = await agent.pair(code)
    await hass.async_block_till_done()

    browser = hass.async_create_task(
        hass.config_entries.flow.async_configure(flow_id), eager_start=True
    )
    await asyncio.sleep(0.05)
    browser.cancel()
    await asyncio.wait({browser})
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is not ConfigEntryState.LOADED

    slow_setup.set()
    with patch("custom_components.ha_computer_link.config_flow.BROWSER_TIMEOUT", 0):
        await pass_time(hass, 11)
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {"key_hash": hash_key(key)}
    assert not hass.config_entries.flow.async_progress()


async def test_browser_disconnects_before_the_code(
    hass: HomeAssistant, agent: FakeAgent
) -> None:
    """The setup goes on, because Home Assistant wouldn't repeat it."""
    finish = asyncio.Event()

    async def slow_setup(*args: Any) -> bool:
        await finish.wait()
        return await async_setup(*args)

    with patch("custom_components.ha_computer_link.async_setup", slow_setup):
        browser = asyncio.create_task(_add(hass))
        await asyncio.sleep(0.05)
        browser.cancel()
        await asyncio.wait({browser})
        finish.set()
        flow_id, code = await _add(hass)
    key = await agent.pair(code)
    await _browser(hass, flow_id)
    await agent.connect(key)


async def test_last_step_cannot_be_cancelled(
    hass: HomeAssistant, agent: FakeAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Adding the first computer has nothing left to wait for."""
    base_platforms = {"button", "lock", "notify", "sensor", "switch"}
    for platform in base_platforms:
        monkeypatch.delitem(
            sys.modules, f"custom_components.{DOMAIN}.{platform}", raising=False
        )
    flow_id, code = await _add(hass)
    # Home Assistant sets them up at the start, with the platforms from YAML.
    assert not base_platforms & hass.config.components
    for platform in base_platforms:
        assert await async_setup_component(hass, platform, {})

    key = await agent.pair(code)
    await hass.async_block_till_done()
    browser = asyncio.create_task(
        hass.config_entries.flow.async_configure(flow_id), eager_start=True
    )
    assert browser.done()
    assert browser.result()["result"].state is ConfigEntryState.LOADED
    await agent.connect(key)


async def test_closed_before_the_last_step(
    hass: HomeAssistant, agent: FakeAgent
) -> None:
    """The key is dropped with the flow."""
    flow_id, code = await _add(hass)
    key = await agent.pair(code)
    hass.config_entries.flow.async_abort(flow_id)
    assert await agent.refused(key) == (401, "invalid_key")
    await pass_time(hass, 11)
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_closed_flow_has_no_code(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A code works only while its flow is open."""
    flow_id, code = await _add(hass)
    hass.config_entries.flow.async_abort(flow_id)
    assert await _error(agent, code=code.replace("-", "")) == (403, "invalid_code")


@pytest.mark.parametrize(
    "changes",
    [
        {"code": 12345678},
        {"code": None},
        {"agent_id": ""},
        {"agent_id": "x" * 65},
        {"hostname": ""},
        {"hostname": "x" * 65},
        {"hostname": ["my-pc"]},
        {"protocols": PROTOCOL},
        {"protocols": [1]},
        {"added_later": "x" * 4096},
    ],
)
async def test_invalid_request(
    hass: HomeAssistant, agent: FakeAgent, changes: dict[str, Any]
) -> None:
    """A malformed request is refused before the code is checked."""
    _, code = await _add(hass)
    code = code.replace("-", "")
    for _ in range(5):
        assert await _error(
            agent, **{"code": _wrong(code), "protocols": ["x"], **changes}
        ) == (400, "invalid_request")
    await agent.pair(code, added_later=True)


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        ("{}", "application/json"),
        ("[]", "application/json"),
        ("{", "application/json"),
        ("", "application/json"),
        ("{}", "text/plain"),
    ],
)
async def test_invalid_body(
    hass: HomeAssistant, agent: FakeAgent, body: str, content_type: str
) -> None:
    """Only a JSON object sent as JSON is accepted."""
    await _add(hass)
    response = await agent.client.post(
        f"/api/{DOMAIN}/pair", data=body, headers={"Content-Type": content_type}
    )
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "invalid_request"


async def test_broken_compression(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A body that can't be decompressed is a malformed request."""
    await _add(hass)
    response = await agent.client.post(
        f"/api/{DOMAIN}/pair",
        data=b"broken",
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    ("protocols", "error"),
    [
        ([], "agent_outdated"),
        (["something.v9"], "agent_outdated"),
        (["ha-computer-link.v0"], "agent_outdated"),
        (["ha-computer-link.v3", "ha-computer-link.v2"], "integration_outdated"),
        (["ha-computer-link.v2", "ha-computer-link.v0"], "integration_outdated"),
    ],
)
async def test_versions(
    hass: HomeAssistant, agent: FakeAgent, protocols: list[str], error: str
) -> None:
    """The version is checked before the code and doesn't use it up."""
    _, code = await _add(hass)
    for _ in range(5):
        assert await _error(agent, code=_wrong(code), protocols=protocols) == (
            400,
            error,
        )
    await agent.pair(code, protocols=["ha-computer-link.v2", PROTOCOL])


@pytest.mark.parametrize("code", ["1", "", "ą" * 8])
async def test_strange_code(hass: HomeAssistant, agent: FakeAgent, code: str) -> None:
    """Anything that isn't the code is a wrong code."""
    assert (await _add(hass))[1]
    assert await _error(agent, code=code) == (403, "invalid_code")


async def test_too_many_attempts(hass: HomeAssistant, agent: FakeAgent) -> None:
    """Each wrong code counts against all the codes, the fifth ends them."""
    first, code = await _add(hass)
    wrong = _wrong(code)
    for _ in range(3):
        assert await _error(agent, code=wrong) == (403, "invalid_code")
    second, other_code = await _add(hass)
    assert wrong != other_code.replace("-", "")
    await _error(agent, code=wrong)
    await _error(agent, code=wrong)

    assert await _error(agent, code=code.replace("-", "")) == (403, "invalid_code")
    result = await _browser(hass, first)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "too_many_attempts"

    # The second one has seen only two.
    await agent.pair(other_code)
    result = await _browser(hass, second)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reason_waits_for_the_browser(
    hass: HomeAssistant, agent: FakeAgent
) -> None:
    """A phone that wakes up later still shows why adding has failed."""
    flow_id, code = await _add(hass)
    for _ in range(5):
        await _error(agent, code=_wrong(code))
    await pass_time(hass, 11)
    result = await _browser(hass, flow_id)
    assert result["reason"] == "too_many_attempts"


async def test_fourth_attempt(hass: HomeAssistant, agent: FakeAgent) -> None:
    """Four wrong codes are allowed."""
    _, code = await _add(hass)
    for _ in range(4):
        await _error(agent, code=_wrong(code))
    await agent.pair(code)


async def test_wrong_code_is_not_a_failed_login(
    hass: HomeAssistant, agent: FakeAgent
) -> None:
    """Home Assistant neither notifies about it nor blocks the computer."""
    await _add(hass)
    with patch("homeassistant.components.http.ban.process_wrong_login") as wrong_login:
        await _error(agent)
        await agent.refused("unknown")
    wrong_login.assert_not_called()


async def test_expired(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A code works for 10 minutes."""
    flow_id, code = await _add(hass)
    await pass_time(hass, 598)
    assert _shown_code(await _browser(hass, flow_id)) == (flow_id, code)

    await pass_time(hass, 601)
    assert await _error(agent, code=code.replace("-", "")) == (403, "invalid_code")
    result = await _browser(hass, flow_id)
    assert result["reason"] == "code_expired"


async def test_add_known_computer(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The entry gets a new key and keeps everything else."""
    await setup(hass, entry)
    websocket = await agent.connect()

    flow_id, code = await _add(hass)
    key = await agent.pair(code, hostname="renamed")
    assert (await websocket.receive(timeout=1)).data == 1001
    assert await agent.refused(KEY) == (401, "invalid_key")
    assert entry.data == {"key_hash": hash_key(key), "mac": MAC}
    assert entry.title == "my-pc"
    await agent.connect(key)

    result = await _browser(hass, flow_id)
    assert result["reason"] == "paired_again"
    assert result["description_placeholders"] == {"name": "my-pc"}
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.state is ConfigEntryState.LOADED


async def test_two_codes_for_one_computer(
    hass: HomeAssistant, agent: FakeAgent
) -> None:
    """Only the last key of a computer that isn't added yet is valid."""
    first, first_code = await _add(hass)
    second, second_code = await _add(hass)
    old_key = await agent.pair(first_code)
    key = await agent.pair(second_code)
    assert await agent.refused(old_key) == (401, "invalid_key")

    with pytest.raises(UnknownFlow):
        await _browser(hass, first)
    await _browser(hass, second)
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.data == {"key_hash": hash_key(key)}


@pytest.mark.parametrize("agent_id", [AGENT_ID, "1" * 64])
@pytest.mark.parametrize("browser", [True, False])
async def test_reconfigure(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    agent_id: str,
    browser: bool,
) -> None:
    """The same or a replaced computer gets a new key at once."""
    await setup(hass, entry)
    websocket = await agent.connect()
    flow_id, code = _shown_code(await entry.start_reconfigure_flow(hass))
    # The old key works until the code is used.
    await agent.status()

    key = await agent.pair(code, agent_id=agent_id)
    assert (await websocket.receive(timeout=1)).data == 1001
    assert entry.unique_id == agent_id
    assert entry.data == {"key_hash": hash_key(key), "mac": MAC}
    await agent.connect(key)

    if browser:
        result = await _browser(hass, flow_id)
        assert result["reason"] == "reconfigure_successful"
    else:
        await hass.async_block_till_done()
        await pass_time(hass, 11)
    assert not hass.config_entries.flow.async_progress()
    assert entry.state is ConfigEntryState.LOADED


async def test_reconfigure_after_a_failed_unload(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The connection that is still open can't delete the new key."""
    await setup(hass, entry)
    websocket = await agent.connect()
    _, code = _shown_code(await entry.start_reconfigure_flow(hass))
    entry.mock_state(hass, ConfigEntryState.FAILED_UNLOAD)

    key = await agent.pair(code)
    await agent.send(type="bye", reason="unpaired")
    assert (await websocket.receive(timeout=1)).data == 1001
    assert entry.data["key_hash"] == hash_key(key)


async def test_reconfigure_another_computer(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    other: MockConfigEntry,
) -> None:
    """A computer with its own entry can't take over another one."""
    _, code = _shown_code(await entry.start_reconfigure_flow(hass))
    for _ in range(5):
        assert await _error(agent, code=code.replace("-", ""), agent_id=OTHER_ID) == (
            409,
            "already_paired",
        )
    assert entry.data["key_hash"] == hash_key(KEY)
    assert other.data == {"key_hash": "other"}
    # Neither used up nor counted as a wrong code.
    await agent.pair(code)


async def test_reconfigure_expired(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The flow ends by itself and the computer stays paired."""
    await setup(hass, entry)
    await entry.start_reconfigure_flow(hass)
    await pass_time(hass, 601)
    await pass_time(hass, 11)
    assert not hass.config_entries.flow.async_progress()
    await agent.connect()


async def test_reconfigure_removed_entry(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Removing the entry ends its Reconfigure."""
    await setup(hass, entry)
    _, code = _shown_code(await entry.start_reconfigure_flow(hass))
    await hass.config_entries.async_remove(entry.entry_id)
    assert not hass.config_entries.flow.async_progress()
    assert await _error(agent, code=code.replace("-", "")) == (403, "invalid_code")
    assert await agent.refused() == (401, "invalid_key")


async def _unpair(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    await setup(hass, entry)
    await agent.connect()
    await agent.bye("unpaired")
    await hass.async_block_till_done()
    assert "key_hash" not in entry.data


async def test_reauth(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The code appears after the form, which comes back when it expires."""
    await _unpair(hass, agent, entry)
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"
    assert len(ir.async_get(hass).issues) == 1

    flow_id = flow["flow_id"]
    configure = hass.config_entries.flow.async_configure
    _, code = _shown_code(await configure(flow_id, {}))

    # Nobody is watching.
    await pass_time(hass, 601)
    await pass_time(hass, 11)
    result = await configure(flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "code_expired"}
    assert result["description_placeholders"] == {"name": "my-pc"}

    _, new_code = _shown_code(await configure(flow_id, {}))
    assert new_code != code
    for _ in range(5):
        await _error(agent, code=_wrong(new_code))
    result = await _browser(hass, flow_id)
    assert result["errors"] == {"base": "too_many_attempts"}

    # The timer of the previous code doesn't disturb the next one.
    _, code = _shown_code(await configure(flow_id, {}))
    await pass_time(hass, 11)
    key = await agent.pair(code)
    result = await _browser(hass, flow_id)
    assert result["reason"] == "reauth_successful"
    assert entry.data == {"key_hash": hash_key(key), "mac": MAC}
    assert not ir.async_get(hass).issues
    await agent.connect(key)


async def test_unpaired_before_the_end_of_reauth(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The form comes back when the new key is already gone."""
    await _unpair(hass, agent, entry)
    [flow] = hass.config_entries.flow.async_progress()
    _, code = _shown_code(
        await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    )
    await agent.connect(await agent.pair(code))
    await agent.bye("unpaired")
    await hass.async_block_till_done()
    await pass_time(hass, 11)

    [flow] = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "reauth_confirm"
    assert len(ir.async_get(hass).issues) == 1


async def test_reauth_ends_when_paired_otherwise(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Pairing through Add integration ends the open request."""
    await _unpair(hass, agent, entry)
    assert _sources(hass) == [SOURCE_REAUTH]
    _, code = await _add(hass)
    await agent.pair(code)
    assert _sources(hass) == [SOURCE_USER]


async def test_reauth_after_restart(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """An entry without a key asks for pairing again after each setup."""
    hass.config_entries.async_update_entry(entry, data={"mac": MAC})
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert _sources(hass) == [SOURCE_REAUTH]


async def test_unpaired_during_reconfigure(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The request for pairing comes when the open Reconfigure ends."""
    await setup(hass, entry)
    await agent.connect()
    flow_id, _ = _shown_code(await entry.start_reconfigure_flow(hass))
    await agent.bye("unpaired")
    await hass.async_block_till_done()
    assert _sources(hass) == ["reconfigure"]

    hass.config_entries.flow.async_abort(flow_id)
    await hass.async_block_till_done()
    assert _sources(hass) == [SOURCE_REAUTH]


async def test_options(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Only valid values are accepted, and the address can be cleared."""
    await setup(hass, entry)

    async def submit(data: dict[str, Any]) -> ConfigFlowResult:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        return await hass.config_entries.options.async_configure(
            result["flow_id"], data
        )

    for address in ("192.0.2.256", "2001:db8::1", "my-pc"):
        result = await submit({"broadcast_address": address})
        assert result["errors"] == {"broadcast_address": "invalid_broadcast_address"}

    coordinator = entry.runtime_data
    await submit({"broadcast_address": "192.0.2.255"})
    assert entry.options == {"broadcast_address": "192.0.2.255", "startup_time": 60}
    await submit({})
    assert entry.options == {"startup_time": 60}

    for seconds in (-1, 601):
        with pytest.raises(InvalidData):
            await submit({"startup_time": seconds})
    for seconds in (0, 600):
        await submit({"startup_time": seconds})
        assert entry.options == {"startup_time": seconds}
    # Changing the options doesn't reload the entry.
    assert entry.runtime_data is coordinator


def test_translations_have_the_same_keys() -> None:
    """Both languages are complete."""

    def keys(value: dict | str) -> dict | None:
        if isinstance(value, str):
            return None
        return {key: keys(item) for key, item in value.items()}

    path = Path(__file__).parent.parent / f"custom_components/{DOMAIN}/translations"
    english, polish = (
        json.loads((path / f"{language}.json").read_text()) for language in ("en", "pl")
    )
    assert keys(english) == keys(polish)
