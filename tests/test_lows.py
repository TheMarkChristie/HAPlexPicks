"""The low findings of the 28 Nov 2026 review (Q6-4, Q6-6), against stand-ins."""
import asyncio
import os
import sys
import types

import pytest

pytest.importorskip("aiohttp")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _load  # noqa: E402,F401
import test_watchlist as t  # noqa: E402
from custom_components.plex_picks import const, watchlist as w  # noqa: E402
from custom_components.plex_picks.plex_api import PlexDiscover, PlexError  # noqa: E402
from test_watch_store import Server, coordinator_module, start  # noqa: E402,F401


class Reply:
    def __init__(self, body, status=200):
        self.body, self.status = body, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return self.body


def discover(body, status=200):
    return PlexDiscover(types.SimpleNamespace(request=lambda *a, **k: Reply(body, status)), "x")


@pytest.mark.parametrize("body", ["<html>maintenance</html>", "<MediaContainer/>", "", "{\"MediaContainer\":", "{\"error\": 1}"])
def test_an_odd_answer_is_not_an_empty_watchlist(body):
    with pytest.raises(PlexError):
        asyncio.run(discover(body).watchlist())


def test_a_real_empty_watchlist_and_an_empty_answer_to_a_change_are_fine():
    assert asyncio.run(discover('{"MediaContainer": {"totalSize": 0}}').watchlist()) == []
    asyncio.run(discover("").change("abc", True))


def test_only_our_own_to_watch_collections_are_removed(monkeypatch):
    plex = t.FakePlex()
    plex.put("500", ["11"], section="1", labels=[const.LABEL_WATCHLIST])
    plex.put("501", ["12"], section="1", labels=[])                                   # a To watch of somebody's own
    plex.put("502", ["21"], section="2", labels=[const.LABEL_WATCHLIST], title="Films to keep")
    deleted = []

    async def delete(key):
        deleted.append(key)
        plex.stored.pop(key, None)

    plex.delete_metadata = delete
    state = w.State(rows_made=True)
    assert asyncio.run(w.remove_rows(plex, state)) == 1
    assert deleted == ["500"] and state.rows_made is False and sorted(plex.stored) == ["501", "502"]


def test_the_note_that_this_house_made_rows_outlives_a_restart():
    saved = w.State(rows_made=True).pending()
    again = w.State()
    again.restore(saved)
    assert again.rows_made is True and w.State().pending().get("rows_made") is None


class Empty:
    async def watchlist(self):
        return []


def test_a_sudden_empty_list_waits_for_a_second_read(coordinator_module):
    hass = types.SimpleNamespace(disk={}, bus=types.SimpleNamespace(async_fire=lambda *a: None))
    plex = Server()
    deleted = []

    async def delete(key):
        deleted.append(key)
        plex.stored.pop(key, None)

    plex.delete_metadata = delete
    coordinator = start(coordinator_module, hass, plex)
    asyncio.run(coordinator.async_watchlist_tick())
    made = sorted(plex.stored)
    assert made
    coordinator.discover = Empty()
    asyncio.run(coordinator.async_watchlist_tick())
    assert not deleted and sorted(plex.stored) == made
    asyncio.run(coordinator.async_watchlist_tick())
    assert sorted(deleted) == made


def test_switching_the_rows_off_removes_them_only_where_this_house_made_them(coordinator_module):
    hass = types.SimpleNamespace(disk={}, bus=types.SimpleNamespace(async_fire=lambda *a: None))
    plex = Server()
    deleted = []

    async def delete(key):
        deleted.append(key)
        plex.stored.pop(key, None)

    plex.delete_metadata = delete
    other = start(coordinator_module, types.SimpleNamespace(disk={}, bus=hass.bus), plex)     # the other house: never on
    coordinator = start(coordinator_module, hass, plex)
    asyncio.run(coordinator.async_watchlist_tick())
    made = sorted(plex.stored)
    other.entry.options = {const.CONF_WATCHLIST_ROWS: False}
    asyncio.run(other.async_watchlist_tick())
    assert not deleted, "a house that never kept the rows must not delete the other house's"
    off = start(coordinator_module, hass, plex)                                              # reloaded with the option off
    off.entry.options = {const.CONF_WATCHLIST_ROWS: False}
    asyncio.run(off.async_watchlist_tick())
    assert sorted(deleted) == made
    asyncio.run(off.async_watchlist_tick())
    assert sorted(deleted) == made
