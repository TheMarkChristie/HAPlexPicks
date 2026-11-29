"""The To watch rows: where each Watchlist title goes, and one pass against a fake Plex. Run: python -m pytest tests -q"""
import asyncio
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _load  # noqa: E402,F401
from custom_components.plex_picks import const, model  # noqa: E402
from custom_components.plex_picks import watchlist as w  # noqa: E402

LIBS = [w.Library("2", "4K Movies", "movie"), w.Library("3", "Kids Movies", "movie"), w.Library("1", "Movies", "movie"),
        w.Library("6", "4K TV Shows", "show"), w.Library("4", "TV Shows", "show")]


def test_discover_key():
    assert w.discover_key("plex://movie/000000000000000000000001") == "000000000000000000000001"
    assert w.discover_key("plex://show/000000000000000000000002") == "000000000000000000000002"
    assert w.discover_key("local://12345") is None
    assert w.discover_key("com.plexapp.agents.imdb://tt0111161?lang=en") is None
    assert w.discover_key(None) is None


def test_watched():
    assert w.is_watched({"type": "movie", "viewCount": 1}) is True
    assert w.is_watched({"type": "movie"}) is False
    assert w.is_watched({"type": "show", "leafCount": 10, "viewedLeafCount": 10}) is True
    assert w.is_watched({"type": "show", "leafCount": 12, "viewedLeafCount": 6}) is False     # a show half way
    assert w.is_watched({"type": "show", "leafCount": 0, "viewedLeafCount": 0}) is False


def test_preferred_order_and_names():
    assert w.parse_names(" Movies, TV Shows ,\n4K Movies,,") == ["Movies", "TV Shows", "4K Movies"]
    assert w.preferred_order(LIBS, []) == ["2", "3", "1", "6", "4"]                  # the server's order
    assert w.preferred_order(LIBS, ["movies", "TV Shows", "Nope"]) == ["1", "4", "2", "3", "6"]


def test_plan_one_library_per_title_newest_first():
    places = {
        "g1": [w.Copy("1", "11", False), w.Copy("2", "21", False)],   # Movies and 4K Movies
        "g2": [w.Copy("4", "41", False), w.Copy("6", "61", False)],   # TV Shows and 4K TV Shows
        "g3": [w.Copy("1", "13", True)],                              # watched: left out
        "g4": [],                                                     # not on the server
        "g5": [w.Copy("3", "35", False), w.Copy("2", "25", False)],   # Kids and 4K
    }
    guids = ["g1", "g2", "g3", "g4", "g5"]
    assert w.plan(guids, places, w.preferred_order(LIBS, [])) == {"2": ["21", "25"], "6": ["61"]}
    assert w.plan(guids, places, w.preferred_order(LIBS, ["Movies", "TV Shows"])) == {"1": ["11"], "4": ["41"], "2": ["25"]}


def test_changes():
    c = w.changes(["a", "b", "c"], ["b", "x", "c"], watched_now={"c"})
    assert c.remove == ["x", "c"] and c.add == ["a"] and c.want == ["a", "b"]


def test_shelf_after_shortlist_rows():
    shelves = [{"identifier": "custom.collection.1.10", "title": "Because you watched Sample Seed​‌"},
               {"identifier": "custom.collection.1.11", "title": "Movies Picked for You‌​"},
               {"identifier": "movie.recentlyadded", "title": "Recently Added Movies"},
               {"identifier": "custom.collection.1.99", "title": "To watch"}]
    assert w.shelf_after(shelves, "custom.collection.1.99") == "custom.collection.1.11"
    assert w.shelf_after(shelves[2:], "custom.collection.1.99") is None


def test_item_watch_guid():
    assert model.item_from_metadata({"ratingKey": "1", "type": "movie", "title": "A", "guid": "plex://movie/abc"}).watch_guid == "plex://movie/abc"
    ep = {"ratingKey": "5", "type": "episode", "title": "E", "grandparentTitle": "S", "grandparentRatingKey": "3",
          "guid": "plex://episode/e1", "grandparentGuid": "plex://show/s1"}
    assert model.item_from_metadata(ep).watch_guid == "plex://show/s1"
    assert model.item_from_metadata({"ratingKey": "1", "type": "movie", "title": "A", "guid": "local://1"}).watch_guid is None
    assert model.payload({}, [], 0, ["plex://movie/abc"])["watchlist"] == ["plex://movie/abc"]


class FakePlex:
    """Just enough of PlexClient for one pass, recording every write."""

    def __init__(self):
        self.writes = []
        self.library = {   # guid -> copies on the server
            "plex://movie/m1": [{"type": "movie", "ratingKey": "11", "librarySectionID": 1}, {"type": "movie", "ratingKey": "21", "librarySectionID": 2}],
            "plex://show/s1": [{"type": "show", "ratingKey": "41", "librarySectionID": 4, "leafCount": 8, "viewedLeafCount": 2}],
            "plex://movie/m2": [{"type": "movie", "ratingKey": "12", "librarySectionID": 1, "viewCount": 1}],
        }
        self.stored = {}       # collection key -> (library key, [items])
        self.labels_of = {}    # collection key -> its labels
        self.ordered = set()   # collections kept in their own order
        self.on_home = set()   # collections shown on the owner's Home
        self.placed = set()    # shelf identifiers moved to their place
        self.fail = {}         # method -> how many more calls Plex answers with a 504
        self.hang = {}         # method -> how many more calls Plex never answers
        self.meta = {}         # collection key -> what a listing says of it, when not a plain new To watch
        self.lose_create = None    # how the next create's answer goes wrong although Plex makes the collection
        self.late = []         # collections Plex is still making: arrive() puts them there
        self.during_create = None  # something else that happens while Plex is asked to create
        self.next_key = 900

    def put(self, key, items, section="1", labels=(), title=const.WATCHLIST_TITLE, smart="0", added=None):
        """A collection somebody else made."""
        self.stored[key] = (section, list(items))
        self.labels_of[key] = list(labels)
        self.meta[key] = {"title": title, "smart": smart, "addedAt": int(time.time()) if added is None else added}

    def arrive(self):
        for key, entry in self.late:
            self.stored[key] = entry
        self.late = []

    def _listed(self, key):
        return {"ratingKey": key, **self.meta.get(key, {"title": const.WATCHLIST_TITLE, "smart": "0", "addedAt": int(time.time())})}

    async def _answer(self, name):
        if self.hang.get(name, 0) > 0:
            self.hang[name] -= 1
            await asyncio.sleep(3600)
        if self.fail.get(name, 0) > 0:
            self.fail[name] -= 1
            err = Exception(f"Plex 504 on {name}")
            err.status = 504
            raise err

    async def sections(self):
        return [{"key": lib.key, "title": lib.title, "type": lib.type} for lib in LIBS]

    async def by_guid(self, guid):
        return self.library.get(guid, [])

    async def collection_labels(self, section):
        titles = {t for k, (lib, _) in self.stored.items() if lib == section for t in self.labels_of.get(k, [])}
        return [{"key": f"label-{t}", "title": t} for t in sorted(titles)]

    async def collections(self, section, label_id=None):
        await self._answer("collections")
        return [self._listed(k) for k, (lib, _) in self.stored.items()
                if lib == section and (label_id is None or label_id in [f"label-{t}" for t in self.labels_of.get(k, [])])]

    async def collection(self, key):
        await self._answer("collection")
        if key not in self.stored:
            return {}
        return {**self._listed(key), "Label": [{"tag": t} for t in self.labels_of.get(key, [])]}

    async def children(self, key, limit=500):
        await self._answer("children")
        if key not in self.stored:
            err = Exception("gone")
            err.status = 404
            raise err
        return [{"ratingKey": rk, "type": "movie"} for rk in self.stored[key][1]]

    async def create_collection(self, section, media_type, title, machine, keys):
        await self._answer("create_collection")                     # refused: nothing is made
        if self.during_create:
            self.during_create()
        self.next_key += 1
        key = str(self.next_key)
        entry = (section, list(reversed(keys)))                     # pretend Plex ignored the order given
        self.writes.append(("create", section, title, tuple(keys)))
        lost, self.lose_create = self.lose_create, None
        if lost == "late":
            self.late.append((key, entry))
        else:
            self.stored[key] = entry
        if lost in ("504", "late"):
            err = Exception("Plex 504 on create_collection")
            err.status = 504
            raise err
        if lost == "hang":
            await asyncio.sleep(3600)
        if lost == "empty":
            return {}
        if lost == "no key":
            return {"title": title}
        return {"ratingKey": key}

    async def set_labels(self, section, key, labels):
        await self._answer("set_labels")
        self.labels_of[key] = list(labels)
        self.writes.append(("label", key, tuple(labels)))

    async def custom_order(self, key):
        await self._answer("custom_order")
        self.ordered.add(key)
        self.writes.append(("custom_order", key))

    async def move_in_collection(self, key, rk, after=None):
        await self._answer("move_in_collection")
        items = self.stored[key][1]
        items.remove(rk)
        items.insert(0, rk)
        self.writes.append(("move", key, rk))

    async def show_on_home(self, section, key, recommended, own_home, shared_home):
        await self._answer("show_on_home")
        self.on_home.add(key)
        self.writes.append(("home", section, key, recommended, own_home, shared_home))
        return f"custom.collection.{section}.{key}"

    async def shelves(self, section):
        await self._answer("shelves")
        return [{"identifier": "custom.collection.1.5", "title": "Because​"}] if section == "1" else []

    async def move_shelf(self, section, identifier, after=None):
        await self._answer("move_shelf")
        self.placed.add(identifier)
        self.writes.append(("shelf", section, identifier, after))

    async def add_to_collection(self, key, machine, keys):
        self.stored[key][1].extend(keys)
        self.writes.append(("add", key, tuple(keys)))

    async def remove_from_collection(self, key, rk):
        self.stored[key][1].remove(rk)
        self.writes.append(("remove", key, rk))

    async def delete_metadata(self, key):
        await self._answer("delete_metadata")
        self.stored.pop(key, None)
        self.labels_of.pop(key, None)
        self.writes.append(("delete", key))


def _wl(*guids):
    return [{"guid": g, "title": g} for g in guids]


def test_sync_creates_updates_and_deletes(monkeypatch):
    monkeypatch.setattr(w, "WATCHLIST_LOOKUP_GAP_SECONDS", 0)
    plex, state = FakePlex(), w.State()

    # dry run: nothing written
    summary = asyncio.run(w.sync(plex, state, _wl("plex://movie/m1", "plex://show/s1", "plex://movie/m2"), "mid",
                                 ["Movies", "TV Shows"], dry_run=True))
    assert plex.writes == [] and summary["created"] == 2 and summary["rows"] == {"Movies": 1, "TV Shows": 1}

    # first pass: one collection in Movies (m1; m2 is watched), one in TV Shows, labelled, on Home, after Shortlist's rows
    plex, state = FakePlex(), w.State()
    asyncio.run(w.sync(plex, state, _wl("plex://movie/m1", "plex://show/s1", "plex://movie/m2"), "mid", ["Movies", "TV Shows"]))
    creates = [x for x in plex.writes if x[0] == "create"]
    assert creates == [("create", "1", const.WATCHLIST_TITLE, ("11",)), ("create", "4", const.WATCHLIST_TITLE, ("41",))]
    assert ("label", "901", (const.LABEL_WATCHLIST,)) in plex.writes
    assert ("home", "1", "901", False, True, False) in plex.writes
    assert ("shelf", "1", "custom.collection.1.901", "custom.collection.1.5") in plex.writes
    assert ("shelf", "4", "custom.collection.4.902", None) in plex.writes
    assert state.collections == {"1": "901", "4": "902"}

    # a new film on the Watchlist goes in at the front; the show leaves the Watchlist, so TV Shows' collection goes
    plex.library["plex://movie/m3"] = [{"type": "movie", "ratingKey": "13", "librarySectionID": 1}]
    plex.writes.clear()
    asyncio.run(w.sync(plex, state, _wl("plex://movie/m3", "plex://movie/m1"), "mid", ["Movies", "TV Shows"]))
    assert ("add", "901", ("13",)) in plex.writes and ("move", "901", "13") in plex.writes
    assert plex.stored["901"][1] == ["13", "11"]
    assert ("delete", "902") in plex.writes and "4" not in state.collections

    # the collection deleted by hand: found missing, made again
    del plex.stored["901"]
    plex.writes.clear()
    asyncio.run(w.sync(plex, state, _wl("plex://movie/m3", "plex://movie/m1"), "mid", ["Movies"]))
    assert [x[0] for x in plex.writes].count("create") == 1 and plex.stored[state.collections["1"]][1] == ["13", "11"]


# ---- a pass that stops part way through making a new collection ----

ESSENTIAL = ["set_labels", "show_on_home"]                       # how it is found again, and what it is for
LOOKS = ["custom_order", "children", "move_in_collection", "move_shelf", "shelves"]   # its order, its shelf's place


def _pass(plex, state):
    """One pass for two films that both live in Movies."""
    plex.library["plex://movie/m3"] = [{"type": "movie", "ratingKey": "13", "librarySectionID": 1}]
    return w.sync(plex, state, _wl("plex://movie/m3", "plex://movie/m1"), "mid", ["Movies"])


def _run(plex, state):
    """A pass that may fail: the error, or None."""
    try:
        asyncio.run(_pass(plex, state))
    except Exception as err:          # noqa: BLE001
        return err
    return None


def _remembering(disk):
    """The state after a start: what was saved is read back, and changes are saved again."""
    async def save(data):
        disk.clear()
        disk.update(json.loads(json.dumps(data)))

    state = w.State(save=save)
    state.restore(json.loads(json.dumps(disk)))
    return state


def _made(plex, kind):
    return [x[0] for x in plex.writes].count(kind)


def _one_finished_row(plex, state):
    """Movies holds exactly one To watch collection, and it has everything a new one needs."""
    assert len(plex.stored) == 1, f"To watch collections on the server: {sorted(plex.stored)}"
    key = next(iter(plex.stored))
    assert plex.labels_of.get(key) == [const.LABEL_WATCHLIST], "not labelled"
    assert key in plex.ordered, "not in its own order"
    assert key in plex.on_home, "not on Home"
    assert f"custom.collection.1.{key}" in plex.placed, "shelf not moved"
    assert plex.stored[key][1] == ["13", "11"]
    assert state.collections == {"1": key}


@pytest.fixture
def no_gap(monkeypatch):
    monkeypatch.setattr(w, "WATCHLIST_LOOKUP_GAP_SECONDS", 0)


@pytest.mark.parametrize("step", ESSENTIAL + LOOKS)
def test_a_failed_step_is_put_right_by_the_next_pass(no_gap, step):
    plex, state = FakePlex(), w.State()
    plex.fail[step] = 1
    err = _run(plex, state)
    assert (err is not None) == (step in ESSENTIAL), err        # a matter of looks does not fail the pass
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)
    state.scanned_until = 0                              # the daily search finds that one and no other
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)


@pytest.mark.parametrize("step", ESSENTIAL + LOOKS)
def test_a_restart_after_a_failed_step_leaves_one_row(no_gap, step):
    plex, disk = FakePlex(), {}
    plex.fail[step] = 1
    _run(plex, _remembering(disk))
    state = _remembering(disk)
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)
    assert disk == {"unfinished": {}, "creating": {}}


@pytest.mark.parametrize("search_due", [False, True])
def test_when_plex_will_not_delete_either_the_same_collection_is_finished(no_gap, search_due):
    plex, state = FakePlex(), w.State()
    plex.fail = {"set_labels": 2, "delete_metadata": 1}  # still unlabelled, and the next pass fails on it too
    with pytest.raises(Exception, match="504"):
        asyncio.run(_pass(plex, state))
    if search_due:
        state.scanned_until = 0                          # the search cannot see an unlabelled collection
    with pytest.raises(Exception, match="504"):
        asyncio.run(_pass(plex, state))
    if search_due:
        state.scanned_until = 0
    asyncio.run(_pass(plex, state))
    assert _made(plex, "create") == 1
    _one_finished_row(plex, state)
    plex.writes.clear()
    asyncio.run(_pass(plex, state))                      # finished once: a quiet pass writes nothing
    assert plex.writes == []


def test_label_and_delete_both_fail_then_a_restart(no_gap):
    plex, disk = FakePlex(), {}
    plex.fail = {"set_labels": 1, "delete_metadata": 1}
    assert _run(plex, _remembering(disk)) is not None
    state = _remembering(disk)
    asyncio.run(_pass(plex, state))
    assert _made(plex, "create") == 1
    _one_finished_row(plex, state)


def test_an_unfinished_collection_with_nothing_left_to_watch_is_deleted(no_gap):
    plex, state = FakePlex(), w.State()
    plex.fail = {"set_labels": 1, "delete_metadata": 1}
    with pytest.raises(Exception, match="504"):
        asyncio.run(_pass(plex, state))
    asyncio.run(w.sync(plex, state, [], "mid", ["Movies"]))
    assert plex.stored == {} and state.collections == {}
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)


async def _out_of_time(plex, state):
    async with asyncio.timeout(0.2):                     # the coordinator's budget for one pass
        await _pass(plex, state)


async def _cancelled_while(plex, state, still_waiting):
    task = asyncio.ensure_future(_pass(plex, state))
    while still_waiting():                               # an unload or a stop arrives while Plex is being asked
        await asyncio.sleep(0.001)
    task.cancel()
    await task


def test_the_time_budget_running_out_leaves_no_half_made_collection(no_gap):
    plex = FakePlex()
    plex.hang["set_labels"] = 1
    with pytest.raises(TimeoutError):
        asyncio.run(_out_of_time(plex, w.State()))
    assert plex.stored == {}
    state = w.State()
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)


def test_a_cancelled_pass_leaves_no_unlabelled_collection(no_gap):
    plex = FakePlex()
    plex.hang["set_labels"] = 1
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(_cancelled_while(plex, w.State(), lambda: plex.hang["set_labels"]), 5))
    assert plex.stored == {}
    state = w.State()
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)


def test_a_pass_cancelled_after_the_label_is_finished_after_the_restart(no_gap):
    plex, disk = FakePlex(), {}
    plex.hang["show_on_home"] = 1
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(_cancelled_while(plex, _remembering(disk), lambda: plex.hang["show_on_home"]), 5))
    state = _remembering(disk)
    asyncio.run(_pass(plex, state))
    assert _made(plex, "create") == 1
    _one_finished_row(plex, state)


# ---- a create that gets no usable answer, although Plex may have made the collection ----

@pytest.mark.parametrize("lost", ["504", "empty", "no key"])
def test_a_create_whose_answer_is_lost_leaves_one_row(no_gap, lost):
    plex, state = FakePlex(), w.State()
    plex.lose_create = lost
    assert _run(plex, state) is not None
    asyncio.run(_pass(plex, state))
    state.scanned_until = 0
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)


@pytest.mark.parametrize("how", ["budget", "cancel"])
def test_a_pass_stopped_during_the_create_leaves_one_row(no_gap, how):
    plex = FakePlex()
    plex.lose_create = "hang"
    if how == "budget":
        with pytest.raises(TimeoutError):
            asyncio.run(_out_of_time(plex, w.State()))
    else:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(asyncio.wait_for(_cancelled_while(plex, w.State(), lambda: not plex.stored), 5))
    state = w.State()
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)


@pytest.mark.parametrize("restarted", [False, True])
def test_a_lost_create_that_cannot_be_cleared_at_once_is_cleared_later(no_gap, restarted):
    plex, disk = FakePlex(), {}
    state = _remembering(disk)
    plex.lose_create = "504"

    def outage():                                        # the proxy answers 504 to everything from here
        plex.fail["collections"] = 2

    plex.during_create = outage
    assert _run(plex, state) is not None
    plex.during_create = None
    assert _run(plex, _remembering(disk) if restarted else state) is not None    # still down: nothing is made
    assert _made(plex, "create") == 1
    if restarted:
        state = _remembering(disk)
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)


def test_a_collection_plex_finishes_making_late_is_cleared_by_the_next_pass(no_gap):
    plex, state = FakePlex(), w.State()
    plex.lose_create = "late"
    assert _run(plex, state) is not None
    plex.arrive()
    asyncio.run(_pass(plex, state))
    _one_finished_row(plex, state)


MINE = {                                                 # what must never be taken for the lost collection
    "another name": {"title": "To watch later"},
    "another spelling": {"title": "To Watch"},
    "a smart collection": {"smart": "1"},
    "labelled": {"labels": ["family"]},
    "one title fewer": {"items": ["13"]},
    "one title more": {"items": ["13", "11", "12"]},
    "made long ago": {"added": 1600000000},
    "with no date": {"added": 0},
    "in another library": {"section": "2"},
}


@pytest.mark.parametrize("kind", sorted(MINE))
def test_a_failed_create_deletes_only_its_own_collection(no_gap, kind):
    plex, state = FakePlex(), w.State()
    theirs = {"items": ["13", "11"], **MINE[kind]}
    plex.fail["create_collection"] = 1                   # refused: Plex makes nothing

    original = plex._answer

    async def answer(name):
        if name == "create_collection":                  # it appears after the library was listed
            plex.put("555", **theirs)
        await original(name)

    plex._answer = answer
    assert _run(plex, state) is not None
    plex._answer = original
    asyncio.run(_pass(plex, state))
    assert "555" in plex.stored and plex.stored["555"][1] == theirs["items"]
    assert ("delete", "555") not in plex.writes


def test_a_collection_that_was_there_before_the_create_is_never_deleted(no_gap):
    plex, state = FakePlex(), w.State()
    plex.put("555", ["13", "11"])                        # theirs: same name, same titles, no label, made just now
    plex.lose_create = "late"
    assert _run(plex, state) is not None
    asyncio.run(_pass(plex, state))
    assert "555" in plex.stored and ("delete", "555") not in plex.writes


def test_two_alike_are_both_left_alone(no_gap):
    plex, state = FakePlex(), w.State()
    plex.lose_create = "504"
    plex.during_create = lambda: plex.put("555", ["13", "11"])      # no telling which of the two is ours
    assert _run(plex, state) is not None
    plex.during_create = None
    asyncio.run(_pass(plex, state))
    assert "555" in plex.stored and "901" in plex.stored and _made(plex, "delete") == 0


def test_a_create_answered_with_a_collection_that_was_there_is_not_touched(no_gap):
    plex, state = FakePlex(), w.State()
    plex.put("555", ["12"])

    async def create(*args):
        return {"ratingKey": "555"}

    plex.create_collection = create
    assert _run(plex, state) is not None
    assert plex.stored["555"][1] == ["12"] and plex.labels_of["555"] == [] and plex.writes == []


@pytest.mark.parametrize("wanted", [True, False])
def test_a_saved_mark_that_no_longer_names_a_to_watch_collection_is_dropped(no_gap, wanted):
    plex = FakePlex()
    plex.put("555", ["12"], title="Our favourites")      # the key now names something of the user's
    disk = {"unfinished": {"1": {"key": "555", "tries": 0}}, "creating": {}}
    state = _remembering(disk)
    if wanted:
        asyncio.run(_pass(plex, state))
    else:
        asyncio.run(w.sync(plex, state, [], "mid", ["Movies"]))
    assert plex.stored["555"][1] == ["12"] and plex.labels_of["555"] == []
    assert not [x for x in plex.writes if "555" in x]
    assert disk["unfinished"] == {}


def test_nonsense_in_the_saved_state_is_ignored():
    for saved in (None, [], "x", {"unfinished": {"1": "901"}, "creating": {"1": {"want": ["11"]}}},
                  {"unfinished": None, "creating": {"1": {"before": "all", "want": ["11"], "asked": 1}}}):
        state = w.State()
        state.restore(saved)
        assert state.unfinished == {} and state.creating == {}


# ---- steps Plex always refuses ----

@pytest.mark.parametrize("step", ["custom_order", "move_in_collection", "move_shelf", "shelves"])
def test_a_matter_of_looks_that_plex_always_refuses_still_gives_a_row(no_gap, step):
    plex, state = FakePlex(), w.State()
    plex.fail[step] = 99
    for _ in range(const.WATCHLIST_SET_UP_TRIES + 1):
        assert _run(plex, state) is None
    assert _made(plex, "create") == 1 and _made(plex, "delete") == 0
    key = state.collections["1"]
    assert plex.labels_of[key] == [const.LABEL_WATCHLIST] and key in plex.on_home
    assert sorted(plex.stored) == [key] and sorted(plex.stored[key][1]) == ["11", "13"]
    plex.writes.clear()
    assert _run(plex, state) is None and plex.writes == []       # given up on after a few passes


def test_a_home_screen_plex_always_refuses_keeps_the_collection_and_the_other_libraries(no_gap):
    plex, state = FakePlex(), w.State()
    refused = plex.show_on_home

    async def not_in_movies(section, key, *args, **kwargs):
        if section == "1":
            err = Exception("Plex 400 on show_on_home")
            err.status = 400
            raise err
        return await refused(section, key, *args, **kwargs)

    plex.show_on_home = not_in_movies
    both = _wl("plex://movie/m1", "plex://show/s1")
    for _ in range(4):
        with pytest.raises(Exception, match="400"):                 # said every pass, in watch_status
            asyncio.run(w.sync(plex, state, both, "mid", ["Movies", "TV Shows"]))
    assert _made(plex, "create") == 2 and _made(plex, "delete") == 0
    assert state.collections == {"1": "901", "4": "902"} and "902" in plex.on_home
    assert plex.labels_of["901"] == [const.LABEL_WATCHLIST]
    plex.library["plex://movie/m3"] = [{"type": "movie", "ratingKey": "13", "librarySectionID": 1}]
    with pytest.raises(Exception, match="400"):                     # the waiting one is still kept in step
        asyncio.run(w.sync(plex, state, _wl("plex://movie/m3", "plex://movie/m1", "plex://show/s1"), "mid", ["Movies"]))
    assert plex.stored["901"][1] == ["13", "11"]
    plex.show_on_home = refused
    asyncio.run(w.sync(plex, state, _wl("plex://movie/m3", "plex://show/s1"), "mid", ["Movies"]))
    assert "901" in plex.on_home and state.unfinished == {}


def test_a_refused_move_to_the_front_does_not_stop_the_other_libraries(no_gap):
    plex, state = FakePlex(), w.State()
    asyncio.run(w.sync(plex, state, _wl("plex://movie/m1"), "mid", ["Movies"]))
    plex.library["plex://movie/m3"] = [{"type": "movie", "ratingKey": "13", "librarySectionID": 1}]
    plex.fail["move_in_collection"] = 99
    asyncio.run(w.sync(plex, state, _wl("plex://movie/m3", "plex://movie/m1", "plex://show/s1"), "mid", ["Movies"]))
    assert sorted(plex.stored["901"][1]) == ["11", "13"] and "4" in state.collections
