"""Support for dScriptModule sensor_board devices."""

from __future__ import annotations
from typing import Final
import logging
import asyncio
import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
from homeassistant.const import (
    ATTR_MODEL,
    ATTR_DEVICE_ID,
    ATTR_SW_VERSION,
    CONF_UNIQUE_ID,    
    STATE_UNKNOWN,
)

from .entities import (
    dScriptPlatformEntity,
    create_entity_id,
)
from .const import(
    CATTR_FW_VERSION,
    CATTR_IP_ADDRESS,
    CATTR_PROTOCOL,
    CATTR_SW_TYPE,
    DOMAIN,
    SIGNAL_BOARD_STATUS,
)

from .utils import(
    async_dScript_RefreshBoardEntities,
    async_dScript_setup_entry,
)


_LOGGER: Final = logging.getLogger(__name__)
PLATFORM = 'sensor'


def _error_text(e: Exception) -> str:
    """Short text of an exception for the outage log, e.g. 'ClientConnectorError: ... [Errno 113] ...'."""
    return type(e).__name__ + ": " + (str(e) or repr(e))


def _format_duration(seconds: float) -> str:
    """Duration as text, e.g. '1h 05m 12s'."""
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"

#async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
#    """Async: Set up the sensor_board platform."""
#    await async_dScript_setup_entry(hass=hass, entry=entry, async_add_entities=async_add_entities, dSEntityTypes=[PLATFORM])


class dScriptBoardSensor(dScriptPlatformEntity):
    """The class for dScriptModule sensor_boards."""
    
    _icon = 'mdi:developer-board'
    _platform = PLATFORM
    _NoGetUpdateCounter = 999
    _StatusPageRetryCounter = 0
    _StatusPageRetryPolls = 20 #polls until status.htm is tried again on a board without it (firmware update)

    def _init_platform_specific(self, **kwargs):
        """Platform specific init actions"""
        _LOGGER.debug("%s - %s %s%s: _init_platform_specific", self._entry_id, self._board.name, self._dSEntityType, self._identifier)
        # outage tracking: logged once at the start and once at the end of every outage
        self._OutageStart = None        # datetime of the first failed poll of the running outage
        self._OutageStates = []         # distinct poll results during the running outage, e.g. ['408', '113']
        self._OutageFirstError = None   # error text of the first failed poll
        self._OutageCount = 0           # outages since Home Assistant start
        self._LastOutage = None         # dict with start, end, duration and states of the last finished outage

    def _track_outage(self, state, error: str | None) -> None:
        """Log start and end of an outage (any poll result other than 200) with time and duration."""
        now = dt_util.now()
        if state == 200:
            if self._OutageStart is None:
                return
            duration = (now - self._OutageStart).total_seconds()
            self._LastOutage = {
                "start": self._OutageStart.isoformat(timespec='seconds'),
                "end": now.isoformat(timespec='seconds'),
                "duration_s": int(duration),
                "states": "/".join(self._OutageStates),
            }
            _LOGGER.warning("%s (%s): reachable again after %s - offline since %s, poll results %s, first error: %s",
                self._board.friendlyname, self._board.IP, _format_duration(duration),
                self._OutageStart.isoformat(timespec='seconds'), "/".join(self._OutageStates), self._OutageFirstError)
            self._OutageStart = None
            self._OutageStates = []
            self._OutageFirstError = None
            return
        if self._OutageStart is None:
            self._OutageStart = now
            self._OutageStates = [str(state)]
            self._OutageFirstError = error
            self._OutageCount += 1
            _LOGGER.warning("%s (%s): not reachable since %s - poll result %s: %s (outage %s since Home Assistant start)",
                self._board.friendlyname, self._board.IP, now.isoformat(timespec='seconds'), state, error, self._OutageCount)
        elif str(state) not in self._OutageStates:
            self._OutageStates.append(str(state))
            _LOGGER.warning("%s (%s): still not reachable after %s - poll result changed to %s: %s",
                self._board.friendlyname, self._board.IP, _format_duration((now - self._OutageStart).total_seconds()), state, error)

    # the URLs are built from the current IP - it is updated when a known board shows up with a new IP (DHCP)
    @property
    def _onlineurl(self) -> str:
        return "http://" + str(self._board.IP) + "/index.htm"

    @property
    def _statusurl(self) -> str:
        return "http://" + str(self._board.IP) + "/status.htm"

    @property
    def _configurl(self) -> str:
        return "http://" + str(self._board.IP) + "/_config.htm"

#    def _state_post_process(self, state):
#        """Platform specific state post processing"""
#        return state

    @property
    def extra_state_attributes(self):
        """Return the state attributes of the sensor."""
        return {
            ATTR_MODEL: self._board._ModuleID,
            ATTR_DEVICE_ID: self._board.MACAddress,
            ATTR_SW_VERSION: str(self._board._ApplicationFirmwareMajor) + "." + str(self._board._ApplicationFirmwareMinor), # read live - changes after a firmware update
            CATTR_FW_VERSION: str(self._board._SystemFirmwareMajor) + "." + str(self._board._SystemFirmwareMinor),
            CATTR_IP_ADDRESS: self._board.IP,
            CATTR_SW_TYPE: self._board._CustomFirmeware,
            CATTR_PROTOCOL: self._board._Protocol,
            "offline_since": self._OutageStart.isoformat(timespec='seconds') if self._OutageStart else None,
            "outage_count": self._OutageCount,
            "last_outage": self._LastOutage,
        }

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        #_LOGGER.debug("%s - %s.%s: available", self._entry_id, self._board.name, self.uniqueid)
        if not self._board.IP:
            return False
        return True

    @property
    def should_poll(self) -> bool:
        """Return True if polling is needed."""
        #_LOGGER.debug("%s - %s.%s: should_poll", self._entry_id, self._board.name, self.uniqueid)
        return True #always return true as we want http poll always and GetStatus only every 10 poll requests

    async def async_local_poll(self) -> None:
        """Async: Poll the latest status from device"""
        try:
            _LOGGER.debug("%s - %s.%s: async_local_poll", self._entry_id, self._board.name, self.uniqueid)         
            session = async_get_clientsession(self.hass)
            state = None
            if self._board._StatusPageSupported is not False or self._StatusPageRetryCounter >= self._StatusPageRetryPolls:
                # firmware >= 3.9: small page with temperature, voltage and load - no extra GetStatus connection needed
                self._StatusPageRetryCounter = 0
                async with session.get(self._statusurl, timeout=aiohttp.ClientTimeout(total=10)) as response: # always closes the connection to the board
                    state = response.status
                    text = await response.text(errors='replace')
                if state == 200:
                    self._board._StatusPageSupported = self._board.update_from_status_page(text)
                elif state == 404:
                    _LOGGER.debug("%s - %s: async_local_poll: no status.htm (firmware < 3.9) - using index.htm", self._board.friendlyname, self._name)
                    self._board._StatusPageSupported = False
                    state = None
            else:
                self._StatusPageRetryCounter += 1
            if state is None:
                async with session.get(self._onlineurl, timeout=aiohttp.ClientTimeout(total=10)) as response: # always closes the connection to the board
                    state = response.status
                    await response.read()
            if not self._board._StatusPageSupported:
                if self._NoGetUpdateCounter >= 10:
                    self._NoGetUpdateCounter = 0
                    await self._board.async_GetStatus()
                    #await self.hass.async_add_executor_job(self._board.GetStatus)
                else: self._NoGetUpdateCounter += 1
            async_dispatcher_send(self.hass, SIGNAL_BOARD_STATUS.format(self._board.MACAddress))
        except asyncio.TimeoutError:                state = 408; error = "no answer within 10 s (TimeoutError)"
        except aiohttp.ClientResponseError as e:    state = e.status; error = _error_text(e)
        except aiohttp.ClientConnectionError as e:  state = 113; error = _error_text(e)
        except aiohttp.ClientError as e:            state = 404; error = _error_text(e)
        except OSError as e:                        state = 113; error = _error_text(e)
        except Exception as e:
            _LOGGER.error("%s - %s.%s: async_local_poll failed: %s (%s.%s)", self._entry_id, self._board.name, self.uniqueid, str(e), e.__class__.__module__, type(e).__name__)
            return None
        else:
            error = None if state == 200 else "HTTP status " + str(state)
        try:
            self._track_outage(state, error)
        except Exception as e:
            _LOGGER.error("%s - %s.%s: outage tracking failed: %s (%s.%s)", self._entry_id, self._board.name, self.uniqueid, str(e), e.__class__.__module__, type(e).__name__)
        try:
            if (state == 200) != bool(self._board.available):
                await self._board.async_check_available()
                await async_dScript_RefreshBoardEntities(self.hass, self._entry_id, self._board)
            else:
                _LOGGER.debug("%s - %s: async_local_poll board available unchanged: %s", self._board.friendlyname, self._name, self._board.available)
            self._state = str(state)
            self.async_write_ha_state()
            _LOGGER.debug("%s - %s: async_local_poll complete: %s", self._board.friendlyname, self._name, state)
        except Exception as e:
            _LOGGER.error("%s - %s.%s: async_local_poll failed: %s (%s.%s)", self._entry_id, self._board.name, self.uniqueid, str(e), e.__class__.__module__, type(e).__name__)


    async def async_board_recovered(self) -> None:
        """Async: Nothing to read - this sensor is always polled"""
        self.async_write_ha_state()

    async def async_local_push(self, state=None) -> None:
        """Async: Get the latest status from device after an update was pushed"""
        #push with direct data should never happen for a board sensor
        _LOGGER.warning("%s - %s.%s: unexpected async_local_push request", self._entry_id, self._board.name, self.uniqueid)
