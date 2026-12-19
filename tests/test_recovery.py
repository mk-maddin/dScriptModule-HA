"""Boards which do not answer directly after their heartbeat, and the persistent board cache."""
import asyncio
import json

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from custom_components.dscriptmodule import utils
from custom_components.dscriptmodule.cache import save_known_board
from custom_components.dscriptmodule.const import CONF_ADD_ENTITIES, DOMAIN

from .conftest import BOARD_IP, BOARD_IP_NEW, FakeBoard
from .test_init import MAC, allow_board_ip, board_entity, light_entity_ids, setup_entry, wait_for

pytestmark = pytest.mark.usefixtures("socket_enabled")
HEARTBEAT = bytes([0, 0, 255])


@pytest.fixture(autouse=True)
def short_retries(monkeypatch):
    monkeypatch.setattr("custom_components.dscriptmodule.server.HEARTBEAT_RETRY_DELAYS", (0.2, 0.2, 0.2))


async def setup_board(hass, fake_board):
    entry, port = await setup_entry(hass)
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: len(light_entity_ids(hass)) == 2)
    await hass.async_block_till_done()
    light = light_entity_ids(hass)[0]
    await fake_board.trigger(port, bytes([81, 1, 0]))  # known state - from now on the light is not polled anymore
    assert await wait_for(lambda: hass.states.get(light).state == STATE_OFF)
    await contact_done(hass, entry)
    return entry, port, light


def server(hass, entry):
    return hass.data[DOMAIN][entry.entry_id]["server"]["pyobj"]


async def contact_done(hass, entry):
    assert await wait_for(lambda: not server(hass, entry)._contacting)
    await hass.async_block_till_done()


async def unload(hass, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("silent", [{0x30}, {0x50}, {0x30, 0x50}])
async def test_new_board_answers_after_its_heartbeat(hass: HomeAssistant, fake_board, silent) -> None:
    """One heartbeat is enough, even if GetStatus and / or GetConfig are not answered at first."""
    entry, port = await setup_entry(hass)
    fake_board.silent = set(silent)
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: any(r[0] in silent for r in fake_board.requests))
    assert hass.data[DOMAIN][entry.entry_id]["devices"] == {}  # never registered without its MAC
    fake_board.silent = set()
    assert await wait_for(lambda: len(light_entity_ids(hass)) == 2)
    await contact_done(hass, entry)
    assert list(hass.data[DOMAIN][entry.entry_id]["devices"]) == [MAC]
    await unload(hass, entry)


async def test_known_board_recovers_without_second_heartbeat(hass: HomeAssistant, fake_board) -> None:
    entry, port, light = await setup_board(hass, fake_board)
    board = hass.data[DOMAIN][entry.entry_id]["devices"][MAC]["pyobj"]
    fake_board.silent = {0x30}
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: board.available is False)
    fake_board.lights[1] = 1  # changed while the board was not reachable
    fake_board.silent = set()
    assert await wait_for(lambda: hass.states.get(light).state == STATE_ON)
    await contact_done(hass, entry)
    assert board.available is True
    await unload(hass, entry)


async def test_entities_leave_unavailable_with_a_later_heartbeat(hass: HomeAssistant, fake_board) -> None:
    entry, port, light = await setup_board(hass, fake_board)
    button = board_entity(hass, entry, "sensor_button").entity_id
    fake_board.silent = {0x30}
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: hass.states.get(light).state == STATE_UNAVAILABLE)  # all retries failed
    await contact_done(hass, entry)
    assert hass.states.get(button).state == STATE_UNAVAILABLE

    fake_board.silent = set()
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: hass.states.get(light).state == STATE_OFF)
    await contact_done(hass, entry)
    assert hass.states.get(button).state == "0"
    await unload(hass, entry)


async def test_board_sensor_poll_recovers_entities(hass: HomeAssistant, fake_board, aioclient_mock) -> None:
    aioclient_mock.get("http://" + BOARD_IP + "/status.htm", text="app=3.9\ntemperature=1\nvoltage=1\ninstr_per_sec=1\ninstr_per_sec_max=1\n")
    entry, port, light = await setup_board(hass, fake_board)
    fake_board.silent = {0x30}
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: hass.states.get(light).state == STATE_UNAVAILABLE)
    await contact_done(hass, entry)
    fake_board.silent = set()
    await board_entity(hass, entry, "sensor_board").async_local_poll()
    assert hass.states.get(light).state == STATE_OFF
    await unload(hass, entry)


async def test_heartbeat_adds_missing_entities(hass: HomeAssistant, fake_board) -> None:
    """A board registered without entities must not stay like this until the next restart."""
    entry, port = await setup_entry(hass)
    callbacks = hass.data[DOMAIN][entry.entry_id].pop(CONF_ADD_ENTITIES)
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: MAC in hass.data[DOMAIN][entry.entry_id]["devices"])
    await contact_done(hass, entry)
    assert light_entity_ids(hass) == []
    hass.data[DOMAIN][entry.entry_id][CONF_ADD_ENTITIES] = callbacks
    await fake_board.trigger(port, HEARTBEAT)
    assert await wait_for(lambda: len(light_entity_ids(hass)) == 2)
    await contact_done(hass, entry)
    await unload(hass, entry)


async def test_server_starts_after_the_platforms(hass: HomeAssistant, monkeypatch) -> None:
    from custom_components.dscriptmodule.server import dScriptBuiltInServer
    original, ready = dScriptBuiltInServer.async_dSServerStart, []

    async def start(self, event):
        ready.append(set(hass.data[DOMAIN][self._entry_id].get(CONF_ADD_ENTITIES, {})))
        return await original(self, event)

    monkeypatch.setattr(dScriptBuiltInServer, "async_dSServerStart", start)
    entry, port = await setup_entry(hass)
    assert {"light", "switch", "cover", "sensor_board", "sensor_button"} <= ready[0]
    await unload(hass, entry)


@pytest.mark.parametrize("found_by_mac", [False, True])
async def test_new_ip_is_written_to_the_cache_and_used_after_reload(hass: HomeAssistant, fake_board, cache_file, monkeypatch, found_by_mac) -> None:
    cache_file.write_text(json.dumps({DOMAIN: {
        MAC: {"friendly_name": "dS-custom", "ip_address": BOARD_IP, "note": "keep"},
        "aa:bb:cc:dd:ee:ff": {"friendly_name": "dS-test", "enabled": "False", "ip_address_bkp": "1.2.3.4"}}}))
    entry, port, light = await setup_board(hass, fake_board)
    if found_by_mac:
        monkeypatch.setattr(utils, "get_mac_address_from_ip", lambda ip: MAC)
    await fake_board.stop()
    moved = await FakeBoard(BOARD_IP_NEW).start()
    try:
        await moved.trigger(port, HEARTBEAT)
        cached = lambda: json.loads(cache_file.read_text())[DOMAIN]
        assert await wait_for(lambda: cached()[MAC]["ip_address"] == BOARD_IP_NEW)
        await contact_done(hass, entry)
        assert cached() == {
            MAC: {"friendly_name": "dS-custom", "ip_address": BOARD_IP_NEW, "note": "keep"},
            "aa:bb:cc:dd:ee:ff": {"friendly_name": "dS-test", "enabled": "False", "ip_address_bkp": "1.2.3.4"}}

        assert await hass.config_entries.async_reload(entry.entry_id)  # no heartbeat - contacted at the cached address
        assert await wait_for(lambda: MAC in hass.data[DOMAIN][entry.entry_id]["devices"])
        assert hass.data[DOMAIN][entry.entry_id]["devices"][MAC]["pyobj"].IP == BOARD_IP_NEW
        await asyncio.sleep(0.5)
        await unload(hass, entry)
    finally:
        await moved.stop()
        await fake_board.start()


def test_save_known_board(tmp_path) -> None:
    path = tmp_path / "cache.json"
    assert save_known_board(str(path), MAC, BOARD_IP, BOARD_IP) is True  # an unresolved hostname is not a name
    assert json.loads(path.read_text()) == {DOMAIN: {MAC: {"ip_address": BOARD_IP}}}
    assert save_known_board(str(path), MAC, BOARD_IP, "dS-x") is True
    assert save_known_board(str(path), MAC, BOARD_IP, "dS-other") is False  # unchanged - not written again
    assert json.loads(path.read_text())[DOMAIN][MAC]["friendly_name"] == "dS-x"
    path.write_text("{ broken")
    with pytest.raises(ValueError):
        save_known_board(str(path), MAC, BOARD_IP, "dS-x")
    assert path.read_text() == "{ broken"
    assert [p.name for p in tmp_path.iterdir()] == ["cache.json"]
