"""The To watch rows: Plex's own Watchlist copied into a "To watch" collection in each library that holds one of its
titles, shown on the owner's Plex Home and nowhere else.

Plex keeps the Watchlist on plex.tv, apart from the libraries, so its titles never appear as a row on Home. This module
works out where each title lives on the server and keeps one plain collection per library in line with the list: the
newest additions first, a title gone from the list or watched taken out, a library left with nothing losing its
collection. It imports no Home Assistant code, so the coordinator and tools/watchlist_sync.py run the same thing.

A title held in several libraries (Movies and 4K Movies) goes in one only, so it shows once: the first of the preferred
libraries that holds it, else the first in the server's own order. A film counts as watched once played; a show once
every episode is.

Plex is asked gently, as everywhere in Plex Picks: each title is looked up once and remembered for a day, the
libraries are searched for the collections once a day, and a quiet pass costs a request per collection.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .const import (
    LABEL_WATCHLIST, PLEX_SCHEME, WATCHLIST_CREATE_WINDOW_SECONDS, WATCHLIST_LOOKUP_GAP_SECONDS, WATCHLIST_PLACE_HOURS,
    WATCHLIST_SCAN_HOURS, WATCHLIST_SET_UP_TRIES, WATCHLIST_TITLE,
)

_LOGGER = logging.getLogger(__name__)

ROW_TYPES = ("movie", "show")
_MARKER = re.compile("[​‌‍⁠﻿]")    # Shortlist's invisible title signature


def discover_key(guid: str | None) -> str | None:
    """plex://movie/000000000000000000000001 -> 000000000000000000000001, the key plex.tv's Watchlist actions take.
    Only plex:// guids are on plex.tv; a local or legacy-agent guid has no Watchlist entry."""
    if not isinstance(guid, str) or not guid.startswith(PLEX_SCHEME):
        return None
    key = guid.rstrip("/").rsplit("/", 1)[-1]
    return key or None


def is_watched(md: dict[str, Any]) -> bool:
    """A film once played; a show once every episode is (new episodes make it unwatched again)."""
    if md.get("type") == "show":
        leaves = int(md.get("leafCount") or 0)
        return leaves > 0 and int(md.get("viewedLeafCount") or 0) >= leaves
    return int(md.get("viewCount") or 0) > 0


@dataclass
class Copy:
    section: str        # library key
    rating_key: str
    watched: bool


@dataclass
class Library:
    key: str
    title: str
    type: str           # movie | show


@dataclass
class State:
    """What a pass remembers for the next one. What is unfinished must also outlive a restart: pending() is handed to
    `save` whenever it changes, and restore() takes it back."""
    places: dict[str, tuple[float, list[Copy]]] = field(default_factory=dict)   # guid -> (look again after, copies)
    collections: dict[str, str] = field(default_factory=dict)                   # library key -> To watch collection
    unfinished: dict[str, dict[str, Any]] = field(default_factory=dict)         # library key -> {key, tries}: not set up
    creating: dict[str, dict[str, Any]] = field(default_factory=dict)           # library key -> {before, want, asked}
    scanned_until: float = 0.0                                                  # search the libraries again after
    rows_made: bool = False                     # this house has kept rows: only then may it delete them when switched off
    save: Callable[[dict[str, Any]], Awaitable[None]] | None = None

    def forget_collections(self) -> None:
        self.collections.clear()
        self.scanned_until = 0.0

    def pending(self) -> dict[str, Any]:
        return {"unfinished": {section: dict(mark) for section, mark in self.unfinished.items()},
                "creating": {section: dict(note) for section, note in self.creating.items()},
                **({"rows_made": True} if self.rows_made else {})}

    def restore(self, saved: Any) -> None:
        """Take back what pending() gave. These entries can lead to a delete, so anything not in that shape is dropped."""
        def entries(name: str) -> list[tuple[str, dict[str, Any]]]:
            found = saved.get(name) if isinstance(saved, dict) else None
            return [(str(k), v) for k, v in found.items() if isinstance(v, dict)] if isinstance(found, dict) else []

        self.rows_made = bool(isinstance(saved, dict) and saved.get("rows_made"))
        for section, mark in entries("unfinished"):
            if mark.get("key"):
                self.unfinished[section] = {"key": str(mark["key"]), "tries": int(mark.get("tries") or 0)}
        for section, note in entries("creating"):
            if isinstance(note.get("before"), list) and isinstance(note.get("want"), list) and note["want"] and note.get("asked"):
                self.creating[section] = {"before": [str(k) for k in note["before"]], "want": [str(k) for k in note["want"]],
                                          "asked": int(note["asked"])}

    async def remember(self) -> None:
        if self.save is None:
            return
        try:
            await self.save(self.pending())
        except Exception as err:          # noqa: BLE001  (the pass goes on; only a restart would miss it)
            _LOGGER.warning("What the To watch rows have unfinished could not be saved: %s", err)

    async def finished(self, section: str) -> None:
        if self.unfinished.pop(section, None) is not None:
            await self.remember()


def preferred_order(libraries: list[Library], preferred_names: list[str]) -> list[str]:
    """Library keys in the order a title's copy is chosen from: the preferred names first (as given, any case),
    then every other library in the server's order."""
    by_name = {lib.title.casefold(): lib.key for lib in libraries}
    first = [by_name[n.strip().casefold()] for n in preferred_names if n.strip().casefold() in by_name]
    seen = set(first)
    return first + [lib.key for lib in libraries if lib.key not in seen and not seen.add(lib.key)]


def parse_names(text: str | None) -> list[str]:
    return [n.strip() for n in str(text or "").replace("\n", ",").split(",") if n.strip()]


def choose(copies: list[Copy], order: list[str]) -> Copy | None:
    rank = {key: i for i, key in enumerate(order)}
    ranked = sorted((c for c in copies if c.section in rank), key=lambda c: rank[c.section])
    return ranked[0] if ranked else None


def plan(guids: list[str], places: dict[str, list[Copy]], order: list[str]) -> dict[str, list[str]]:
    """library key -> the rating keys its To watch row should hold, newest on the Watchlist first. Watched titles and
    titles not on the server are left out; each title goes in one library only."""
    rows: dict[str, list[str]] = {}
    for guid in guids:
        copy = choose(places.get(guid) or [], order)
        if copy is None or copy.watched:
            continue
        keys = rows.setdefault(copy.section, [])
        if copy.rating_key not in keys:
            keys.append(copy.rating_key)
    return rows


@dataclass
class Changes:
    """One library's work: what to take out, what to put in, and the order to end in."""
    remove: list[str]
    add: list[str]
    want: list[str]


def changes(want: list[str], current: list[str], watched_now: set[str]) -> Changes:
    """Bring a collection holding `current` (Plex's order) in line with `want`. An item Plex now reports watched is
    taken out even if the remembered place said otherwise."""
    want = [k for k in want if k not in watched_now]
    have, keep = set(current), set(want)
    return Changes(remove=[k for k in current if k not in keep], add=[k for k in want if k not in have], want=want)


def shelf_after(shelves: list[dict[str, Any]], own: str) -> str | None:
    """Where a new To watch shelf goes in a library's shelf list: straight after Shortlist's rows (Mark, 18 Oct 2026:
    Because you watched stays at the top), else at the top (None). Shortlist's rows are told by the invisible marker
    it ends their titles with."""
    after = None
    for shelf in shelves:
        identifier = str(shelf.get("identifier") or "")
        if identifier != own and _MARKER.search(str(shelf.get("title") or "")):
            after = identifier
    return after


def _jitter(guid: str) -> float:
    """Up to two hours, the same for a title every time, so the daily look-ups spread over several passes."""
    return float(zlib.crc32(guid.encode("utf-8")) % 7200)


def _is_to_watch(listed: dict[str, Any]) -> bool:
    """A listing of a plain collection with our name."""
    return listed.get("title") == WATCHLIST_TITLE and str(listed.get("smart") or "0").lower() not in ("1", "true")


async def _delete_unanswered(client: Any, section: str, note: dict[str, Any]) -> bool:
    """A create that gave no usable answer may still have made its collection. That one is deleted and nothing else: it
    was not in the library when it was listed just before the create, Plex dates it to about then, it is a plain
    collection called To watch with no label, it holds exactly the titles asked for, and it is the only one like that."""
    before, want = set(note["before"]), sorted(note["want"])
    found: list[str] = []
    for listed in await client.collections(section):
        key = str(listed.get("ratingKey") or "")
        if not key or key in before or not _is_to_watch(listed):
            continue
        if abs(int(listed.get("addedAt") or 0) - note["asked"]) > WATCHLIST_CREATE_WINDOW_SECONDS:
            continue
        detail = await client.collection(key)
        if not detail or detail.get("Label"):
            continue
        if sorted(str(md.get("ratingKey")) for md in await client.children(key, limit=len(want) + 1)) == want:
            found.append(key)
    if len(found) != 1:
        return False
    await client.delete_metadata(found[0])
    return True


async def _clear_unanswered(client: Any, state: State, section: str) -> None:
    """Straight after such a create. The note stays unless the collection was found and deleted: Plex may be down, or
    still making it, so the next pass looks again before it makes anything."""
    try:
        if await _delete_unanswered(client, section, state.creating[section]):
            state.creating.pop(section, None)
            await state.remember()
    except Exception as err:          # noqa: BLE001  (the failure that brought us here is the one to raise)
        _LOGGER.debug("The library could not be looked through after a failed create: %s", err)


async def _settle(client: Any, state: State, sections: set[str]) -> None:
    """Before anything is made: what an earlier pass left, as far as Plex now shows it. A PlexError leaves the notes
    for the next pass, and nothing is made until they are dealt with."""
    for section in list(state.creating):
        if section in sections:
            await _delete_unanswered(client, section, state.creating[section])
        state.creating.pop(section)
        await state.remember()
    for section, mark in list(state.unfinished.items()):
        listed = await client.collections(section) if section in sections else []
        if not any(str(c.get("ratingKey")) == mark["key"] and _is_to_watch(c) for c in listed):
            if state.collections.get(section) == mark["key"]:     # gone, or no longer what was made: never touched
                state.collections.pop(section)
            await state.finished(section)


async def _looks(what: str, step: Awaitable[Any]) -> bool:
    """A step that only changes how a row looks: a failure is logged and the pass carries on."""
    try:
        await step
    except Exception as err:          # noqa: BLE001  (a cancellation is not an Exception and still gets through)
        _LOGGER.warning("To watch: could not %s (%s); carrying on", what, err)
        return False
    return True


async def _own_order(client: Any, collection: str, want: list[str]) -> None:
    await client.custom_order(collection)
    placed = [str(md.get("ratingKey")) for md in await client.children(collection, limit=500)]
    if placed != want:
        for rk in reversed(want):
            await client.move_in_collection(collection, rk)


async def _to_front(client: Any, collection: str, added: list[str]) -> None:
    for rk in reversed(added):                    # newest on the Watchlist first, so the oldest of them moves first
        await client.move_in_collection(collection, rk)


async def _place_shelf(client: Any, section: str, shelf: str) -> None:
    await client.move_shelf(section, shelf, after=shelf_after(await client.shelves(section), shelf))


async def _finish(client: Any, state: State, section: str, collection: str, want: list[str]) -> None:
    """After the label, the rest of what a new collection needs; every step can be done again. Showing it on the
    owner's Home (and nowhere else) is what it is for: a failure there is raised and it stays unfinished. Its own order
    and its shelf's place are looks: they are tried on WATCHLIST_SET_UP_TRIES passes and then left as they are."""
    ordered = await _looks("keep the collection in the Watchlist's order", _own_order(client, collection, want))
    shelf = await client.show_on_home(section, collection, recommended=False, own_home=True, shared_home=False)
    moved = await _looks("move its shelf after Shortlist's rows", _place_shelf(client, section, shelf))
    mark = state.unfinished[section]
    if not (ordered and moved):
        mark["tries"] += 1
        if mark["tries"] < WATCHLIST_SET_UP_TRIES:
            await state.remember()
            return
    await state.finished(section)


async def _take_back(client: Any, state: State, section: str, collection: str) -> None:
    """Delete a new collection that could not be labelled, so the next pass makes it afresh: without the label no
    search finds it. When Plex will not do that either, it stays unfinished and a later pass finishes it."""
    try:
        await client.delete_metadata(collection)
    except Exception as err:          # noqa: BLE001  (the failure that brought us here is the one to raise)
        _LOGGER.debug("The unlabelled To watch collection %s is still there: %s", collection, err)
        return
    state.collections.pop(section, None)
    await state.finished(section)


async def sync(client: Any, state: State, watchlist: list[dict[str, Any]], machine_id: str,
               preferred: list[str] | None = None, dry_run: bool = False,
               note: Callable[[str], None] | None = None) -> dict[str, Any]:
    """One pass: bring every To watch collection in line with the Watchlist. `client` is a PlexClient; `watchlist` is
    PlexDiscover.watchlist(). With dry_run nothing is written and `note` hears what would be. Returns a summary.
    A PlexError stops the pass and is raised (when it is a new collection that cannot be set up, after the other
    libraries are done); what was learnt so far stays in `state`."""
    say = note or (lambda text: _LOGGER.debug("%s", text))
    now = time.time()
    summary: dict[str, Any] = {"watchlist": len(watchlist), "looked_up": 0, "created": 0, "deleted": 0, "added": 0,
                               "removed": 0, "rows": {}, "not_on_server": []}

    libraries = [Library(str(s.get("key")), str(s.get("title")), str(s.get("type")))
                 for s in await client.sections() if s.get("type") in ROW_TYPES]
    by_key = {lib.key: lib for lib in libraries}
    order = preferred_order(libraries, preferred or [])
    if not dry_run:
        await _settle(client, state, set(by_key))
    failed: Exception | None = None          # a collection that could not be set up: raised once the rest are done

    # where each title lives (looked up once, remembered for a day)
    guids = [str(m.get("guid")) for m in watchlist if discover_key(m.get("guid"))]
    titles = {str(m.get("guid")): str(m.get("title") or m.get("guid")) for m in watchlist}
    for guid in list(state.places):
        if guid not in guids:
            state.places.pop(guid, None)
    for guid in guids:
        hit = state.places.get(guid)
        if hit and now < hit[0]:
            continue
        if summary["looked_up"]:
            await asyncio.sleep(WATCHLIST_LOOKUP_GAP_SECONDS)
        metadata = await client.by_guid(guid)
        copies = [Copy(str(md.get("librarySectionID")), str(md.get("ratingKey")), is_watched(md))
                  for md in metadata if md.get("type") in ROW_TYPES and str(md.get("librarySectionID")) in by_key]
        state.places[guid] = (now + WATCHLIST_PLACE_HOURS * 3600 + _jitter(guid), copies)
        summary["looked_up"] += 1
    places = {guid: state.places[guid][1] for guid in guids if guid in state.places}
    summary["not_on_server"] = [titles[g] for g in guids if not places.get(g)]
    wanted = plan(guids, places, order)

    # where the To watch collections are (every library searched once a day)
    if now >= state.scanned_until:
        found: dict[str, str] = {}
        for lib in libraries:
            label = next((lab for lab in await client.collection_labels(lib.key)
                          if str(lab.get("title") or "").casefold() == LABEL_WATCHLIST), None)
            ours = [] if label is None else await client.collections(lib.key, label_id=str(label.get("key")))
            keys = [str(c.get("ratingKey")) for c in ours]
            pending = state.unfinished.get(lib.key)
            if pending:                      # ours even while it has no label for the search to see
                keys = [pending["key"]] + [k for k in keys if k != pending["key"]]
            if keys:
                found[lib.key] = keys[0]
                for extra in keys[1:]:       # one per library; a second (an interrupted pass) is folded away
                    say(f"delete a second To watch collection in {lib.title} ({extra})")
                    if not dry_run:
                        await client.delete_metadata(extra)
        state.collections = found
        state.scanned_until = now + WATCHLIST_SCAN_HOURS * 3600

    for key in sorted(set(wanted) | set(state.collections), key=lambda k: order.index(k) if k in order else 999):
        lib = by_key.get(key)
        if lib is None:                      # a library that has gone
            state.collections.pop(key, None)
            await state.finished(key)
            continue
        want = wanted.get(key, [])
        collection = state.collections.get(key)
        children: list[dict[str, Any]] | None = None
        if collection:
            try:
                children = await client.children(collection, limit=500)
            except Exception as err:          # noqa: BLE001  (a 404: deleted by hand or by Plex; anything else re-raised)
                if getattr(err, "status", None) != 404:
                    raise
                state.collections.pop(key, None)
                await state.finished(key)
                collection = None

        if collection and children is not None:
            current = [str(md.get("ratingKey")) for md in children]
            watched_now = {str(md.get("ratingKey")) for md in children if is_watched(md)}
            for guid, (until, copies) in state.places.items():     # remember what Plex now says is watched
                for c in copies:
                    if c.rating_key in watched_now:
                        c.watched = True
            work = changes(want, current, watched_now)
            if not work.want:
                say(f"{lib.title}: nothing left to watch; delete the To watch collection")
                if not dry_run:
                    await client.delete_metadata(collection)
                state.collections.pop(key, None)
                await state.finished(key)
                summary["deleted"] += 1
                continue
            for rk in work.remove:
                say(f"{lib.title}: take out {rk}")
                if not dry_run:
                    await client.remove_from_collection(collection, rk)
            if work.add:
                say(f"{lib.title}: put in {len(work.add)}")
                if not dry_run:
                    await client.add_to_collection(collection, machine_id, work.add)
                    await _looks("put the new titles at the front", _to_front(client, collection, work.add))
            summary["removed"] += len(work.remove)
            summary["added"] += len(work.add)
            summary["rows"][lib.title] = len(work.want)
            if not dry_run and state.unfinished.get(key, {}).get("key") == collection:
                try:                                       # kept in step above; now what it still needs
                    await client.set_labels(key, collection, [LABEL_WATCHLIST])
                    await _finish(client, state, key, collection, work.want)
                except Exception as err:          # noqa: BLE001
                    failed = failed or err
            continue

        if not want:
            continue
        say(f"{lib.title}: create To watch with {len(want)}")
        summary["created"] += 1
        summary["added"] += len(want)
        summary["rows"][lib.title] = len(want)
        if dry_run:
            continue
        before = [str(c.get("ratingKey")) for c in await client.collections(key)]
        state.creating[key] = {"before": before, "want": list(want), "asked": int(time.time())}
        try:
            await state.remember()               # noted before Plex is asked: the answer may never come
            created = await client.create_collection(key, lib.type, WATCHLIST_TITLE, machine_id, want)
            collection = str(created.get("ratingKey") or "")
            if not collection or collection in before:
                raise RuntimeError(f"Plex did not return the new To watch collection in {lib.title}")
        except BaseException:          # a failed request, the pass's time budget, or an unload or a stop cancelling it
            await _clear_unanswered(client, state, key)
            raise
        state.creating.pop(key)
        state.collections[key] = collection
        state.unfinished[key] = {"key": collection, "tries": 0}
        try:
            await state.remember()
            await client.set_labels(key, collection, [LABEL_WATCHLIST])
        except BaseException:
            await _take_back(client, state, key, collection)
            raise
        try:
            await _finish(client, state, key, collection, want)
        except Exception as err:          # noqa: BLE001
            failed = failed or err

    if failed:
        raise failed
    return summary


async def remove_rows(client: Any, state: State) -> int:
    """Delete the To watch collections this integration made, when the option is turned off or it is removed: left alone
    they stay on Plex Home for ever, never changing (28 Nov 2026 review, Q6-6). Only a plain collection called To watch
    that carries our label, or one this house made and had not finished labelling. A PlexError is raised with whatever
    is left still noted, so it can be tried again. Returns how many were deleted."""
    gone = 0
    for lib in [s for s in await client.sections() if s.get("type") in ROW_TYPES]:
        key = str(lib.get("key"))
        label = next((lab for lab in await client.collection_labels(key)
                      if str(lab.get("title") or "").casefold() == LABEL_WATCHLIST), None)
        ours = [] if label is None else await client.collections(key, label_id=str(label.get("key")))
        wanted = []
        for listed in ours:
            collection = str(listed.get("ratingKey") or "")
            detail = await client.collection(collection) if collection and _is_to_watch(listed) else {}
            if any(str(x.get("tag") or "").casefold() == LABEL_WATCHLIST for x in (detail or {}).get("Label") or []):
                wanted.append(collection)
        mark = state.unfinished.get(key)
        if mark and mark["key"] not in wanted:
            if any(str(c.get("ratingKey")) == mark["key"] and _is_to_watch(c) for c in await client.collections(key)):
                wanted.append(mark["key"])
        for collection in wanted:
            await client.delete_metadata(collection)
            gone += 1
        state.unfinished.pop(key, None)
        state.creating.pop(key, None)
    state.forget_collections()
    state.places.clear()
    state.rows_made = False
    await state.remember()
    return gone

