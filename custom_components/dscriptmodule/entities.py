"""Base entities for the dscriptmodule integration."""

from __future__ import annotations
from typing import Final
import logging
import asyncio

from homeassistant.core import (
    HomeAssistant,
    callback,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import (
    DeviceInfo,
    Entity,
    generate_entity_id,
)
from homeassistant.const import (
    CONF_FRIENDLY_NAME,
    CONF_NAME,
    STATE_UNKNOWN,
)

from .const import (
    DOMAIN,
    DSCRIPT_ENTITYTYPETOCOUNTATTR,
    MANUFACTURER,
    POLL_RETRY_DELAYS,
)

_LOGGER: Final = logging.getLogger(__name__)

def create_entity_unique_id(dSBoard: dScriptBoardHA, identifier: int, dSEntityType: str): 
    """Create a unique id for entites."""
    return DOMAIN.lower()+"_"+str(dSBoard.MACAddress).replace(':','')+'_'+dSEntityType+str(identifier)

def create_entity_id(dSBoard: dScriptBoardHA, identifier: int, dSEntityType: str): 
    """Create a entity id for entites."""
    entity_id=''
    entity_id=str(dSBoard.friendlyname)+'_'+str(dSEntityType).split("_")[-1]+str(identifier)
    #if hasattr(dSBoard, CONF_FRIENDLY_NAME):
    #    entity_id=str(dSBoard[CONF_FRIENDLY_NAME])+'_'+dSEntityType+str(identifier)
    #elif hasattr(dSBoard, CONF_NAME):
    #    entity_id=str(dSBoard[CONF_NAME])+'_'+dSEntityType+str(identifier)
    #else:
    #    entity_id=create_entity_unique_id(dSBoard, identifier, dSEntityType)
    entity_id=entity_id.replace(':','')
    entity_id=entity_id.replace('-','_')
    entity_id=entity_id.replace(' ','_')
    entity_id=entity_id.lower()
    return entity_id

class dScriptPlatformEntity(Entity):
    """Base class for Govee Life integration."""
    
    _state = STATE_UNKNOWN
    _device_class = None
    _attributes = {}
    _icon = None
    _name = None
    _added = False # True = added to Home Assistant and not removed yet
    _poll_failed = False # True = the last poll was not answered
    _poll_retry_task = None # pending retries of a failed poll
    _poll_retry_exhausted = False # True = all retries failed - no further retries until the board answers again

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, dSBoard: dScriptBoardHA, identifier: int, dSEntityType: str, **kwargs) -> None:
        """Initialize the object."""
        try:
            self._entry = entry
            self._entry_id = self._entry.entry_id
            self.hass = hass

            _LOGGER.debug("%s - %s: __init__: %s%s", self._entry_id, dSBoard.name, dSEntityType, str(identifier))
            self._identifier = identifier
            self._board = dSBoard
            self._dSEntityType = dSEntityType
            self._entity_id = create_entity_id(self._board, self._identifier, self._dSEntityType)

            #_LOGGER.debug("%s - %s %s%s: __init__ kwargs = %s", self._entry_id, self._board.name, self._dSEntityType, self._identifier, kwargs)
            self._init_platform_specific(**kwargs)
            self.entity_id = generate_entity_id(self._platform+'.{}', self._entity_id, hass=hass)
            self.uniqueid = create_entity_unique_id(self._board, self._identifier, self._dSEntityType)
            #_LOGGER.debug("%s - %s %s: __init__ complete: %s", self._entry_id self._board.name, self.uniqueid, self.entity_id)
        except Exception as e:            
            _LOGGER.error("%s - %s %s%s: __init__ failed: %s (%s.%s)", entry.entry_id, str(dSBoard.name), str(dSEntityType), str(identifier), str(e), e.__class__.__module__, type(e).__name__)
            return None


    def _init_platform_specific(self, **kwargs): 
        """Platform specific init actions"""
        #do nothing here as this is only a drop-in option for other platforms
        #do not put actions in a try / except block - execeptions should be covered by __init__
        pass        


    def _state_post_process(self, state):
        """Platform specific state post processing"""
        #do nothing here as this is only a drop-in option for other platforms
        #do not put actions in a try / except block - execeptions should be covered by calling function
        return state


    @property
    def name(self) -> str | None:
        """Return the name of the entity."""
        if self._name is None:
            return self._entity_id
        return self._name


    @property
    def description(self) -> str | None:
        """Return the description of the entity."""
        return self._description


    @property
    def icon(self) -> str | None:
        """Return the icon of the entity"""
        return self._icon


    @property
    def device_class(self) -> str | None:
        """Return the device_class of the entity."""
        return self._device_class


    @property
    def state(self) -> str | None:
        """Return the current state of the entity."""
        return self._state


    @property
    def extra_state_attributes(self):
        """Return the state attributes of the entity."""
        return self._attributes


    @property
    def unique_id(self) -> str | None:
        """Return the unique identifier for this entity."""
        return self.uniqueid


    @property
    def available(self) -> bool:
        """Return True if device is available."""
        #_LOGGER.debug("%s - %s.%s: available", self._entry_id, self._board.name, self.uniqueid)
        if not self._board.available:
            return False
        if self._dSEntityType == 'switch' and not self._board._CustomFirmeware: pattr = DSCRIPT_ENTITYTYPETOCOUNTATTR['switch_native']
        else: pattr=DSCRIPT_ENTITYTYPETOCOUNTATTR[self._dSEntityType]
        if getattr(self._board, pattr, 0) < self._identifier:
            return False
        return True

    @property
    def device_info(self) -> DeviceInfo:
        """Return a device description for device registry."""
        #_LOGGER.debug("%s - %s.%s: device_info", self._entry_id, self._board.name, self.uniqueid)
        info = DeviceInfo(
            identifiers={(DOMAIN, self._board.MACAddress)},
            manufacturer=MANUFACTURER,
            model=self._board._ModuleID,
            name=self._board.friendlyname,
            sw_version=str(self._board._ApplicationFirmwareMajor) + "." + str(self._board._ApplicationFirmwareMinor),
            configuration_url="http://" + self._board.IP + "/index.htm",
            suggested_area=str(str(str(self._board.name).replace('-','_')).split('_')[-1]).lower()
        )
        #_LOGGER.debug("%s - %s.%s: device_info: %s", self._entry_id, self._board.name, self.uniqueid, info) 
        return info

    @property
    def should_poll(self) -> bool:
        """Return True if polling is needed."""    
        #_LOGGER.debug("%s - %s.%s: should_poll", self._entry_id, self._board.name, self.uniqueid)
        if self._state == STATE_UNKNOWN:
            return True
        elif self._board._CustomFirmeware == True:
            return False
        else:
            return True

    async def async_added_to_hass(self) -> None:
        """Async: The entity was added to Home Assistant"""
        await super().async_added_to_hass()
        self._added = True

    async def async_will_remove_from_hass(self) -> None:
        """Async: The entity gets removed - also called if the config entry is unloaded"""
        self._added = False
        self._cancel_poll_retry()
        await super().async_will_remove_from_hass()

    @callback
    def _process_poll_result(self, state) -> None:
        """Store the result of a poll - None (no answer from the board) keeps the last known state and starts the retries"""
        if state is None:
            _LOGGER.debug("%s - %s.%s: poll: no answer from board - keep state: %s", self._entry_id, self._board.name, self.uniqueid, self._state)
            self._poll_failed = True
            self._start_poll_retry()
        else:
            self._poll_answered()
            self._state = state
            _LOGGER.debug("%s - %s.%s: poll complete: %s", self._entry_id, self._board.name, self.uniqueid, state)
        self.async_write_ha_state()

    @callback
    def _poll_answered(self) -> None:
        """The current state is known (poll or push) - retries are not needed anymore"""
        self._poll_failed = False
        self._poll_retry_exhausted = False
        self._cancel_poll_retry()

    @callback
    def _start_poll_retry(self) -> None:
        """Retry a failed poll in the background - one pending retry per entity"""
        if not self._added or self._poll_retry_exhausted or self._poll_retry_task is not None:
            return
        if not self._board.available or not self._board._CustomFirmeware: # recovery is done by async_board_recovered / never answers
            return
        self._poll_retry_task = self._entry.async_create_background_task(self.hass, self._async_poll_retry(), "dscriptmodule_poll_retry_" + self.uniqueid)

    @callback
    def _cancel_poll_retry(self) -> None:
        """Cancel pending retries - a retry which is just storing its own result ends by itself"""
        if self._poll_retry_task is None or self._poll_retry_task is asyncio.current_task():
            return
        self._poll_retry_task.cancel()
        self._poll_retry_task = None

    async def _async_poll_retry(self) -> None:
        """Async: Poll again with growing delays until the board answers"""
        try:
            for delay in POLL_RETRY_DELAYS:
                await asyncio.sleep(delay)
                if not self._board.available:
                    return
                _LOGGER.debug("%s - %s.%s: poll retry after %s seconds", self._entry_id, self._board.name, self.uniqueid, delay)
                await self.async_local_poll()
                if not self._poll_failed:
                    return
            if not self._board.available:
                return
            self._poll_retry_exhausted = True
            _LOGGER.warning("%s - %s: board did not answer %s state poll retries - keep state: %s", self._board.name, self.entity_id, len(POLL_RETRY_DELAYS), self._state)
        finally:
            if self._poll_retry_task is asyncio.current_task():
                self._poll_retry_task = None

    async def async_local_push(self, state=None) -> None:
        """Async: Get the latest status from device after an update was pushed"""
        try:
            #_LOGGER.debug("%s - %s.%s: async_local_push: %s", self._entry_id, self._board.name, self.uniqueid, state) 
            if not state is None:
                state = self._state_post_process(state)
                self._poll_answered()
                self._state = state
                self.async_write_ha_state()
                _LOGGER.debug("%s - %s.%s: async_local_push complete: %s", self._entry_id, self._board.name, self.uniqueid, state) 
            else:
                await self.hass.async_create_task(self.async_local_poll())
        except Exception as e:
            _LOGGER.error("%s - %s.%s: async_local_push failed: %s (%s.%s)", self._entry_id, self._board.name, self.uniqueid, str(e), e.__class__.__module__, type(e).__name__)

    async def async_board_recovered(self) -> None:
        """Async: The board is reachable again - read the current state"""
        self._poll_retry_exhausted = False
        await self.async_local_poll()

    async def async_update(self) -> None:
        """Async: Get latest data and states from the device."""
        try:
            #_LOGGER.debug("%s - %s.%s: async_update", self._entry_id, self._board.name, self.uniqueid)
            if self.should_poll:
                #_LOGGER.debug("%s - %s.%s: async_update is done via poll - initiate", self._entry_id, self._board.name, self.uniqueid)
                await self.hass.async_create_task(self.async_local_poll())
            else:
                #_LOGGER.debug("%s - %s.%s: async_update is done via push - do nothing / wait for push event", self._entry_id, self._board.name, self.uniqueid)
                pass
        except Exception as e:
             _LOGGER.error("%s - %s.%s: async_update failed: %s (%s.%s)", self._entry_id, self._board.name, self.uniqueid, str(e), e.__class__.__module__, type(e).__name__)
