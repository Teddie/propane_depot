"""The Propane Depot integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import PropaneDepotCoordinator

PropaneDepotConfigEntry = ConfigEntry[PropaneDepotCoordinator]

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(
    hass: HomeAssistant, entry: PropaneDepotConfigEntry
) -> bool:
    """Set up Propane Depot from a config entry."""
    coordinator = PropaneDepotCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: PropaneDepotConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(
    hass: HomeAssistant, entry: PropaneDepotConfigEntry
) -> None:
    """Handle options update — reload integration to pick up new interval."""
    await hass.config_entries.async_reload(entry.entry_id)
