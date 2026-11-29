"""The card under Node: it parses, and it comes back by itself after a Home Assistant restart (tests/card_harness.js).
No browser. Skipped when Node is not installed."""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.path.join(HERE, "card_harness.js")
CARD = os.path.join(os.path.dirname(HERE), "custom_components", "plex_picks", "www", "plex-picks-card.js")
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")

SCENARIOS = ["restart_integration_registers_late", "restart_integration_ready", "restart_entry_loads_late",
             "card_made_during_start_up", "off_screen_across_a_restart", "retries_back_off", "off_screen_card_is_quiet"]


def node(*args):
    return subprocess.run([NODE, *args], capture_output=True, text=True, encoding="utf-8", timeout=60)


def test_the_card_parses():
    done = node("--check", CARD)
    assert done.returncode == 0, done.stderr


def test_every_scenario_is_run():
    assert node(HARNESS, "--list").stdout.split() == SCENARIOS


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_card_across_a_restart(scenario):
    done = node(HARNESS, scenario)
    assert done.returncode == 0, done.stderr or done.stdout
