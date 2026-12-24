"""One test for each problem the full audit confirmed."""
from __future__ import annotations

import json
import os
import time
from datetime import date, datetime, timedelta, timezone

import pytest

from travelready import cli, gui_app, launch_tester as lt, offline, prepare_run
from travelready import textnorm
from travelready.ui.widgets import RowList

from test_backend import V040, open_app, press_on, wait, world  # noqa: F401  (fixtures)
from test_handheld_screens import steer, ui  # noqa: F401  (fixture)


def test_a_file_held_open_for_a_moment_is_still_saved(tmp_path, monkeypatch):
    real, tries = os.replace, []

    def busy(a, b):
        tries.append(1)
        if len(tries) < 4:
            raise PermissionError(5, "Access is denied")
        real(a, b)

    monkeypatch.setattr(textnorm.os, "replace", busy)
    textnorm.atomic_write(tmp_path / "f.json", "new")
    assert (tmp_path / "f.json").read_text() == "new"


def words(widget):
    """Every text on screen below ``widget``."""
    found = []
    for child in widget.winfo_children():
        if "text" in child.keys():
            found.append(str(child.cget("text")))
        found.append(words(child))
    return " ".join(found)


def spin(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


def test_one_bad_poll_does_not_end_the_controller(ui):  # noqa: F811
    app, _ = ui

    class Pad:
        calls = 0

        def poll_pressed(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("driver went away")
            return set()

    app.gamepad = Pad()
    app._poll()
    spin(app, 0.5)
    assert app.gamepad.calls > 2
    assert "Something went wrong" in words(app)


def test_one_bad_message_does_not_freeze_the_progress(world, open_app):  # noqa: F811
    app, backend = open_app()
    ran = []
    backend.post(lambda: 1 / 0)
    backend.post(lambda: ran.append(1))
    backend._pump()
    assert ran and "Something went wrong" in words(app)
    assert "ZeroDivision" not in words(app)
    ran.clear()
    backend.post(lambda: ran.append(1))
    spin(app, 0.4)
    assert ran


def test_stop_asks_first_and_says_it_is_stopping(ui):  # noqa: F811
    app, backend = ui
    app.show_progress("[1/100] Signal Fox", 0, 100)
    app.press("A")
    assert ("stop",) not in backend.calls
    assert app.focused.key == "dialog:Keep going"
    app.show_progress("[2/100] Iron Orchard", 1, 100)          # the run goes on meanwhile
    assert app.focused.key == "dialog:Keep going" and "Stop the run?" in words(app)
    app.press("A")
    assert ("stop",) not in backend.calls and app.focused.key == "dialog:Stop"
    app.press("A")
    app.press("B")                                             # B also keeps going
    assert ("stop",) not in backend.calls
    app.press("A")
    steer(app, "dialog:Stop")
    app.press("A")
    assert backend.calls[-1] == ("stop",)
    assert "Stopping after this game" in words(app)
    app.show_progress("Closing Iron Orchard", 1, 100)
    assert "Stopping after this game" in words(app)


def test_a_cut_off_row_can_be_read_in_full(ui):  # noqa: F811
    app, _ = ui
    long = "The settings file could not be found. " * 8 + "END"
    app.choose("Optimise", [("Alpha", "Changed"), ("Beta", long)], columns=(0.0, 0.34))
    app.press("DPAD_DOWN")
    assert long in words(app)


@pytest.mark.skipif(os.name != "nt", reason="Windows mutex")
def test_a_second_copy_does_not_start(world, monkeypatch):  # noqa: F811
    assert gui_app.already_running() is False
    assert gui_app.already_running() is True
    monkeypatch.setattr(gui_app, "show_running", lambda: None)
    monkeypatch.setattr(gui_app.tk, "Tk", lambda: pytest.fail("opened a second window"))
    assert gui_app.launch_gui() == 0


def test_a_backup_of_a_game_no_longer_listed_is_not_restored(world, open_app,  # noqa: F811
                                                            monkeypatch):
    from travelready.optimiser import transaction as tx

    tmp, _, _ = world
    target = tmp / "game.ini"
    target.write_text("old", encoding="utf-8")
    backup = tx.create_backup(str(target), "A game that was removed")
    monkeypatch.setattr(tx, "list_backups", lambda *a: [backup])
    target.write_text("new", encoding="utf-8")
    app, backend = open_app()
    message = backend.restore_backup(backup.backup_path)
    wait(app, lambda: not backend.busy)
    assert "no longer in your list" in message
    assert target.read_text(encoding="utf-8") == "new"


def test_the_same_program_added_twice_is_one_game(world, open_app, monkeypatch):  # noqa: F811
    tmp, _, _ = world
    exe = tmp / "Some Game" / "some.exe"
    app, backend = open_app()
    monkeypatch.setattr(app, "browse", lambda title, then, **kw: then(str(exe)))
    before = len(backend.state.entries)
    backend._add_game()
    app.press("B")
    backend._add_game()
    assert len(backend.state.entries) == before + 1
    assert "already in your list" in words(app)


def test_marked_as_not_started_is_no_longer_proven(world, open_app):  # noqa: F811
    app, backend = open_app()
    identity = backend.state.identities[0]
    entry = identity.best_installation().entry
    entry.online_launch_at = entry.offline_verified_at = lt._now_iso()
    entry.last_result = "PASS"
    marks = dict(backend.actions("game", identity.key))
    marks["Mark: it did not start"]()
    assert offline.evaluate(entry).status == offline.NEEDS_YOU
    assert "FAIL" not in offline.evaluate(entry).reason
    marks["Mark: it started for me"]()
    assert offline.evaluate(entry).status == offline.LAUNCHED


def test_the_return_date_can_be_cleared_from_the_top_bar(world, open_app):  # noqa: F811
    offline.set_trip(return_date=(date.today() + timedelta(days=5)).isoformat())
    app, backend = open_app()
    press_on(app, "date")
    press_on(app, "dialog:No date")
    assert offline.Trip.load().return_date is None


@pytest.mark.parametrize("command", ["status", "report"])
def test_the_command_line_uses_the_five_statuses(world, capsys, command):  # noqa: F811
    assert cli.main([command]) == 0
    out = capsys.readouterr().out
    assert "Needs you" in out and "NOT READY" not in out and "UNTESTED" not in out


def test_a_stop_reason_that_ends_in_a_full_stop_is_not_doubled(world):  # noqa: F811
    run = prepare_run.PrepareRun(planned=["a"], status="interrupted", stop_reason="No internet.")
    assert ".." not in prepare_run.render_run_report(run, [])


def test_errors_are_said_in_plain_words(world, open_app):  # noqa: F811
    _, data, _ = world
    app, backend = open_app()
    backend._task("Restoring", lambda: (_ for _ in ()).throw(KeyError("x")), lambda r: None)
    wait(app, lambda: not backend.busy)
    spin(app, 0.3)
    assert "Restoring did not work" in words(app) and "KeyError" not in words(app)
    (data / "games.json").write_text("{ broken", encoding="utf-8")
    app, backend = open_app()
    spin(app, 0.6)
    assert "could not be read" in words(app) and "Expecting" not in words(app)


class Stick:
    """An XInput stand-in: set ``buttons`` / ``y`` as the hand would."""

    def __init__(self):
        self.buttons = self.y = 0

    def XInputGetState(self, _index, pointer):
        pointer._obj.Gamepad.wButtons = self.buttons
        pointer._obj.Gamepad.sThumbLY = self.y
        return 0


def test_a_held_direction_repeats_and_the_stick_works():
    from travelready.ui import gamepad

    hand, now = Stick(), [0.0]
    pad = gamepad.GamepadPoller(hand, clock=lambda: now[0])
    hand.buttons = gamepad.DPAD_DOWN | gamepad.BTN_A
    assert pad.poll_pressed() == {"DPAD_DOWN", "A"}
    now[0] = 0.2
    assert pad.poll_pressed() == set()
    now[0] = 0.5
    assert pad.poll_pressed() == {"DPAD_DOWN"}          # A never repeats
    now[0] = 0.55
    assert pad.poll_pressed() == set()
    now[0] = 0.65
    assert pad.poll_pressed() == {"DPAD_DOWN"}
    hand.buttons, hand.y = 0, -30000
    assert pad.poll_pressed() == set()                  # still the same direction
    hand.y = 30000
    assert pad.poll_pressed() == {"DPAD_UP"}
    hand.y = 5000                                       # resting drift
    assert pad.poll_pressed() == set()


def test_hints_say_what_the_focused_control_does(ui):  # noqa: F811
    app, _ = ui
    assert "A  Get ready" in app.hints.cget("text")
    app.press("DPAD_DOWN")
    assert "A  Open" in app.hints.cget("text") and "X  Get ready" in app.hints.cget("text")


def test_b_offers_to_close_and_keeping_open_is_the_default(ui):  # noqa: F811
    app, _ = ui
    closed = []
    app.on_close = lambda: closed.append(1)
    app.press("B")
    assert app.focused.key == "dialog:Keep open"
    app.press("A")
    assert not closed
    app.press("B")
    steer(app, "dialog:Close")
    app.press("A")
    assert closed


def test_progress_has_a_place_for_each_thing(ui):  # noqa: F811
    app, _ = ui
    app.show_progress("Preparing", 0, 100)
    app.show_progress("[12/100] Signal Fox", 11, 100)
    app.show_progress("About 40 min left.", 11, 100)
    app.show_progress("Waiting for it to close", 11, 100)
    shown = words(app)
    for text in ("Preparing", "Signal Fox", "12 of 100", "About 40 min left",
                 "Waiting for it to close"):
        assert text in shown, text
    app.hide_progress()


def test_a_rehearsal_says_what_was_proven_and_what_failed(world, open_app,  # noqa: F811
                                                          monkeypatch):
    app, backend = open_app()

    def fake(identities, **kw):
        state = lt.SequentialQueueState(total=2, phase="completed")
        for name, status in (("Alpha Game", "PASS"), ("Beta Quest", "FAIL")):
            entry = next(e for e in backend.state.entries if e.name == name)
            state.completed.append((entry, lt.TestResult(name, "steam", status=status,
                                                         network="offline")))
        return state

    monkeypatch.setattr(prepare_run, "run_rehearsal", fake)
    backend.rehearse(None)
    press_on(app, "dialog:Start")
    wait(app, lambda: not backend.busy)
    spin(app, 0.3)
    shown = words(app)
    rows = [c[0] for i in app._overlay_items if isinstance(i, RowList) for r in i.rows for c in r]
    assert "Proven offline: 1. Did not start: 1." in shown and "Beta Quest" in rows


def test_what_prepare_does_by_itself_is_not_a_warning(world, open_app):  # noqa: F811
    from travelready.ui.model import tile_status, trip_line

    app, backend = open_app()
    by_name = {i.canonical_title: i for i in backend.state.identities}
    alpha = by_name["Alpha Game"].best_installation().entry       # started, not confirmed
    games = {g.name: g for g in backend.trip().games}
    assert not games["Alpha Game"].auto             # Prepare skips what it cannot close
    for entry in backend.state.entries:
        entry.expected_process = "game.exe"
    games = {g.name: g for g in backend.trip().games}
    again, xbox = games["Alpha Game"], games["Beta Quest"]
    assert again.badge == "Launch again" and tile_status(again)[2] == "plain"
    assert xbox.badge == "Needs you: allow Xbox offline" and tile_status(xbox)[2] == "attention"
    assert trip_line(backend.trip()) == (
        "1 to prepare. 1 needs you. Get ready starts 2 games.")
    alpha.last_result = "FAIL"                                     # a failed start wants a look
    failed = next(g for g in backend.trip().games if g.name == "Alpha Game")
    assert failed.badge == "Needs you: last start failed" and not failed.auto
    alpha.last_result = ""
    fresh = next(g for g in backend.trip().games if g.name == "Alpha Game")
    assert fresh.badge == "Not prepared yet" and fresh.auto
    prepare_run.PrepareRun(causes={by_name["Alpha Game"].key: "Sign in to Steam"}).save()
    stuck = next(g for g in backend.trip().games if g.name == "Alpha Game")
    assert stuck.badge == "Needs you: sign in" and not stuck.auto
    report = prepare_run.render_run_report(prepare_run.load_run(), backend.state.identities)
    assert "Needs you: 2" in report


@pytest.mark.parametrize("days_away, auto", [(5, True), (60, False)])
def test_an_expiring_game_is_counted_once(world, open_app, days_away, auto):  # noqa: F811
    from travelready.ui.model import ready_count, trip_line

    offline.set_trip(return_date=(date.today() + timedelta(days=days_away)).isoformat())
    app, backend = open_app()
    entry = next(e for e in backend.state.entries if e.name == "Alpha Game")
    entry.launcher, entry.expected_process = "ea", "game.exe"          # EA: 30 days
    entry.online_launch_at = (datetime.now(timezone.utc) - timedelta(days=29)).isoformat()
    trip = backend.trip()
    alpha = next(g for g in trip.games if g.name == "Alpha Game")
    assert alpha.auto is auto
    targets, _skipped = prepare_run.plan_run(backend.state.identities,
                                             prepare_run.PrepareOptions())
    assert trip.count == len(targets)
    line = trip_line(trip)
    assert ("expires too soon" in line) is not auto
    assert ("1 to prepare" in line) is auto
    assert f"Get ready starts {len(targets)} games" in line          # with the Xbox game
    assert ready_count(trip.games) == 0


def test_battle_net_says_to_try_it_offline():
    from travelready.library import GameEntry

    entry = GameEntry(name="B", launcher="battlenet", online_launch_at=lt._now_iso(),
                      last_result="PASS")
    status = offline.evaluate(entry)
    assert (status.short, status.launch_again) == ("try it offline", False)


def test_a_game_never_started_is_prepared_from_its_page(world, open_app,  # noqa: F811
                                                        monkeypatch):
    offline.set_trip(return_date=(date.today() + timedelta(days=5)).isoformat(),
                     xbox_offline_since=date.today().isoformat())
    app, backend = open_app()
    identity = next(i for i in backend.state.identities if i.canonical_title == "Alpha Game")
    entry = identity.best_installation().entry
    entry.last_result = ""
    app.show("game", identity.key)
    assert app.item("rehearse").text == "Prepare this game"
    assert "Prepare it while you are online." in words(app)
    planned = []
    monkeypatch.setattr(backend, "_plan", lambda only=(): planned.append(list(only)))
    press_on(app, "rehearse")
    assert planned == [[identity.key]]
    entry.online_launch_at, entry.last_result = lt._now_iso(), "PASS"
    app.refresh()
    assert app.item("rehearse").text == "Rehearse offline"


def test_preparing_one_game_keeps_what_is_known_about_the_others(world, open_app):  # noqa: F811
    app, backend = open_app()
    one, other = backend.state.identities[:2]
    prepare_run.PrepareRun(causes={other.key: "Sign in to Epic"}).save()
    run = prepare_run.run_preparation([one], prepare_run.PrepareOptions(), plan=([one], {}),
                                      launcher=lambda *a, **k: None)
    assert run.causes[other.key] == "Sign in to Epic"


def test_b_says_what_the_first_button_says(ui):  # noqa: F811
    app, _ = ui
    app.choose("Trip report", [("line",)], columns=(0.0,), buttons=(("Close", None),))
    assert "B  Close" in app.hints.cget("text")
    app.dialog("Done", "Finished.")
    assert "B  Close" in app.hints.cget("text")
    app.dialog("Sure?", "?", (("Cancel", None), ("Go", None)))
    assert "B  Cancel" in app.hints.cget("text")


def test_games_that_need_you_open_the_first_one(ui):  # noqa: F811
    from dataclasses import replace

    app, backend = ui
    real = type(backend).trip
    backend.trip = lambda: replace(real(backend), next_step="blocked", count=2)
    app.refresh()
    app.set_focus(app.item("main"))
    app.press("A")
    assert app.screen == "game"


def test_every_text_colour_can_be_read():
    from travelready.ui.theme import THEME as t

    def light(colour):
        parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    backs = (t.bg_root, t.bg_sidebar, t.bg_surface, t.bg_surface_alt, t.bg_hover)
    pairs = [(f, b) for f in (t.text_primary, t.text_secondary) for b in backs]
    pairs += [(t.warning, t.bg_surface), (t.warning, t.warning_bg), (t.danger, t.danger_bg),
              (t.success, t.success_bg), (t.accent, t.info_bg), (t.accent_fg, t.accent)]
    for fg, bg in pairs:
        a, b = sorted((light(fg), light(bg)), reverse=True)
        assert (a + 0.05) / (b + 0.05) >= 4.5, (fg, bg)


def test_the_error_log_does_not_name_the_account(ui, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    app, _ = ui
    app.failed(PermissionError(13, "Access is denied", r"C:\Users\Secret Name\a\games.json"))
    app.failed(RuntimeError(r"C:\Users\Secret Name"))
    logged = (tmp_path / "error.log").read_text(encoding="utf-8")
    assert "Secret" not in logged and "<user>" in logged and "games.json" in logged
