"""Persistent cache of known boards (MAC -> friendly name / IP address)."""

from __future__ import annotations
from typing import Final
import ipaddress
import json
import logging
import os
import threading

from homeassistant.core import HomeAssistant
from homeassistant.const import (
    CONF_FRIENDLY_NAME,
    CONF_IP_ADDRESS,
)

from .const import (
    DOMAIN,
    KNOWN_DATA_FILE,
)

_LOGGER: Final = logging.getLogger(__name__)
_FILE_LOCK = threading.Lock() # boards are set up in parallel - never read-modify-write the file at the same time


def _is_ip_address(name) -> bool:
    """Return True if the name is only an IP address (board hostname could not be resolved)"""
    try:
        ipaddress.ip_address(str(name))
        return True
    except ValueError:
        return False


def save_known_board(path: str, mac: str, ip_address: str, friendly_name: str | None) -> bool:
    """Write the current address of one board to the cache file - blocking, returns True if the file was changed.

    The file is read again before every change and only this board is touched, so manual changes
    (enabled, renamed boards, additional keys) are kept. An unreadable file raises and is never overwritten.
    """
    with _FILE_LOCK:
        data = {}
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as j:
                data = json.load(j)
        board = data.setdefault(DOMAIN, {}).setdefault(mac, {})
        before = dict(board)
        board[CONF_IP_ADDRESS] = ip_address
        if CONF_FRIENDLY_NAME not in board and friendly_name and not _is_ip_address(friendly_name):
            board[CONF_FRIENDLY_NAME] = friendly_name
        if board == before:
            return False
        tmp = path + ".tmp"
        with open(tmp, mode="w", encoding="utf-8") as j:
            json.dump(data, j, indent=2, ensure_ascii=False)
            j.flush()
            os.fsync(j.fileno())
        os.replace(tmp, path) # atomic - a crash never leaves a half written cache
        return True


async def async_save_known_board(hass: HomeAssistant, mac: str, ip_address: str, friendly_name: str | None = None) -> None:
    """Async: remember the current address of a board for the next start"""
    try:
        if await hass.async_add_executor_job(save_known_board, KNOWN_DATA_FILE, mac, ip_address, friendly_name):
            _LOGGER.info("%s - async_save_known_board: cache updated: %s -> %s", ip_address, mac, ip_address)
    except Exception as e:
        _LOGGER.warning("%s - async_save_known_board: could not update %s: %s (%s.%s)", ip_address, KNOWN_DATA_FILE, str(e), e.__class__.__module__, type(e).__name__)
