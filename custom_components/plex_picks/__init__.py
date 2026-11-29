"""Plex Picks: Shortlist's per-person recommendation rows, the owner's Continue Watching and what is new on the
server, read from Plex and shown in Home Assistant as a Netflix-style card, with a Play button for the TVs.

The integration serves its own card, proxies posters so the Plex token never reaches a browser, and offers the
websocket commands the card reads and two services (refresh, play). It also reads the owner's Plex Watchlist (the
card's Add to watch list button changes it) and, when the option is on, keeps a To watch row on the owner's Plex Home. The services, the websocket commands and the
image view are registered once, in async_setup, and look the loaded entry up per call."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import timedelta
from pathlib import Path

from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from . import watchlist
from .card_resource import async_remove_card_resource, async_schedule_card_resource
from .const import CARD_FILE, CONF_TOKEN, CONF_URL, DOMAIN, URL_BASE, WATCHLIST_MINUTES
from .coordinator import PlexPicksCoordinator, watch_store
from .plex_api import PlexClient, PlexError
from .services import async_register_services
from .views import PlexPicksImageView
from .websocket import async_register_websocket

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]
_STATIC_REGISTERED = f"{DOMAIN}_static_registered"
_API_REGISTERED = f"{DOMAIN}_api_registered"
_CARD_URL = f"{DOMAIN}_card_url"
_CARD_ON = f"{DOMAIN}_card_on"           # the card is in the frontend now: taken out with the last set-up, put back with the next


def _card_hash() -> str:
    try:
        return hashlib.sha256((Path(__file__).parent / "www" / CARD_FILE).read_bytes()).hexdigest()[:10]
    except OSError:
        return "0"


async def _card_url(hass: HomeAssistant) -> str:
    """The card's URL with a version and a hash of the file, so a changed file is never served from a browser cache."""
    if url := hass.data.get(_CARD_URL):
        return url
    integration = await async_get_integration(hass, DOMAIN)
    digest = await hass.async_add_executor_job(_card_hash)
    url = f"{URL_BASE}/{CARD_FILE}?v={integration.version}-{digest}"
    hass.data[_CARD_URL] = url
    return url


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the card and put it in front of every dashboard; register the services, the websocket commands and the
    image view. Once per run: views cannot be removed, so they are never registered twice."""
    if not hass.data.get(_STATIC_REGISTERED):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(URL_BASE, str(Path(__file__).parent / "www"), cache_headers=False)])
        hass.data[_STATIC_REGISTERED] = True
    if not hass.data.get(_API_REGISTERED):
        hass.http.register_view(PlexPicksImageView(hass))
        async_register_websocket(hass)
        async_register_services(hass)
        hass.data[_API_REGISTERED] = True
    await _async_add_card(hass)
    return True


async def _async_add_card(hass: HomeAssistant) -> None:
    """The card in front of every dashboard and in the dashboard resources, once."""
    if hass.data.get(_CARD_ON):
        return
    hass.data[_CARD_ON] = True
    url = await _card_url(hass)
    frontend.add_extra_js_url(hass, url)
    async_schedule_card_resource(hass, url)


def coordinators(hass: HomeAssistant) -> list[PlexPicksCoordinator]:
    """Every loaded entry's coordinator (there is normally one)."""
    out: list[PlexPicksCoordinator] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        coordinator = getattr(entry, "runtime_data", None)
        if isinstance(coordinator, PlexPicksCoordinator):
            out.append(coordinator)
    return out


def coordinator_for(hass: HomeAssistant, entry_id: str | None = None) -> PlexPicksCoordinator | None:
    for coordinator in coordinators(hass):
        if entry_id is None or coordinator.entry.entry_id == entry_id:
            return coordinator
    return None


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if hass.data.get(_CARD_ON) is False:          # removing the last set-up had taken the card away until a restart
        await _async_add_card(hass)
    coordinator = PlexPicksCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_changed))
    # the Watchlist: read now (in the background, so start-up never waits on plex.tv) and every WATCHLIST_MINUTES
    entry.async_on_unload(async_track_time_interval(
        hass, coordinator.async_watchlist_tick, timedelta(minutes=WATCHLIST_MINUTES), cancel_on_shutdown=True))
    entry.async_create_background_task(hass, coordinator.async_watchlist_tick(), f"{DOMAIN} watchlist")
    return True


async def _async_options_changed(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        entry.runtime_data = None          # the services and the card then say Plex Picks is not loaded
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The To watch rows this house made go with the entry (Q6-6), then its saved notes; the last entry removed drops
    the card's dashboard resource."""
    store = watch_store(hass, entry.entry_id)
    state = watchlist.State(save=store.async_save)
    state.restore(await store.async_load())
    if state.rows_made:
        client = PlexClient(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN])
        try:
            async with asyncio.timeout(60):
                await watchlist.remove_rows(client, state)
        except (PlexError, TimeoutError, RuntimeError) as err:
            _LOGGER.warning("The To watch collections could not all be deleted; delete them in Plex by hand: %s", err)
    await store.async_remove()
    if not any(e.entry_id != entry.entry_id for e in hass.config_entries.async_entries(DOMAIN)):
        frontend.remove_extra_js_url(hass, await _card_url(hass))
        await async_remove_card_resource(hass)
        hass.data[_CARD_ON] = False
