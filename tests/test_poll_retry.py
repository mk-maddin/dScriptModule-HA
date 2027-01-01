"""State polls which are not answered by the board: keep the known state and retry in the background."""
import asyncio
import logging

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_component import async_update_entity

from custom_components.dscriptmodule import entities

from .test_init import allow_board_ip, board_entity, light_entity_ids, setup_entry, wait_for

pytestmark = pytest.mark.usefixtures("socket_enabled")
HEARTBEAT = bytes([0, 0, 255])
GETTERS = {"light": 0x51, "cover": 0x52, "switch": 0x53, "sensor_motion": 0x54}
SET_COMMANDS = {0x31, 0x32, 0x40, 0x41, 0x42}


@pytest.fixture(autouse=True)
def retry_delays(monkeypatch):
    """Short delays - raising=False lets the tests run (and fail) without the retry feature, too."""
    def set_delays(*delays):
        monkeypatch.setattr(entities, "POLL_RETRY_DELAYS", delays, raising=False)
    set_delays(0.2, 0.2, 0.2)
    return set_delays


@pytest.fixture
async def setup(hass: HomeAssistant, fake_board):
    """Board with entities which were not polled yet and a board which does not answer state requests."""
    entry, port = await setup_entry(hass)
    fake_board.silent = set(GETTERS.values()) | {0x55}
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: len(light_entity_ids(hass)) == 2)
    await hass.async_block_till_done()
    yield entry, port
    if entry.entry_id in hass.data["dscriptmodule"]:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert retry_tasks() == []
    assert not [r for r in fake_board.requests if r[0] in SET_COMMANDS], "polling must never switch anything"


def retry_tasks():
    return [t for t in asyncio.all_tasks() if t.get_name().startswith("dscriptmodule_poll_retry_") and not t.done()]


def count(fake_board, command):
    return len([r for r in fake_board.requests if r[0] == command])


def warnings(caplog):
    return [r for r in caplog.records if r.name == entities.__name__ and r.levelno >= logging.WARNING]


async def exhaust(caplog):
    assert await wait_for(lambda: len(warnings(caplog)) == 1)
    assert await wait_for(lambda: not retry_tasks())


@pytest.mark.parametrize("entity_type", GETTERS)
async def test_later_retry_returns_the_state(hass: HomeAssistant, fake_board, setup, caplog, entity_type) -> None:
    entity = board_entity(hass, setup[0], entity_type)
    await entity.async_local_poll()
    assert entity._state == STATE_UNKNOWN
    assert entity.should_poll is True
    fake_board.silent = set()
    assert await wait_for(lambda: entity._state != STATE_UNKNOWN, 5)
    assert entity._state == ("open" if entity_type == "cover" else STATE_OFF)
    assert hass.states.get(entity.entity_id).state == entity._state
    assert await wait_for(lambda: not retry_tasks())
    assert warnings(caplog) == []


@pytest.mark.parametrize("entity_type", GETTERS)
async def test_known_state_is_kept_and_refreshed(hass: HomeAssistant, fake_board, setup, entity_type) -> None:
    entity = board_entity(hass, setup[0], entity_type)
    fake_board.silent = set()
    await entity.async_local_poll()
    known = entity._state
    assert known not in (None, STATE_UNKNOWN)
    fake_board.silent = {GETTERS[entity_type]}
    await entity.async_local_poll()
    assert entity._state == known
    assert hass.states.get(entity.entity_id).state == known
    assert len(retry_tasks()) == 1
    requests = count(fake_board, GETTERS[entity_type])
    fake_board.silent = set()
    assert await wait_for(lambda: not retry_tasks(), 5)
    assert count(fake_board, GETTERS[entity_type]) > requests


async def test_update_entity_works_after_a_failed_poll(hass: HomeAssistant, fake_board, setup, retry_delays) -> None:
    retry_delays(60)
    light = light_entity_ids(hass)[0]
    await async_update_entity(hass, light)
    assert len(retry_tasks()) == 1
    fake_board.silent = set()
    await async_update_entity(hass, light)
    assert hass.states.get(light).state == STATE_OFF
    await asyncio.sleep(0)
    assert retry_tasks() == [], "a successful poll ends the retry"


async def test_push_wins_over_pending_retry(hass: HomeAssistant, fake_board, setup, retry_delays) -> None:
    retry_delays(0.5, 0.5)
    entry, port = setup
    light = board_entity(hass, entry, "light")
    await light.async_local_poll()
    fake_board.silent = set()  # a poll would return "off"
    requests = count(fake_board, 0x51)
    await fake_board.trigger(port, bytes([0x51, 1, 1]))
    assert await wait_for(lambda: light._state == STATE_ON, 5)
    await asyncio.sleep(1.2)
    assert hass.states.get(light.entity_id).state == STATE_ON
    assert count(fake_board, 0x51) == requests
    assert retry_tasks() == []


async def test_push_wins_over_running_retry_request(hass: HomeAssistant, fake_board, setup, monkeypatch) -> None:
    """The retry already waits for the answer of the board when the push arrives."""
    light = board_entity(hass, setup[0], "light")
    await light.async_local_poll()
    started, answer = asyncio.Event(), asyncio.Event()

    async def slow_get_light(identifier):
        started.set()
        await answer.wait()
        return STATE_OFF

    monkeypatch.setattr(light._board, "async_GetLight", slow_get_light)
    await asyncio.wait_for(started.wait(), 5)
    await light.async_local_push(STATE_ON)
    answer.set()
    await asyncio.sleep(0.1)
    assert light._state == STATE_ON
    assert retry_tasks() == []


async def test_all_retries_fail(hass: HomeAssistant, fake_board, setup, caplog) -> None:
    light = board_entity(hass, setup[0], "light")
    await asyncio.gather(*[light.async_local_poll() for _ in range(3)])
    assert len(retry_tasks()) == 1, "one pending retry per entity"
    await exhaust(caplog)
    assert hass.states.get(light.entity_id).state == STATE_UNKNOWN
    assert light.should_poll is True

    await async_update_entity(hass, light.entity_id)  # the regular poll of Home Assistant goes on
    assert retry_tasks() == []
    assert len(warnings(caplog)) == 1

    fake_board.silent = set()
    await async_update_entity(hass, light.entity_id)
    assert hass.states.get(light.entity_id).state == STATE_OFF
    fake_board.silent = {0x51}
    await light.async_local_poll()  # a new problem is retried again
    assert len(retry_tasks()) == 1


async def test_unload_while_a_retry_is_pending(hass: HomeAssistant, fake_board, setup, retry_delays, caplog) -> None:
    retry_delays(60)
    entry, port = setup
    light = board_entity(hass, entry, "light")
    await light.async_local_poll()
    assert len(retry_tasks()) == 1
    caplog.clear()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert retry_tasks() == []
    light._process_poll_result(None)  # answer to a poll which was still running during the unload
    assert retry_tasks() == []
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_no_retry_while_board_is_unavailable(hass: HomeAssistant, fake_board, setup, caplog) -> None:
    light = board_entity(hass, setup[0], "light")
    await light.async_local_poll()
    assert len(retry_tasks()) == 1
    light._board.available = False
    requests = count(fake_board, 0x51)
    assert await wait_for(lambda: not retry_tasks(), 5)
    await light.async_local_poll()
    assert retry_tasks() == []
    assert count(fake_board, 0x51) == requests + 2, "only the explicit poll (the library sends it twice)"
    assert warnings(caplog) == []


async def test_failed_poll_after_recovery_is_retried(hass: HomeAssistant, fake_board, setup, caplog) -> None:
    """The known state may be outdated after an outage - it is shown, but read again."""
    light = board_entity(hass, setup[0], "light")
    await light.async_local_poll()
    await exhaust(caplog)
    await light.async_local_push(STATE_OFF)
    light._board.available = False
    light.async_write_ha_state()
    assert hass.states.get(light.entity_id).state == STATE_UNAVAILABLE
    fake_board.lights[1] = 1  # switched during the outage
    light._board.available = True
    await light.async_board_recovered()
    assert hass.states.get(light.entity_id).state == STATE_OFF
    fake_board.silent = set()
    assert await wait_for(lambda: hass.states.get(light.entity_id).state == STATE_ON, 5)


async def test_no_retry_without_custom_firmware(hass: HomeAssistant, fake_board, setup, caplog) -> None:
    """The library getters always return None for these boards."""
    switch = board_entity(hass, setup[0], "switch")
    switch._board._CustomFirmeware = False
    for _ in range(3):
        await switch.async_local_poll()
    assert retry_tasks() == []
    assert switch._state == STATE_UNKNOWN
    assert warnings(caplog) == []


async def test_buttons_are_not_retried(hass: HomeAssistant, fake_board, setup) -> None:
    """Reading a button resets the click counter of the firmware."""
    button = board_entity(hass, setup[0], "sensor_button")
    requests = count(fake_board, 0x55)
    await button.async_local_poll()
    assert retry_tasks() == []
    await asyncio.sleep(0.5)
    assert count(fake_board, 0x55) == requests + 2  # one poll - the library sends it twice
