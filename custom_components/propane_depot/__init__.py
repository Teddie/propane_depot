"""The Propane Depot integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError

from .const import CONF_EMAIL, DOMAIN
from .coordinator import PropaneDepotCoordinator

PropaneDepotConfigEntry = ConfigEntry[PropaneDepotCoordinator]

PLATFORMS = [Platform.SENSOR]


def account_id(email: str) -> str:
    """Use a canonical email as the account identity."""
    return email.strip().casefold()


@callback
def find_account_entry(
    hass: HomeAssistant, unique_id: str, *, exclude: ConfigEntry | None = None
) -> ConfigEntry | None:
    """Check both identities, including entries awaiting legacy reconciliation."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry is not exclude and unique_id in (
            account_id(entry.unique_id or ""),
            account_id(entry.data.get(CONF_EMAIL, "")),
        ):
            return entry
    return None


async def async_setup_entry(
    hass: HomeAssistant, entry: PropaneDepotConfigEntry
) -> bool:
    """Set up Propane Depot from a config entry."""
    email = entry.data[CONF_EMAIL].strip()
    unique_id = account_id(email)
    if entry.unique_id != unique_id:
        if conflict := find_account_entry(hass, unique_id, exclude=entry):
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="account_conflict",
                translation_placeholders={"email": email, "title": conflict.title},
            )
        hass.config_entries.async_update_entry(entry, unique_id=unique_id, title=email)

    coordinator = PropaneDepotCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: PropaneDepotConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
