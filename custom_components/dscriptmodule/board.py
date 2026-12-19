"""Integrated dScriptBoard for device communication"""


from __future__ import annotations
from typing import Final
import logging
import asyncio

from homeassistant.const import (
    CONF_DEVICES,
    CONF_ENABLED,
    CONF_FRIENDLY_NAME,
    CONF_IP_ADDRESS,
)
from homeassistant.helpers import discovery

from dScriptModule import dScriptBoard
from .cache import async_save_known_board
from .const import (
    CONF_PYOJBECT,
    CONF_SERVER,
    DEFAULT_AESKEY,
    DEFAULT_MAC,
    DEFAULT_PORT,
    DEFAULT_PROTOCOL,
    DOMAIN,
    DSCRIPT_ENTITYTYPETOCOUNTATTR,
    DSCRIPT_TOPICTOENTITYTYPE,
    KNOWN_DATA,
)
from .entities import (
    create_entity_unique_id
)
from .utils import (
    async_dScript_GetEntityByUniqueID,
    async_dScript_RefreshBoardEntities,
    async_dScript_setup_entry,
    ProgrammingDebug,
    async_ProgrammingDebug,
)

_LOGGER: Final = logging.getLogger(__name__)


async def async_setup_dScriptBoard(hass: HomeAssistant, entry: ConfigEntry, tcp_ip, tcp_port=DEFAULT_PORT, protocol=DEFAULT_PROTOCOL, aeskey=DEFAULT_AESKEY) -> bool:
    """Set up a new dScriptBoard - returns False if the board did not answer completely (yet)."""
    try:
        _LOGGER.debug("%s - %s: async_setup_dScriptBoard: setup board", entry.entry_id, tcp_ip)
        # board init does blocking network I/O (DNS + GetStatus + GetConfig) - never run it inside the event loop
        dSBoard = await hass.async_add_executor_job(dScriptBoardHA, entry.entry_id, tcp_ip, tcp_port, protocol, aeskey)
        entry_data=hass.data[DOMAIN][entry.entry_id]
        if not dSBoard.available: # unreachable boards have no MAC / config yet - they are set up with their next heartbeat
            _LOGGER.warning("%s - %s: async_setup_dScriptBoard: board not reachable - wait for its next heartbeat", entry.entry_id, tcp_ip)
            return False
        if dSBoard.MACAddress == DEFAULT_MAC: # GetStatus answered but GetConfig did not - the board cannot be identified
            _LOGGER.warning("%s - %s: async_setup_dScriptBoard: board did not send its config - wait for its next heartbeat", entry.entry_id, tcp_ip)
            return False
        entry_data.setdefault(CONF_DEVICES, {})
        existing = entry_data[CONF_DEVICES].get(dSBoard.MACAddress, {}).get(CONF_PYOJBECT, None)
        if not existing is None: # keep the existing object - the entities reference it
            _LOGGER.debug("%s - %s: async_setup_dScriptBoard: board already exists: %s", entry.entry_id, tcp_ip, existing.name)
            if existing.IP != dSBoard.IP:
                _LOGGER.info("%s - %s: async_setup_dScriptBoard: %s has a new IP (before: %s)", entry.entry_id, tcp_ip, existing.name, existing.IP)
                existing.IP = dSBoard.IP
            entry_data[KNOWN_DATA].setdefault(existing.MACAddress, {})
            entry_data[KNOWN_DATA][existing.MACAddress][CONF_IP_ADDRESS] = dSBoard.IP
            await async_save_known_board(hass, existing.MACAddress, dSBoard.IP, existing.name) # used on the next start
            if not await existing.async_check_available(full=False):
                return False
            await async_dScript_ValidateBoardConfig(hass, entry, existing)
            await async_dScript_RefreshBoardEntities(hass, entry.entry_id, existing)
            return True

        _LOGGER.debug("%s - %s: async_setup_dScriptBoard: merge known data for: %s", entry.entry_id, tcp_ip, dSBoard.MACAddress)
        dSBoardKnown = entry_data[KNOWN_DATA].get(dSBoard.MACAddress, None)
        if not dSBoardKnown is None:
            dSBoard.friendlyname = dSBoardKnown.get(CONF_FRIENDLY_NAME, dSBoard.friendlyname)
            _LOGGER.debug("%s - %s: async_setup_dScriptBoard: found known data for board: %s - %s", entry.entry_id, tcp_ip, dSBoard.MACAddress, dSBoard.friendlyname)

        _LOGGER.debug("%s - %s: async_setup_dScriptBoard: add to entry_data", entry.entry_id, tcp_ip)
        #entry_data=hass.data[DOMAIN][entry.entry_id]
        entry_data.setdefault(CONF_DEVICES, {})
        entry_data[CONF_DEVICES].setdefault(dSBoard.MACAddress, {})
        entry_data[CONF_DEVICES][dSBoard.MACAddress][CONF_PYOJBECT] = dSBoard

        _LOGGER.debug("%s - %s: async_setup_dScriptBoard: save to known data", entry.entry_id, tcp_ip)        
        entry_data[KNOWN_DATA].setdefault(dSBoard.MACAddress, {})
        entry_data[KNOWN_DATA][dSBoard.MACAddress][CONF_FRIENDLY_NAME] = dSBoard.name
        entry_data[KNOWN_DATA][dSBoard.MACAddress][CONF_IP_ADDRESS] = dSBoard.IP
        await async_save_known_board(hass, dSBoard.MACAddress, dSBoard.IP, dSBoard.name)

        _LOGGER.debug("%s - %s: async_setup_dScriptBoard: setup platforms", entry.entry_id, tcp_ip)
        await async_dScript_ValidateBoardConfig(hass, entry, dSBoard, True)
        return True
    except Exception as e:
        _LOGGER.error("%s - %s: async_setup_dScriptBoard: failed: %s (%s.%s)", entry.entry_id, tcp_ip, str(e), e.__class__.__module__, type(e).__name__)
        return False


async def async_dScript_ValidateBoardConfig(hass: HomeAssistant, entry: ConfigEntry, dSBoard: dScriptBoardHA, init=False):
    """Update configuration and create entities of dScriptBoard."""
    try:
        if init == True:
            _LOGGER.debug("%s - %s: async_dScript_ValidateBoardConfig: initialize board entities", entry.entry_id, dSBoard.name)
            await async_dScript_setup_entry(hass=hass, entry=entry, dSBoardList=[dSBoard])
        else:
            _LOGGER.debug("%s - %s: async_dScript_ValidateBoardConfig: storing board entities count", entry.entry_id, dSBoard.name)
            counts_pre = {}
            for platform in DSCRIPT_TOPICTOENTITYTYPE.values():
                if platform == 'switch' and not dSBoard._CustomFirmeware: pattr = DSCRIPT_ENTITYTYPETOCOUNTATTR['switch_native']
                else: pattr=DSCRIPT_ENTITYTYPETOCOUNTATTR[platform]
                if not hasattr(dSBoard, pattr):
                    _LOGGER.error("%s - %s: async_dScript_ValidateBoardConfig: %s invalid platform or attribute: %s | %s", entry.entry_id, DOMAIN, dSBoard.name, platform, pattr)
                    continue
                counts_pre[platform] = getattr(dSBoard, pattr, 0)
            
            _LOGGER.debug("%s - %s: async_dScript_ValidateBoardConfig: updating board entities count", entry.entry_id, dSBoard.name)
            await dSBoard.async_GetConfig()
            platforms_add_entities=[]
            platforms_remove_entities=[]        
            for platform in counts_pre.keys():
                if platform == 'switch' and not dSBoard._CustomFirmeware: pattr = DSCRIPT_ENTITYTYPETOCOUNTATTR['switch_native']
                else: pattr=DSCRIPT_ENTITYTYPETOCOUNTATTR[platform]
                count_post = getattr(dSBoard, pattr, 0)
                _LOGGER.debug("%s - %s: async_dScript_ValidateBoardConfig: %s entities count: %s -> %s", entry.entry_id, dSBoard.name, platform, counts_pre[platform], count_post)
                if counts_pre[platform] <= count_post: # also add entities which are missing although the count is unchanged
                    for identifier in range(1, int(count_post)+1):
                        uniqueid = create_entity_unique_id(dSBoard, identifier, platform)
                        if await async_dScript_GetEntityByUniqueID(hass, entry.entry_id, uniqueid, dSBoard.MACAddress) is None:
                            platforms_add_entities.append(platform)
                            break
                elif counts_pre[platform] > count_post:
                    for identifier in list(range(int(count_post)+1,int(counts_pre[platform])+1)):
                        uniqueid = create_entity_unique_id(dSBoard, identifier, platform)
                        entity_object = await async_dScript_GetEntityByUniqueID(hass, entry.entry_id, uniqueid, dSBoard.MACAddress)
                        if entity_object is None:
                            _LOGGER.warning("%s - %s: async_dScript_ValidateBoardConfig: unable to find remove entity: %s", entry.entry_id, dSBoard.name, uniqueid)
                            continue
                        platforms_remove_entities.append(entity_object)

            if platforms_remove_entities:
#            To-Be-Done 
                _LOGGER.debug("%s - %s: async_dScript_ValidateBoardConfig: remove non existing entities (TBD)", entry.entry_id, dSBoard.name)
#                await async_dScript_remove_entry(hass=hass, entry=entry, dSEntityTypes=platforms_add_entities, dSBoardList=[dSBoard])
#                #hass.add_job(entity_object.async_remove())
            if platforms_add_entities:
                _LOGGER.debug("%s - %s: async_dScript_ValidateBoardConfig: register newly added entities", entry.entry_id, dSBoard.name)
                await async_dScript_setup_entry(hass=hass, entry=entry, dSEntityTypes=platforms_add_entities, dSBoardList=[dSBoard])
                #self.hass.async_create_task(discovery.async_load_platform(self.hass, 'light', DOMAIN, dSBoard, self._entry))
    except Exception as e:
        _LOGGER.error("%s - %s: async_dScript_ValidateBoardConfig: failed: %s (%s.%s)", entry.entry_id, dSBoard.name, str(e), e.__class__.__module__, type(e).__name__)


async def async_dScript_SetupKnownBoards(hass: HomeAssistant, entry: ConfigEntry, delay: int = 0):
    """Async: Trigger heartbeat for all known boards"""    
    try:
        await asyncio.sleep(delay)
        _LOGGER.debug("%s - %s: async_dScript_SetupKnownBoards: heartbeat known boards", entry.entry_id, DOMAIN)
        entry_data=hass.data[DOMAIN][entry.entry_id]
        BuiltInServer = entry_data[CONF_SERVER][CONF_PYOJBECT]
        
        for board_entry in list(entry_data.get(KNOWN_DATA, [])):
            _LOGGER.debug("%s - %s: async_dScript_SetupKnownBoards: processing board entry: %s ", entry.entry_id, DOMAIN, board_entry)
            board_entry = entry_data[KNOWN_DATA][board_entry]
            if not board_entry.get(CONF_ENABLED, True): continue
            ip_address = board_entry.get(CONF_IP_ADDRESS, None)
            if ip_address is None: continue
            
            _LOGGER.debug("%s - %s: async_dScript_SetupKnownBoards: heartbeat known board IP: %s ", entry.entry_id, DOMAIN, ip_address)
            hass.async_create_task(async_setup_dScriptBoard(hass, entry, ip_address))
    except Exception as e:
        _LOGGER.error("%s - %s: async_dScript_SetupKnownBoards: heartbeat known boards failed: %s (%s.%s)", entry.entry_id, DOMAIN, str(e), e.__class__.__module__, type(e).__name__)
        return None

class dScriptBoardHA(dScriptBoard):
    """Custom variant of dScriptBoard object for HA"""
    available = None
    friendlyname = None
    MACAddress = DEFAULT_MAC
    entities_stale = False #True = the entities have to be refreshed as soon as the board is reachable again
    _ConnectedBoardSensors = 1 #set this fixed to 1 as we have a single board status sensor implemented in HA
    _InstrPerSec = None #dScript instructions per second (last second) - firmware >= 3.9 via status.htm only
    _InstrPerSecMax = None #maximum of _InstrPerSec within the last minute
    _StatusPageSupported = None #None = unknown, True = status.htm available (firmware >= 3.9), False = older firmware
    
    def __init__(self, entry_id: str, tcp_ip, tcp_port=DEFAULT_PORT, protocol=DEFAULT_PROTOCOL, aeskey=DEFAULT_AESKEY):
        """Initialize the object."""
        try:
            _LOGGER.debug("%s - %s: dScriptBoardHA __init__: prepare", entry_id, tcp_ip)
            super().__init__(TCP_IP=tcp_ip, TCP_PORT=tcp_port, PROTOCOL=protocol)
            self.ConnectionTimeout = 5 # seconds - a board in the local network answers within milliseconds
            if len(aeskey) > 0:
                self.SetAESKey(aeskey)
        except Exception as e:
            _LOGGER.error("%s - %s: dScriptBoardHA __init__: prepare failed: %s (%s.%s)", entry_id, tcp_ip, str(e), e.__class__.__module__, type(e).__name__)
            return None

        if not self.check_available() == True:
            return None
        _LOGGER.debug("%s - %s: dScriptBoardHA __init__: complete", entry_id, tcp_ip)


    def check_available(self):
        """Blocking availability check - only call from an executor thread"""
        try:
            _LOGGER.debug("%s - %s: dScriptBoardHA check_available: connect", self._HostName, self.IP)
            self._SystemFirmwareMajor = 0 #reset to detect a board which is no longer reachable
            self.InitBoard()
            if self._SystemFirmwareMajor == 0: #no firmware data means not connected
                _LOGGER.error("%s - %s: dScriptBoardHA check_available: not connected", self._HostName, self.IP)
                self.available = False
                self.entities_stale = True
                return False 
        except Exception as e:
            _LOGGER.error("%s - %s: dScriptBoardHA check_available: connect failed: %s (%s.%s)", self._HostName, self.IP, str(e), e.__class__.__module__, type(e).__name__)
            self.available = False
            self.entities_stale = True
            return False
        return self._check_available_post_process()


    async def async_check_available(self, full=True):
        """Async availability check - full=False only checks GetStatus (lightweight, used for heartbeats)"""
        try:
            _LOGGER.debug("%s - %s: dScriptBoardHA async_check_available: connect (full: %s)", self._HostName, self.IP, full)
            self._SystemFirmwareMajor = 0 #reset to detect a board which is no longer reachable
            if full:
                await self.async_InitBoard()
            else:
                await self.async_GetStatus()
            if self._SystemFirmwareMajor == 0: #no firmware data means not connected
                _LOGGER.error("%s - %s: dScriptBoardHA async_check_available: not connected", self._HostName, self.IP)
                self.available = False
                self.entities_stale = True
                return False 
        except Exception as e:
            _LOGGER.error("%s - %s: dScriptBoardHA async_check_available: connect failed: %s (%s.%s)", self._HostName, self.IP, str(e), e.__class__.__module__, type(e).__name__)
            self.available = False
            self.entities_stale = True
            return False
        return self._check_available_post_process()


    def _check_available_post_process(self):
        """Post-process board data after a successful connection"""
        try:
            _LOGGER.debug("%s - %s: dScriptBoardHA check_available: post-process", self._HostName, self.IP)
            self.MACAddress = str(self._MACAddress)
            self._cleanup_macaddress()
        except Exception as e:
            _LOGGER.error("%s - %s: dScriptBoardHA check_available: post-process failed: %s (%s.%s)", self._HostName, self.IP, str(e), e.__class__.__module__, type(e).__name__)
            self.available = False
            self.entities_stale = True
            return False

        _LOGGER.debug("%s - %s: dScriptBoardHA check_available complete: FW: %s.%s | App: %s.%s | Custom: %s | MAC: %s | IP: %s | Prot: %s", 
            self._HostName, self.IP, self._SystemFirmwareMajor, self._SystemFirmwareMinor, 
            self._ApplicationFirmwareMajor, self._ApplicationFirmwareMinor, self._CustomFirmeware, self.MACAddress, self.IP, self._Protocol)
        self.available = True
        return True


    def update_from_status_page(self, text) -> bool:
        """Take over the values of the board page status.htm (key=value lines, firmware >= 3.9)"""
        try:
            values = {}
            for line in str(text).splitlines():
                key, sep, value = line.strip().partition('=')
                if sep:
                    values[key.strip()] = value.strip()
            temperature = int(values['temperature'])
            voltage = int(values['voltage'])
            instr = int(values['instr_per_sec'])
            instr_max = int(values['instr_per_sec_max'])
        except (KeyError, ValueError) as e:
            _LOGGER.debug("%s - %s: dScriptBoardHA update_from_status_page: unexpected content: %s (%s.%s)", self._HostName, self.IP, str(e), e.__class__.__module__, type(e).__name__)
            return False
        app_major, sep, app_minor = values.get('app', '').partition('.')
        if sep and app_major.isdigit() and app_minor.isdigit(): # keep the version current like the former GetStatus every 10th poll did
            self._ApplicationFirmwareMajor = int(app_major)
            self._ApplicationFirmwareMinor = int(app_minor)
        self._Temperature = temperature / 10.0
        self._Volts = voltage / 10.0
        self._InstrPerSec = instr
        self._InstrPerSecMax = instr_max
        return True


    def _cleanup_macaddress(self):
        """Cleanup own MacAddress format"""
        try:
            if len(self.MACAddress) < 17:
                mac=''
                for m in self.MACAddress.split(':'):
                    while len(m) < 2:
                        m = '0' + m
                    mac = mac + ':' + m
                mac = mac.lstrip(':')
                _LOGGER.debug("%s - %s: dScriptBoardHA _cleanup_macaddress: %s -> %s", self._HostName, self.IP, self.MACAddress, mac)
                self.MACAddress = mac
        except Exception as e:
            _LOGGER.error("%s - %s: dScriptBoardHA _cleanup_macaddress failed: %s (%s.%s)", self._HostName, self.IP, str(e), e.__class__.__module__, type(e).__name__)
            

    @property
    def name(self) -> str | None:
        """Return the name of the device."""
        #_LOGGER.debug("%s - %s: name", self._board.friendlyname, self._name)
        if self.friendlyname is None:
            return self._HostName
        else:
            return self.friendlyname
