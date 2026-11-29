"""This project is public: nothing from a real server goes into a file git would publish. No browser is started."""
import os
import re
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render_card as rc  # noqa: E402

INVENTED_SERVER_ID = "0123456789abcdef0123456789abcdef01234567"
SAMPLE_PICTURES = {f"tests/out/{name}.png" for name in
                   ("card_compact", "card_panel", "card_phone", "card_sheet", "card_sheet_because", "card_sheet_phone",
                    "module_check")}


def git(*args):
    try:
        return subprocess.run(["git", "-C", rc.ROOT, *args], capture_output=True, text=True, encoding="utf-8", timeout=60)
    except FileNotFoundError:
        pytest.skip("git is not installed")


def publishable():
    """What the next commit of everything would hold: tracked and new files that are there and not ignored."""
    if not os.path.isdir(os.path.join(rc.ROOT, ".git")):
        pytest.skip("not a git checkout")
    listed = git("ls-files", "--cached", "--others", "--exclude-standard").stdout.splitlines()
    return [rel for rel in listed if os.path.isfile(os.path.join(rc.ROOT, rel))]


def test_only_the_sample_pictures_are_in_tests_out():
    extra = [rel for rel in publishable() if rel.startswith("tests/out/") and rel not in SAMPLE_PICTURES]
    assert extra == []


def test_git_ignores_every_other_picture_in_tests_out():
    if not os.path.isdir(os.path.join(rc.ROOT, ".git")):
        pytest.skip("not a git checkout")

    def ignored(rel):
        return git("check-ignore", "--no-index", "-q", rel).returncode == 0

    for rel in ("tests/out/live_watch.png", "tests/out/any_other_name.png", "tests/out/page.html", "research/live/live_watch.png"):
        assert ignored(rel), rel
    for rel in sorted(SAMPLE_PICTURES):
        assert not ignored(rel), rel


def test_the_sample_server_is_invented():
    server = rc.sample_payload()["server"]
    assert server == {"id": INVENTED_SERVER_ID, "name": "Sample Plex Server"}


def test_no_other_server_id_is_in_a_publishable_file():
    found = []
    for rel in publishable():
        if rel.endswith(".png"):
            continue
        with open(os.path.join(rc.ROOT, rel), encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                if any(m != INVENTED_SERVER_ID for m in re.findall(r"(?<![0-9a-fA-F])[0-9a-fA-F]{40}(?![0-9a-fA-F])", line)):
                    found.append(f"{rel}:{number}")              # the place only, never the value
    assert found == []


@pytest.fixture
def launches(monkeypatch):
    """Stand in for the browser: remember that it would have been started, and make no picture."""
    started = []
    monkeypatch.setattr(rc, "BROWSERS", [os.path.abspath(__file__)])
    monkeypatch.setattr(rc.subprocess, "run", lambda command, **kwargs: started.append(command))
    return started


def other_page():
    data = rc.sample_payload()
    data["payload"]["server"] = {"id": "f" * 32, "name": "Somebody's server"}
    return rc.page(data, {"rows": ["continue"]}, 800, None, True)


@pytest.mark.parametrize("rel", ["tests/out/card_panel.png", "tests/out/live_watch.png", "tests/live.png", "live.png",
                                 "dashboard/live.png", "research_notes.png"])
def test_a_picture_of_other_data_is_refused_in_the_public_project(launches, rel):
    with pytest.raises(SystemExit, match="not written"):
        rc.shoot(other_page(), os.path.join(rc.ROOT, *rel.split("/")), 800, 600)
    assert launches == []


def test_where_pictures_may_go(launches, tmp_path):
    allowed = [(other_page(), os.path.join(rc.ROOT, "research", "live", "never_made.png")),
               (other_page(), str(tmp_path / "never_made.png")),
               (rc.page(rc.sample_payload(), {"rows": ["continue"]}, 800, None, True), os.path.join(rc.OUT, "never_made.png"))]
    for html, out in allowed:
        with pytest.raises(SystemExit, match="no screenshot produced"):
            rc.shoot(html, out, 800, 600)
    assert len(launches) == len(allowed)
