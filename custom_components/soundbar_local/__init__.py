"""Samsung Soundbar Local: control 2024 Samsung soundbars over the LAN."""

from __future__ import annotations

from homeassistant.const import CONF_HOST, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import Soundbar, SoundbarError, model_from
from .const import CONF_OCF_IDENTITY, CONF_OCF_KEY
from .coordinator import SoundbarConfigEntry, SoundbarCoordinator, port_store
from .ocf import OcfClient, parse_identity, parse_key

PLATFORMS = [
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: SoundbarConfigEntry) -> bool:
    """Set up a soundbar from a config entry."""
    soundbar = Soundbar(
        entry.data[CONF_HOST], async_get_clientsession(hass, verify_ssl=False)
    )
    try:
        identifier = await soundbar.identifier()
    except SoundbarError as err:
        raise ConfigEntryNotReady(str(err)) from err

    ocf = None
    options = entry.options
    if options.get(CONF_OCF_IDENTITY) and options.get(CONF_OCF_KEY):
        ocf = OcfClient(
            soundbar.host,
            parse_identity(options[CONF_OCF_IDENTITY]),
            parse_key(options[CONF_OCF_KEY]),
        )

        async def close_ocf(_event: Event | None = None) -> None:
            # Say goodbye, or the bar keeps the dead session in its table.
            await hass.async_add_executor_job(ocf.close)

        entry.async_on_unload(
            hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, close_ocf)
        )
        entry.async_on_unload(close_ocf)

    coordinator = SoundbarCoordinator(
        hass, entry, soundbar, model_from(identifier), ocf
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(
    hass: HomeAssistant, entry: SoundbarConfigEntry
) -> None:
    """Reload so the media player picks up the new inputs and names."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SoundbarConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: SoundbarConfigEntry) -> None:
    """Forget the stored OCF port."""
    await port_store(hass, entry.entry_id).async_remove()
