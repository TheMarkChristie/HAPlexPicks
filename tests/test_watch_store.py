"""What a To watch pass could not finish outlives a restart and an options change: the coordinator itself, with
stand-ins for the few parts of Home Assistant it imports (a dictionary is the disk its Store writes to)."""
import asyncio
import importlib
import json
import os
import sys
import types

import pytest

pytest.importorskip("aiohttp")      # the coordinator imports the real Plex client's errors

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _load  # noqa: E402,F401
import test_watchlist as t  # noqa: E402
from custom_components.plex_picks import const, watchlist  # noqa: E402
from custom_components.plex_picks.plex_api import PlexError  # noqa: E402

COORDINATOR = "custom_components.plex_picks.coordinator"


class Store:
    def __init__(self, hass, version, key):
        self.disk, self.key = hass.disk, key

    async def async_load(self):
        return json.loads(self.disk[self.key]) if self.key in self.disk else None

    async def async_save(self, data):
        self.disk[self.key] = json.dumps(data)


class DataUpdateCoordinator:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, logger, **kwargs):
        self.hass, self.data = hass, None


@pytest.fixture
def coordinator_module(monkeypatch):
    names = {
        "homeassistant": {},
        "homeassistant.config_entries": {"ConfigEntry": object},
        "homeassistant.core": {"HomeAssistant": object},
        "homeassistant.exceptions": {"ConfigEntryAuthFailed": type("ConfigEntryAuthFailed", (Exception,), {})},
        "homeassistant.helpers": {},
        "homeassistant.helpers.aiohttp_client": {"async_get_clientsession": lambda hass: None},
        "homeassistant.helpers.storage": {"Store": Store},
        "homeassistant.helpers.update_coordinator": {"DataUpdateCoordinator": DataUpdateCoordinator,
                                                     "UpdateFailed": type("UpdateFailed", (Exception,), {})},
    }
    for name, contents in names.items():
        module = types.ModuleType(name)
        module.__dict__.update(contents)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, COORDINATOR, raising=False)
    monkeypatch.setattr(watchlist, "WATCHLIST_LOOKUP_GAP_SECONDS", 0)
    yield importlib.import_module(COORDINATOR)
    sys.modules.pop(COORDINATOR, None)


class Discover:
    async def watchlist(self):
        return t._wl("plex://movie/m3", "plex://movie/m1")


def start(module, hass, plex):
    """Home Assistant loading the entry: at start-up, and again after an options change."""
    entry = types.SimpleNamespace(entry_id="entry1", options={const.CONF_WATCHLIST_ROWS: True, const.CONF_WATCHLIST_LIBRARIES: "Movies"},
                                  data={const.CONF_URL: "http://plex.invalid", const.CONF_TOKEN: "x", const.CONF_SERVER_ID: "mid"})
    coordinator = module.PlexPicksCoordinator(hass, entry)
    coordinator.client, coordinator.discover = plex, Discover()
    return coordinator


class Server(t.FakePlex):
    """The fake Plex, failing the way PlexClient does: with a PlexError, which the coordinator catches."""

    async def _answer(self, name):
        try:
            await super()._answer(name)
        except Exception as err:
            raise PlexError(err.status, name) from err

    async def create_collection(self, *args):
        try:
            return await super().create_collection(*args)
        except PlexError:
            raise
        except Exception as err:
            raise PlexError(err.status, "create_collection") from err


def server():
    plex = Server()
    plex.library["plex://movie/m3"] = [{"type": "movie", "ratingKey": "13", "librarySectionID": 1}]
    return plex


def test_label_and_delete_both_fail_then_home_assistant_restarts(coordinator_module):
    hass, plex = types.SimpleNamespace(disk={}), server()
    plex.fail = {"set_labels": 1, "delete_metadata": 1}
    first = start(coordinator_module, hass, plex)
    asyncio.run(first.async_watchlist_tick())
    assert "error" in first.watch_status
    second = start(coordinator_module, hass, plex)
    asyncio.run(second.async_watchlist_tick())
    assert second.watch_status.get("ok"), second.watch_status
    t._one_finished_row(plex, second.watch_state)


def test_a_lost_create_during_an_outage_then_home_assistant_restarts(coordinator_module):
    hass, plex = types.SimpleNamespace(disk={}), server()
    plex.lose_create = "504"
    plex.during_create = lambda: plex.fail.update(collections=1)
    asyncio.run(start(coordinator_module, hass, plex).async_watchlist_tick())
    plex.during_create = None
    second = start(coordinator_module, hass, plex)
    asyncio.run(second.async_watchlist_tick())
    t._one_finished_row(plex, second.watch_state)


def test_the_create_is_noted_on_disk_before_plex_is_asked(coordinator_module):
    hass, plex = types.SimpleNamespace(disk={}), server()
    seen = []
    plex.during_create = lambda: seen.append([json.loads(v) for v in hass.disk.values()])
    coordinator = start(coordinator_module, hass, plex)
    asyncio.run(coordinator.async_watchlist_tick())
    assert seen and seen[0] and seen[0][0]["creating"]["1"]["want"] == ["13", "11"]
    assert [json.loads(v) for v in hass.disk.values()] == [{"unfinished": {}, "creating": {}, "rows_made": True}]
    assert list(hass.disk) == ["plex_picks.watchlist.entry1"]
