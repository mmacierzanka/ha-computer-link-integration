"""Tests for pairing and the config flows."""

import asyncio
from collections.abc import AsyncGenerator, Generator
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
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData, UnknownFlow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    AGENT_ID,
    KEY,
    MAC,
    PROTOCOL,
    WINDOWS_ID,
    WINDOWS_KEY,
    FakeAgent,
    pass_time,
    setup,
    stored,
)

OTHER_ID = "0" * 64
NEW_ID = "2" * 64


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


async def _menu(
    hass: HomeAssistant, entry: MockConfigEntry, step: str
) -> ConfigFlowResult:
    """Open Reconfigure and choose from its menu."""
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    return await _configure(hass, result, next_step_id=step)


async def _configure(
    hass: HomeAssistant, result: ConfigFlowResult, **user_input: str
) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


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
    assert result["data"] == {"key_hash": hash_key(key), "hostname": "my-pc"}
    assert result["result"].unique_id == AGENT_ID
    assert key not in str(result["result"].as_dict())

    # The request without an upgrade gets past the key now.
    assert await agent.refused(key) == (400, "websocket_blocked")
    assert await _error(agent, code=code.replace("-", "")) == (403, "invalid_code")
    await agent.connect(key)
    assert hass.states.get("switch.my_pc").state == "on"


@pytest.mark.parametrize(
    ("local_ip", "internal", "external", "expected"),
    [
        ("127.0.0.1", None, None, "http://homeassistant.local:8123"),
        ("192.0.2.1", None, None, "http://192.0.2.1:8123"),
        ("192.0.2.1", "http://ha.example.com", None, "http://ha.example.com"),
        (
            "192.0.2.1",
            "http://ha.example.com:8123",
            "https://ha.example.com",
            "https://ha.example.com",
        ),
        ("192.0.2.1", "https://192.0.2.1:8123", None, "https://192.0.2.1:8123"),
    ],
)
async def test_example_address(
    hass: HomeAssistant,
    agent: FakeAgent,
    local_ip: str,
    internal: str | None,
    external: str | None,
    expected: str,
) -> None:
    """The step shows an address of this Home Assistant, preferably a safe one."""
    hass.config.api.local_ip = local_ip
    hass.config.internal_url = internal
    hass.config.external_url = external
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["description_placeholders"]["example"] == expected


async def test_control_characters_in_the_host_name(
    hass: HomeAssistant, agent: FakeAgent
) -> None:
    """They get neither into the entry nor into its title."""
    flow_id, code = await _add(hass)
    await agent.pair(code, hostname="\x00my\n-\x1b\x7f\x9fpc")
    result = await _browser(hass, flow_id)
    assert result["title"] == "my-pc"
    assert result["data"]["hostname"] == "my-pc"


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
    assert entry.data == {"key_hash": hash_key(key), "hostname": "my-pc"}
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
        {"hostname": "\x00\n\x7f\x9f"},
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


async def test_unfinished_body(hass: HomeAssistant, agent: FakeAgent) -> None:
    """A body that doesn't arrive in time is a malformed request."""
    _, code = await _add(hass)
    finish = asyncio.Event()

    async def body() -> AsyncGenerator[bytes]:
        yield b"{"
        await finish.wait()

    with patch("custom_components.ha_computer_link.views.PAIR_REQUEST_TIMEOUT", 0.1):
        async with asyncio.timeout(5):
            response = await agent.client.post(
                f"/api/{DOMAIN}/pair",
                data=body(),
                headers={"Content-Type": "application/json"},
            )
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "invalid_request"
    finish.set()
    await agent.pair(code)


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


async def test_wrong_codes_are_logged(
    hass: HomeAssistant, agent: FakeAgent, caplog: pytest.LogCaptureFixture
) -> None:
    """The log has the sender, never the code, and can't be flooded."""

    def warnings() -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.name == "custom_components.ha_computer_link.pairing"
        ]

    flow_id, code = await _add(hass)
    wrong = _wrong(code)
    for _ in range(7):
        await _error(agent, code=wrong)
    assert warnings() == ["Wrong pairing code from 127.0.0.1"] * 5
    assert wrong not in caplog.text

    hass.config_entries.flow.async_abort(flow_id)
    await _error(agent, code=wrong)
    assert len(warnings()) == 5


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


@pytest.mark.parametrize("agent_id", [AGENT_ID, WINDOWS_ID])
@pytest.mark.parametrize("disabled", [False, True])
async def test_add_paired_computer(
    hass: HomeAssistant,
    agent: FakeAgent,
    dual_boot: MockConfigEntry,
    agent_id: str,
    disabled: bool,
) -> None:
    """A code for a new computer can't take over a system that has a key."""
    await setup(hass, dual_boot)
    if disabled:
        await hass.config_entries.async_set_disabled_by(
            dual_boot.entry_id, ConfigEntryDisabler.USER
        )
    else:
        await agent.connect()
    before = dict(dual_boot.data)

    flow_id, code = await _add(hass)
    for _ in range(5):
        assert await _error(agent, code=code.replace("-", ""), agent_id=agent_id) == (
            409,
            "already_paired",
        )
    assert dual_boot.data == before
    if not disabled:
        await agent.status()
        assert dual_boot.runtime_data.is_ready

    # Neither used up nor counted as a wrong code.
    await agent.pair(code, agent_id=NEW_ID)
    result = await _browser(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == NEW_ID


async def test_add_removed_system(
    hass: HomeAssistant, agent: FakeAgent, dual_boot: MockConfigEntry
) -> None:
    """A system disconnected on the computer has left the entry and gets its own."""
    await setup(hass, dual_boot)
    await agent.connect(WINDOWS_KEY)
    await agent.bye("unpaired")
    flow_id, code = await _add(hass)
    await agent.pair(code, agent_id=WINDOWS_ID)
    result = await _browser(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _agent_ids(dual_boot) == [AGENT_ID]


async def test_add_disconnected_computer(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The entry without a key gets a new one and keeps everything else."""
    await _unpair(hass, agent, entry)

    flow_id, code = await _add(hass)
    key = await agent.pair(code, hostname="renamed")
    assert stored(entry) == {
        "key_hash": hash_key(key),
        "hostname": "renamed",
        "mac": MAC,
    }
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
    assert stored(entry) == {"key_hash": hash_key(key), "hostname": "my-pc"}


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
    flow_id, code = _shown_code(await _menu(hass, entry, "pair_again"))
    # The old key works until the code is used.
    await agent.status()

    key = await agent.pair(code, agent_id=agent_id)
    assert (await websocket.receive(timeout=1)).data == 1001
    assert entry.unique_id == agent_id
    assert stored(entry) == {"key_hash": hash_key(key), "hostname": "my-pc", "mac": MAC}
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
    _, code = _shown_code(await _menu(hass, entry, "pair_again"))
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
    _, code = _shown_code(await _menu(hass, entry, "pair_again"))
    for _ in range(5):
        assert await _error(agent, code=code.replace("-", ""), agent_id=OTHER_ID) == (
            409,
            "already_paired",
        )
    assert entry.data["key_hash"] == hash_key(KEY)
    assert stored(other) == {"key_hash": "other"}
    # Neither used up nor counted as a wrong code.
    await agent.pair(code)


async def test_reconfigure_expired(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The flow ends by itself and the computer stays paired."""
    await setup(hass, entry)
    await _menu(hass, entry, "pair_again")
    await pass_time(hass, 601)
    await pass_time(hass, 11)
    assert not hass.config_entries.flow.async_progress()
    await agent.connect()


async def test_reconfigure_removed_entry(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """Removing the entry ends its Reconfigure."""
    await setup(hass, entry)
    _, code = _shown_code(await _menu(hass, entry, "pair_again"))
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
    assert stored(entry) == {"key_hash": hash_key(key), "hostname": "my-pc", "mac": MAC}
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
    flow_id, _ = _shown_code(await _menu(hass, entry, "pair_again"))
    await agent.bye("unpaired")
    await hass.async_block_till_done()
    assert _sources(hass) == ["reconfigure"]

    hass.config_entries.flow.async_abort(flow_id)
    await hass.async_block_till_done()
    assert _sources(hass) == [SOURCE_REAUTH]


def _agent_ids(entry: MockConfigEntry) -> list[str]:
    """Return the systems of an entry in their order."""
    return [
        entry.unique_id,
        *(system["agent_id"] for system in entry.data.get("more_systems", [])),
    ]


def _choices(result: ConfigFlowResult) -> dict[str, str]:
    """Return the systems that the form offers."""
    assert result["type"] is FlowResultType.FORM
    [selector] = result["data_schema"].schema.values()
    return {option["value"]: option["label"] for option in selector.config["options"]}


async def test_menu(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """A system can be removed only when there are several."""
    await setup(hass, entry)
    # Only the button_id is written before the computer or the user does something.
    assert stored(entry) == {"key_hash": hash_key(KEY), "mac": MAC}
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["pair_again", "add_system"]
    _, code = _shown_code(await _configure(hass, result, next_step_id="add_system"))
    await agent.pair(code, agent_id=WINDOWS_ID)

    result = await entry.start_reconfigure_flow(hass)
    assert result["menu_options"] == ["pair_again", "add_system", "remove_system"]


@pytest.mark.parametrize(
    ("step", "chosen", "agent_id", "expected"),
    [
        ("pair_again", AGENT_ID, AGENT_ID, [AGENT_ID, WINDOWS_ID]),
        ("pair_again", WINDOWS_ID, WINDOWS_ID, [AGENT_ID, WINDOWS_ID]),
        ("pair_again", AGENT_ID, NEW_ID, [NEW_ID, WINDOWS_ID]),
        ("pair_again", WINDOWS_ID, NEW_ID, [AGENT_ID, NEW_ID]),
        ("pair_again", AGENT_ID, WINDOWS_ID, [AGENT_ID, WINDOWS_ID]),
        ("pair_again", WINDOWS_ID, AGENT_ID, [AGENT_ID, WINDOWS_ID]),
        ("add_system", None, NEW_ID, [AGENT_ID, WINDOWS_ID, NEW_ID]),
        ("add_system", None, AGENT_ID, [AGENT_ID, WINDOWS_ID]),
        ("add_system", None, WINDOWS_ID, [AGENT_ID, WINDOWS_ID]),
    ],
)
@pytest.mark.parametrize("connected", [KEY, WINDOWS_KEY])
async def test_pairing_table(
    hass: HomeAssistant,
    agent: FakeAgent,
    dual_boot: MockConfigEntry,
    step: str,
    chosen: str | None,
    agent_id: str,
    expected: list[str],
    connected: str,
) -> None:
    """One system gets the key, the others keep theirs and their connection."""
    await setup(hass, dual_boot)
    registry = er.async_get(hass)

    def entities() -> dict[str, str]:
        entries = er.async_entries_for_config_entry(registry, dual_boot.entry_id)
        return {entity.unique_id: entity.entity_id for entity in entries}

    before = entities()
    coordinator = dual_boot.runtime_data
    websocket = await agent.connect(connected)

    result = await _menu(hass, dual_boot, step)
    if chosen:
        assert list(_choices(result)) == [AGENT_ID, WINDOWS_ID]
        result = await _configure(hass, result, system=chosen)
    flow_id, code = _shown_code(result)
    key = await agent.pair(code, agent_id=agent_id, hostname="paired")

    assert _agent_ids(dual_boot) == expected
    valid = {key}
    for old_id, old_key in ((AGENT_ID, KEY), (WINDOWS_ID, WINDOWS_KEY)):
        if old_id in expected and old_id != agent_id:
            valid.add(old_key)
    for each in (key, KEY, WINDOWS_KEY):
        assert await agent.refused(each) == (
            (400, "websocket_blocked") if each in valid else (401, "invalid_key")
        )
    if connected in valid:
        await agent.status()
        assert not websocket.closed
        assert coordinator.is_ready
    else:
        assert (await websocket.receive(timeout=1)).data == 1001
    await agent.connect(key)
    assert coordinator.is_ready

    result = await _browser(hass, flow_id)
    assert result["reason"] == "reconfigure_successful"
    assert hass.config_entries.async_entries(DOMAIN) == [dual_boot]
    assert dual_boot.runtime_data is coordinator
    assert dual_boot.title == "my-pc"
    assert dual_boot.data["mac"] == MAC
    # A new system has no button until its operating system is known.
    assert entities() == before


@pytest.mark.parametrize("step", ["pair_again", "add_system", "reauth"])
@pytest.mark.parametrize("agent_id", [AGENT_ID, WINDOWS_ID])
@pytest.mark.parametrize("disabled", [False, True])
async def test_system_of_another_entry(
    hass: HomeAssistant,
    agent: FakeAgent,
    dual_boot: MockConfigEntry,
    other: MockConfigEntry,
    step: str,
    agent_id: str,
    disabled: bool,
) -> None:
    """No system can be in two entries, also when one of them is disabled."""
    if step == "reauth":
        hass.config_entries.async_update_entry(other, data={})
    await setup(hass, other)
    if disabled:
        await hass.config_entries.async_set_disabled_by(
            dual_boot.entry_id, ConfigEntryDisabler.USER
        )
    if step == "reauth":
        [flow] = hass.config_entries.flow.async_progress()
        result = await _configure(hass, flow)
    else:
        result = await _menu(hass, other, step)
    _, code = _shown_code(result)
    before = (dict(dual_boot.data), dict(other.data))
    assert await _error(agent, code=code.replace("-", ""), agent_id=agent_id) == (
        409,
        "already_paired",
    )
    assert (dual_boot.data, other.data) == before
    await agent.pair(code, agent_id=NEW_ID)
    assert _agent_ids(other) == (
        [OTHER_ID, NEW_ID] if step == "add_system" else [NEW_ID]
    )


async def test_chosen_system_removed_meanwhile(
    hass: HomeAssistant, agent: FakeAgent, dual_boot: MockConfigEntry
) -> None:
    """The code adds a system instead of replacing the one that is left."""
    await setup(hass, dual_boot)
    result = await _menu(hass, dual_boot, "pair_again")
    _, code = _shown_code(await _configure(hass, result, system=AGENT_ID))
    await agent.connect()
    await agent.bye("unpaired")
    assert _agent_ids(dual_boot) == [WINDOWS_ID]
    await agent.pair(code, agent_id=NEW_ID)
    assert _agent_ids(dual_boot) == [WINDOWS_ID, NEW_ID]


@pytest.mark.parametrize("step", ["pair_again", "add_system"])
@pytest.mark.parametrize("agent_id", [AGENT_ID, NEW_ID])
async def test_no_key_left_meanwhile(
    hass: HomeAssistant,
    agent: FakeAgent,
    entry: MockConfigEntry,
    step: str,
    agent_id: str,
) -> None:
    """The code works like the one from reauthentication."""
    await setup(hass, entry)
    flow_id, code = _shown_code(await _menu(hass, entry, step))
    await agent.connect()
    await agent.bye("unpaired")
    key = await agent.pair(code, agent_id=agent_id)
    assert entry.unique_id == agent_id
    assert stored(entry) == {
        "key_hash": hash_key(key),
        "hostname": "my-pc",
        "mac": MAC,
    }
    await _browser(hass, flow_id)
    assert not hass.config_entries.flow.async_progress()


async def test_no_menu_without_a_key(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """The code replaces the system, also if it was paired again meanwhile."""
    hass.config_entries.async_update_entry(entry, data={"mac": MAC})
    await setup(hass, entry)
    _, code = _shown_code(await entry.start_reconfigure_flow(hass))
    _, other_code = await _add(hass)
    await agent.pair(other_code)
    await agent.pair(code, agent_id=NEW_ID)
    assert _agent_ids(entry) == [NEW_ID]


async def test_added_to_an_entry_before_the_last_step(
    hass: HomeAssistant, agent: FakeAgent, entry: MockConfigEntry
) -> None:
    """A system that waits for its own entry doesn't get it any more."""
    await setup(hass, entry)
    flow_id, code = await _add(hass)
    old_key = await agent.pair(code, agent_id=NEW_ID)
    assert await agent.refused(old_key) == (503, "not_ready")
    _, code = _shown_code(await _menu(hass, entry, "add_system"))
    await agent.pair(code, agent_id=NEW_ID)

    assert await agent.refused(old_key) == (401, "invalid_key")
    with pytest.raises(UnknownFlow):
        await _browser(hass, flow_id)
    await pass_time(hass, 11)
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert _agent_ids(entry) == [AGENT_ID, NEW_ID]


async def test_system_names(hass: HomeAssistant, dual_boot: MockConfigEntry) -> None:
    """What isn't known is left out, and equal names get a number."""
    systems = [
        {},
        {"hostname": "laptop"},
        {"hostname": "my-pc", "os": "Windows"},
        {"hostname": "my-pc", "os": "Windows"},
        {"hostname": "my-pc", "os": "Windows"},
    ]
    more = [
        {"agent_id": str(number), "key_hash": str(number), **system}
        for number, system in enumerate(systems)
    ]
    data = {"key_hash": hash_key(KEY), "more_systems": more}
    hass.config_entries.async_update_entry(dual_boot, title="Desk", data=data)
    await setup(hass, dual_boot)
    assert list(_choices(await _menu(hass, dual_boot, "remove_system")).values()) == [
        "Desk",
        "Desk 2",
        "laptop",
        "my-pc (Windows)",
        "my-pc (Windows) 2",
        "my-pc (Windows) 3",
    ]


@pytest.mark.parametrize("connected", [None, KEY, WINDOWS_KEY])
@pytest.mark.parametrize("removed", [AGENT_ID, WINDOWS_ID])
async def test_remove_system(
    hass: HomeAssistant,
    agent: FakeAgent,
    dual_boot: MockConfigEntry,
    removed: str,
    connected: str | None,
) -> None:
    """The other system and everything else in the entry stay."""
    await setup(hass, dual_boot)
    coordinator = dual_boot.runtime_data
    if connected:
        system = "Windows" if connected == WINDOWS_KEY else "Debian GNU/Linux"
        websocket = await agent.connect(connected, os=system)
    result = await _menu(hass, dual_boot, "remove_system")
    assert _choices(result) == {
        AGENT_ID: "my-pc (Debian GNU/Linux)",
        WINDOWS_ID: "my-pc (Windows)",
    }
    result = await _configure(hass, result, system=removed)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "system_removed"

    left, key, system, old_key = (
        (WINDOWS_ID, WINDOWS_KEY, "Windows", KEY)
        if removed == AGENT_ID
        else (AGENT_ID, KEY, "Debian GNU/Linux", WINDOWS_KEY)
    )
    assert dual_boot.unique_id == left
    assert stored(dual_boot) == {
        "key_hash": hash_key(key),
        "hostname": "my-pc",
        "os": system,
        "mac": MAC,
    }
    assert await agent.refused(old_key) == (401, "invalid_key")
    if connected == old_key:
        assert (await websocket.receive(timeout=1)).data == 1001
    elif connected:
        await agent.status()
        assert coordinator.is_ready
    await agent.connect(key)
    assert dual_boot.runtime_data is coordinator
    assert not hass.config_entries.flow.async_progress()


async def test_remove_last_system(
    hass: HomeAssistant, agent: FakeAgent, dual_boot: MockConfigEntry
) -> None:
    """The last system stays, one that is already gone counts as removed."""
    await setup(hass, dual_boot)
    last = await _menu(hass, dual_boot, "remove_system")
    gone = await _menu(hass, dual_boot, "remove_system")
    menu = await dual_boot.start_reconfigure_flow(hass)
    await agent.connect(WINDOWS_KEY)
    await agent.bye("unpaired")
    data = dict(dual_boot.data)

    result = await _configure(hass, gone, system=WINDOWS_ID)
    assert result["reason"] == "system_removed"
    result = await _configure(hass, last, system=AGENT_ID)
    assert result["errors"] == {"base": "last_system"}
    assert list(_choices(result)) == [AGENT_ID]
    result = await _configure(hass, menu, next_step_id="remove_system")
    assert result["menu_options"] == ["pair_again", "add_system"]
    assert dual_boot.data == data

    # Unpaired while the form was open.
    await agent.connect()
    await agent.bye("unpaired")
    result = await _configure(hass, last, system=AGENT_ID)
    assert result["reason"] == "system_removed"
    hass.config_entries.flow.async_abort(menu["flow_id"])
    await hass.async_block_till_done()
    assert _sources(hass) == [SOURCE_REAUTH]
    assert dual_boot.unique_id == AGENT_ID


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
