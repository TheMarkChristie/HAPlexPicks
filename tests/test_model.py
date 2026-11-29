"""The pure model: Plex JSON shapes in, rows and items out. Run: python -m pytest tests -q"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _load  # noqa: E402,F401
from custom_components.plex_picks import model as m  # noqa: E402


def movie(rk="1000001", title="Sample Film One", year=2020, **extra):
    md = {
        "ratingKey": rk, "type": "movie", "title": title, "year": year, "summary": "An invented summary.", "tagline": "An invented tagline.",
        "duration": 6000000, "rating": 6.1, "audienceRating": 7.2, "contentRating": "gb/15", "studio": "Sample Studios",
        "thumb": f"/library/metadata/{rk}/thumb/1", "art": f"/library/metadata/{rk}/art/1", "addedAt": 1700000000,
        "Genre": [{"tag": "Action"}, {"tag": "Adventure"}, {"tag": "Comedy"}],
        "Director": [{"tag": "Director A"}],
        "Role": [{"tag": "Actor One", "role": "Part One"}, {"tag": "Actor Two", "role": "Part Two"}],
        "UltraBlurColors": {"topLeft": "111111", "topRight": "222222", "bottomRight": "333333", "bottomLeft": "444444"},
    }
    md.update(extra)
    return md


def episode(rk="2000003", show_rk="2000001", offset=600000, duration=1200000):
    return {
        "ratingKey": rk, "type": "episode", "title": "A Sample Episode", "index": 7, "parentIndex": 2, "grandparentTitle": "Sample Show One",
        "grandparentRatingKey": show_rk, "parentRatingKey": "2000002", "grandparentYear": 2010, "duration": duration, "viewOffset": offset,
        "thumb": f"/library/metadata/{rk}/thumb/1", "grandparentThumb": f"/library/metadata/{show_rk}/thumb/1",
    }


def test_slug_and_labels():
    assert m.slug_from_labels(["shortlist", "shortlist_sampleviewer"]) == "sampleviewer"
    assert m.slug_from_labels(["shortlist"]) is None
    assert m.slug_from_labels(["PMM"]) is None
    assert m.is_shortlist_collection(["shortlist"]) is True
    assert m.is_shortlist_collection(["PMM", "deployarr_managed"]) is False


def test_labels_as_plex_returns_them_in_a_detail_record():
    # Plex title-cases tag names in /library/collections/<id>: seen live on 18 Oct 2026
    assert m.is_shortlist_collection(["Shortlist_sampleviewer", "Shortlist"]) is True
    assert m.slug_from_labels(["Shortlist_sampleviewer", "Shortlist"]) == "sampleviewer"


def test_reasons_from_shortlist_user_rows_and_apply():
    entries = [
        {"collection_id": 1, "slug": "picked", "picks": [
            {"rank": 1, "title": "Sample Film One", "reason": "Because you watched Sample Seed", "rating_key": 1001, "media_type": "movie",
             "collection_slug": "picked", "library": "Movies", "section_key": "1", "seed_title": "Sample Seed", "sources": ["tmdb_similar"], "affinity": 0.8},
            {"rank": 2, "title": "Sample Film Two", "reason": "Popular", "rating_key": 0, "media_type": "movie", "collection_slug": "picked", "library": "Movies",
             "section_key": "1", "seed_title": None, "sources": [], "affinity": 1.0},
        ]},
        {"collection_id": 1, "slug": "picked", "picks": [
            {"rank": 1, "title": "Sample Film One", "reason": "Because you watched Sample Film One (2020) in 4K", "rating_key": 2001, "media_type": "movie",
             "collection_slug": "picked", "library": "4K Movies", "section_key": "2", "seed_title": "Sample Seed", "sources": ["tmdb_similar", "tmdb_discover"], "affinity": 0.6},
        ]},
    ]
    reasons = m.reasons_from_user_rows(entries)
    assert set(reasons) == {"1001", "2001"}          # rating_key 0 is skipped
    assert reasons["1001"]["seed"] == "Sample Seed" and reasons["1001"]["sources"] == ["tmdb_similar"]
    rows = [m.Row(id="c1", kind=m.KIND_PICKED, title="Picked", items=[m.item_from_metadata(movie("1001", "Sample Film One")), m.item_from_metadata(movie("1002", "Sample Film Two"))]),
            m.Row(id="continue", kind=m.KIND_CONTINUE, title="Continue", items=[m.item_from_metadata(movie("1001", "Sample Film One"))])]
    assert m.apply_reasons(rows, reasons) == 1
    first, second = rows[0].items
    assert first.reason == "Because you watched Sample Seed" and first.seed == "Sample Seed" and first.sources == ["tmdb_similar"] and first.affinity == 0.8
    assert second.reason is None
    assert rows[1].items[0].reason is None             # Continue watching is never "explained"
    assert m.apply_reasons(rows, {}) == 0


def test_invisible_signature_is_stripped_from_titles():
    signed = "✨ 4K Movies Picked for You​‌‌​‌"
    assert m.clean_title(signed) == "4K Movies Picked for You"
    assert m.kind_from_title(signed) == m.KIND_PICKED
    assert m.seed_from_title("Because you watched Sample Seed​‌") == "Sample Seed"
    row = m.row_from_collection({"ratingKey": "1", "title": signed}, ["Shortlist", "Shortlist_sample"], [], "4K Movies", "movie")
    assert row.title == "4K Movies Picked for You" and row.slug == "sample" and row.kind == m.KIND_PICKED


def test_kinds_titles_and_seeds():
    assert m.kind_from_title("✨ Movies Picked for You") == m.KIND_PICKED
    assert m.clean_title("✨ Movies Picked for You") == "Movies Picked for You"
    assert m.kind_from_title("Because you watched Sample Seed") == m.KIND_BECAUSE
    assert m.seed_from_title("Because you watched Sample Seed") == "Sample Seed"
    assert m.seed_from_title("Because you watched drama like Sample Seed") == "drama like Sample Seed"
    assert m.seed_from_title("Watch it again") is None
    assert m.kind_from_title("Watch it again") == m.KIND_AGAIN
    assert m.kind_from_title("Popular on this server") == m.KIND_POPULAR
    assert m.kind_from_title("Your requests") == m.KIND_REQUESTS
    assert m.kind_from_title("Halloween frights") == m.KIND_SEASONAL
    assert m.kind_from_title("Something else") == m.KIND_SHORTLIST


def test_movie_item():
    it = m.item_from_metadata(movie(), "4K Movies")
    assert it.rating_key == "1000001" and it.thumb_key == "1000001" and it.art_key == "1000001" and it.play_key == "1000001"
    assert it.title == "Sample Film One" and it.year == 2020 and it.type == "movie"
    assert it.genres == ["Action", "Adventure", "Comedy"] and it.directors == ["Director A"] and it.cast == ["Actor One", "Actor Two"]
    assert it.rating == 6.1 and it.audience_rating == 7.2 and it.content_rating == "gb/15"
    assert it.duration_ms == 6000000 and it.progress is None and it.library == "4K Movies"
    assert it.colors == {"topLeft": "111111", "topRight": "222222", "bottomRight": "333333", "bottomLeft": "444444"}


def test_episode_item_shows_the_show_but_plays_the_episode():
    it = m.item_from_metadata(episode())
    assert it.title == "Sample Show One" and it.type == "episode"
    assert it.thumb_key == "2000001" and it.art_key == "2000001"
    assert it.rating_key == "2000003" and it.play_key == "2000003"
    assert it.subtitle == "S2 E7 · A Sample Episode"
    assert it.year == 2010
    assert abs(it.progress - 600000 / 1200000) < 1e-6


def test_progress_is_clamped_and_optional():
    assert m.item_from_metadata(episode(offset=5000000)).progress == 1.0
    assert m.item_from_metadata(movie(duration=None)).progress is None


def test_row_from_collection_keeps_order_and_slug():
    coll = {"ratingKey": "555", "title": "Because you watched Sample Seed", "summary": "Picked nightly", "updatedAt": 1700000000, "thumb": "/x"}
    children = [movie("1"), movie("2", "Sample Film Two"), movie("3", "Sample Film Three")]
    row = m.row_from_collection(coll, ["shortlist", "shortlist_sample"], children, "Movies", "movie")
    assert row.id == "c555" and row.kind == m.KIND_BECAUSE and row.slug == "sample" and row.seed == "Sample Seed"
    assert row.library == "Movies" and row.library_type == "movie" and row.count == 3 and row.thumb_key == "555"
    assert [i.rating_key for i in row.items] == ["1", "2", "3"]


def test_recent_row_dedupes_episodes_into_their_show():
    md = [episode("1", "100"), episode("2", "100"), movie("3", "Sample Film Three"), {"ratingKey": "4", "type": "season", "title": "Season 3", "parentTitle": "Sample Show Two", "parentRatingKey": "200"}]
    row = m.recent_row(md, limit=10)
    assert row.kind == m.KIND_RECENT
    assert [i.rating_key for i in row.items] == ["100", "3", "200"]
    show = row.items[0]
    assert show.type == "show" and show.play_key == "100" and show.subtitle is None and show.progress is None and show.title == "Sample Show One"
    assert row.items[2].title == "Sample Show Two"


def test_recent_row_limit():
    md = [movie(str(i), f"M{i}") for i in range(30)]
    assert m.recent_row(md, limit=5).count == 5


def test_sort_rows_by_kind_then_library_order():
    rows = [
        m.Row(id="c1", kind=m.KIND_PICKED, title="Picked", library="TV Shows"),
        m.Row(id="recent", kind=m.KIND_RECENT, title="New"),
        m.Row(id="c2", kind=m.KIND_BECAUSE, title="Because", library="Movies"),
        m.Row(id="continue", kind=m.KIND_CONTINUE, title="Continue"),
        m.Row(id="c3", kind=m.KIND_PICKED, title="Picked", library="Movies"),
    ]
    out = m.sort_rows(rows, ["Movies", "TV Shows"])
    assert [r.id for r in out] == ["c2", "continue", "c3", "c1", "recent"]   # Because you watched first


def test_people_payload_and_summary():
    rows = [m.Row(id="c1", kind=m.KIND_PICKED, title="P", slug="sample", count=2, items=[m.item_from_metadata(movie())]),
            m.Row(id="c2", kind=m.KIND_AGAIN, title="A", slug="sample", count=1), m.Row(id="recent", kind=m.KIND_RECENT, title="N")]
    assert m.people_from_rows(rows) == ["sample"]
    p = m.payload({"id": "abc", "name": "Server"}, rows, 1234)
    assert p["people"] == ["sample"] and p["generated_at"] == 1234 and p["server"]["id"] == "abc"
    assert p["rows"][0]["items"][0]["title"] == "Sample Film One"
    s = m.summarise(rows)
    assert s[0] == {"id": "c1", "kind": "picked", "title": "P", "library": None, "slug": "sample", "count": 2}


def test_recent_row_keeps_only_films_and_tv():
    """The server-wide recently added list also has music (an audiobooks library): a TV row cannot play it."""
    md = [{"ratingKey": "9", "type": "album", "title": "An Audiobook", "parentTitle": "Author"},
          {"ratingKey": "10", "type": "track", "title": "Chapter 1"},
          movie(rk="11", title="A Film")]
    row = m.recent_row(md, limit=10)
    assert [i.title for i in row.items] == ["A Film"]

