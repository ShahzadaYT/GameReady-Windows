"""The window over the real engines, on synthetic v0.4.0 data. Never starts a game."""
from __future__ import annotations

import json
import os
import time
from datetime import date

import pytest

from travelready import anticheat, discovery, environment, gui_app, launch_tester as lt
from travelready import launchers, offline, prepare_run
from travelready.library import GameEntry
from travelready.optimiser import catalog, transaction as tx
from travelready.preferences import Preferences

tk = pytest.importorskip("tkinter")

#: The fields v0.4.0 wrote for a game; nothing added since.
V040 = dict(
    source="steam", exe_path="", launch_method="uri", expected_process="", working_dir="",
    mode="standard", launch_timeout=90, validation_time=10, notes="", origin="auto",
    install_dir="", app_user_model_id="", package_family_name="", verification="auto",
    category_override="game",
)

INI = "[Graphics]\nShadows=ultra\nVSync=true\n"


def _write_data(data, games_root):
    games = [
        dict(V040, id="a", name="Alpha Game", launcher="steam",
             launch_target="steam://rungameid/111", last_result="PASS",
             last_ready="2026-01-01T10:00:00+00:00"),
        dict(V040, id="b", name="Beta Quest", launcher="xbox",
             launch_target="shell:AppsFolder\\Beta_x!App", last_result="",
             last_ready=""),
    ]
    (data / "games.json").write_text(json.dumps(
        {"version": 3, "saved_at": "2026-01-01T10:00:00+00:00", "games": games}),
        encoding="utf-8")
    (data / "gui_settings.json").write_text(json.dumps(
        {"stale_days": 7, "smoke_duration": 10, "scan_folders": [str(games_root)]}),
        encoding="utf-8")


@pytest.fixture
def world(tmp_path, monkeypatch, request):
    """Synthetic data, and every road to a real game, store or network closed."""
    data, local = tmp_path / "data", tmp_path / "local"
    data.mkdir()
    local.mkdir()
    if "first_run" not in request.node.name:
        _write_data(data, tmp_path)
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(data))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr("os.startfile", lambda *a: pytest.fail(f"started {a}"), raising=False)
    for name in ("run_sequential_queue",):
        monkeypatch.setattr(lt, name, lambda *a, **k: pytest.fail("started a game"))
    monkeypatch.setattr(catalog, "fetch_reports", lambda *a, **k: [])
    monkeypatch.setattr(launchers.LauncherAdapter, "launcher_installed", lambda *a, **k: None)
    monkeypatch.setattr(prepare_run, "preflight", lambda: ([], []))
    monkeypatch.setattr(environment, "internet_ok", lambda *a, **k: False)
    return tmp_path, data, local


@pytest.fixture
def open_app(world):
    opened = []

    def open_it():
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            pytest.skip(f"no display: {exc}")
        app = gui_app.build(root)
        opened.append(root)
        root.update()
        return app, app.backend

    yield open_it
    for root in opened:
        root.destroy()


def wait(app, until, seconds: float = 20) -> None:
    end = time.time() + seconds
    while not until():
        assert time.time() < end, "timed out"
        app.backend.drain()
        app.update()
        time.sleep(0.02)


def press_on(app, key: str) -> None:
    app.set_focus(app.item(key))
    app.press("A")


def pick(app, text: str) -> None:
    """Choose a row of the list on screen with the D-pad and A."""
    table = app.item("dialog:list")
    app.set_focus(table)
    wanted = next(i for i, row in enumerate(table.rows) if row[0][0] == text)
    while table.index != wanted:
        app.press("DPAD_DOWN" if wanted > table.index else "DPAD_UP")
    app.press("A")


def rows(app):
    return [[cell[0] for cell in row] for row in app.item("dialog:list").rows]


def test_first_run_is_empty_and_scan_fills_it(world, open_app, monkeypatch):
    _, data, _ = world
    found = GameEntry(name="Found Game", launcher="steam", category_override="game",
                      launch_target="steam://rungameid/5")
    monkeypatch.setattr(discovery, "auto_scan", lambda **k: [found])
    app, backend = open_app()
    assert app.item("main").text == "Scan for games"
    assert app.item("trip").rows == []
    press_on(app, "main")
    wait(app, lambda: not backend.busy and app.focused.key == "dialog:OK")
    app.press("A")
    assert [r[0][0] for r in app.item("trip").rows] == ["Found Game"]
    assert "Found Game" in (data / "games.json").read_text(encoding="utf-8")


def test_v040_data_loads_and_an_old_pass_is_not_upgraded(world, open_app, monkeypatch):
    root_dir, _, _ = world
    seen = {}
    monkeypatch.setattr(discovery, "auto_scan", lambda **k: seen.update(k) or [])
    app, backend = open_app()
    games = {g.name: g for g in backend.library()}
    assert games["Alpha Game"].badge == "Needs you: launch it again"
    assert "not confirmed online" in games["Alpha Game"].explanation
    assert backend.trip().return_date is None
    assert app.item("date").text == "Set return date"
    backend.scan()
    wait(app, lambda: not backend.busy)
    assert seen["custom_folders"] == [str(root_dir)]     # kept from gui_settings.json


def test_prepare_asks_date_and_xbox_then_runs_exactly_the_shown_list(world, open_app,
                                                                     monkeypatch):
    ran = {}

    def fake_plan(identities, options, **_):
        ran["plans"] = ran.get("plans", 0) + 1
        return list(identities), {}

    def fake_run(identities, options, *, plan, on_progress, on_game, stop_event, env):
        ran["planned"] = [i.canonical_title for i in plan[0]]
        on_progress("[1/2] Alpha Game")
        on_game(None)
        return prepare_run.PrepareRun(planned=[i.key for i in plan[0]], status="complete")

    monkeypatch.setattr(prepare_run, "plan_run", fake_plan)
    monkeypatch.setattr(prepare_run, "run_preparation", fake_run)
    app, backend = open_app()
    assert app.item("main").text == "Prepare 2 games"
    app.press("X")
    press_on(app, "dialog:Save")                          # the return date
    assert offline.Trip.load().return_date == date.today()
    press_on(app, "dialog:On from today")                 # Xbox offline permissions
    assert offline.Trip.load().xbox_offline_since
    wait(app, lambda: not backend.busy and app._overlay_kind == "dialog")
    shown = [r[0] for r in rows(app)]
    assert "planned" not in ran                           # nothing starts unasked
    press_on(app, "dialog:Start")
    wait(app, lambda: not backend.busy and app._overlay_kind == "dialog")
    assert ran["planned"] == shown and ran["plans"] == 1
    assert any("TravelReady" in r[0] or r[0] for r in rows(app))
    app.press("B")
    assert app.screen == "trip" and app._overlay is None


def test_an_unfinished_run_is_offered(world, open_app, monkeypatch):
    prepare_run.PrepareRun(planned=["alphagame"], status="interrupted").save()
    app, _ = open_app()
    wait(app, lambda: app._overlay_kind == "dialog")
    assert app.item("dialog:Continue")


def test_settings_apply_and_undo_by_controller(world, open_app, monkeypatch, tmp_path):
    _, _, local = world
    config = local / "Alpha" / "settings.ini"
    config.parent.mkdir()
    config.write_bytes(INI.encode())
    games = tmp_path / "gamefiles"
    games.mkdir()
    (games / "alpha.json").write_text(json.dumps({
        "id": "alpha", "title": "Alpha Game", "store_ids": {"steam": "111"},
        "config": {"path": "%LOCALAPPDATA%\\Alpha\\settings.ini", "format": "ini", "keys": {
            "shadow_quality": {"key": "Shadows", "section": "Graphics",
                               "values": {"medium": "medium", "low": "low",
                                          "ultra": "ultra"}}}}}), encoding="utf-8")
    monkeypatch.setattr(catalog, "GAMES_DIR", games)
    monkeypatch.setattr(anticheat, "assess",
                        lambda *_: anticheat.Assessment(anticheat.CLEAR, "No anti-cheat."))
    prefs = Preferences.load()
    prefs.device_override = "rog_ally_x"
    prefs.save()

    app, backend = open_app()
    app.show("game", "alphagame")
    wait(app, lambda: not backend.game_page("alphagame").settings.loading)
    settings = backend.game_page("alphagame").settings
    assert any(i.key == "apply" for i in app._items), (settings.blocked_reason, settings.rows)
    press_on(app, "apply")
    wait(app, lambda: not backend.busy and any(i.key == "undo" for i in app._items))
    assert "Shadows=medium" in config.read_text()
    assert not [i for i in app._items if i.key == "apply"]     # nothing left to write
    wait(app, lambda: backend.app_settings().backups)
    press_on(app, "undo")
    wait(app, lambda: not backend.busy and any(i.key == "apply" for i in app._items))
    assert config.read_bytes() == INI.encode()

    # Optimise, then put it back from the Settings screen's backup list.
    app.show("settings")
    press_on(app, "optimise")
    press_on(app, "dialog:Optimise")
    wait(app, lambda: not backend.busy and app._overlay_kind == "dialog")
    assert ["Alpha Game", "Changed"] in rows(app)
    app.press("B")
    app.set_focus(app.item("backups"))
    app.press("A")
    press_on(app, "dialog:Restore")
    wait(app, lambda: not backend.busy and app._overlay_kind == "dialog")
    assert config.read_bytes() == INI.encode()


def test_presets_and_the_source_switch_are_saved(world, open_app):
    app, backend = open_app()
    backend.set_default_preset("battery")
    backend.select_preset("alphagame", "performance")
    backend.set_source("deckverified", False)
    prefs = Preferences.load()
    assert (prefs.preset, prefs.game_presets, prefs.deck_verified) == (
        "battery", {"a": "performance"}, False)


def test_hide_count_again_mark_and_remove(world, open_app):
    app, backend = open_app()

    def names():
        return [g.name for g in backend.library()]

    def more(text):
        app.show("game", "alphagame")
        press_on(app, "more")
        pick(app, text)

    more("Mark: it did not start")
    assert backend.library()[0].badge == "Needs you: last start failed"
    more("Forget its results")
    # No program name to close it by, so Prepare will not start it: the user's to sort out.
    assert backend.library()[0].badge == "Needs you: not prepared yet"
    more("It is not a game (hide it)")
    assert app.screen == "games" and names() == ["Beta Quest"]
    press_on(app, "manage")
    pick(app, "Hidden games and other programs")
    pick(app, "Alpha Game")
    app.press("A")
    assert names() == ["Alpha Game", "Beta Quest"]
    more("Remove from the library")
    press_on(app, "dialog:Remove")
    assert names() == ["Beta Quest"]


def test_add_a_game_and_a_folder_without_a_keyboard(world, open_app, monkeypatch):
    tmp, data, _ = world
    game = tmp / "My Folder" / "Gamma"
    game.mkdir(parents=True)
    (game / "gamma.exe").write_bytes(b"MZ")
    monkeypatch.setattr("os.path.expanduser", lambda _p: str(tmp))
    monkeypatch.setattr(discovery, "auto_scan", lambda **k: [])
    app, backend = open_app()
    app.show("games")
    press_on(app, "manage")
    pick(app, "Add one game by its program")
    for step in (str(tmp), "My Folder\\", "Gamma\\", "gamma.exe"):
        pick(app, step)
    app.press("A")
    assert "Gamma" in [g.name for g in backend.library()]
    press_on(app, "manage")
    pick(app, "Add a folder of games")
    pick(app, str(tmp))
    pick(app, "My Folder\\")
    press_on(app, "dialog:Use this folder")
    wait(app, lambda: not backend.busy)
    saved = json.loads((data / "scan_folders.json").read_text(encoding="utf-8"))
    assert str(tmp / "My Folder") in saved


def test_trip_tools_report_device_and_diagnostics(world, open_app, monkeypatch):
    tmp, _, _ = world
    monkeypatch.setattr("os.path.expanduser", lambda _p: str(tmp))
    app, backend = open_app()

    def tool(text):
        app.show("settings")
        press_on(app, "tools")
        pick(app, text)

    tool("Trip report")
    press_on(app, "dialog:Save to a folder")
    pick(app, str(tmp))
    press_on(app, "dialog:Use this folder")
    report = (tmp / "TravelReady trip report.txt").read_text(encoding="utf-8")
    assert "Alpha Game [Steam]" in report
    app.press("A")
    tool("Choose this device")
    pick(app, "ROG Ally X")
    assert Preferences.load().device_override == "rog_ally_x"
    tool("Diagnostics")
    wait(app, lambda: not backend.busy and app._overlay_kind == "dialog", 90)
    assert len(rows(app)) > 3


def test_rehearsal_waits_for_start_and_can_be_stopped(world, open_app, monkeypatch):
    calls = []

    def fake(identities, *, on_progress, on_game, stop_event):
        calls.append(len(identities))
        on_progress("Rehearsing Alpha Game")
        stop_event.wait(10)
        return None

    monkeypatch.setattr(prepare_run, "run_rehearsal", fake)
    app, backend = open_app()
    backend.rehearse(None)
    assert not calls
    press_on(app, "dialog:Start")
    wait(app, lambda: calls and app._overlay_kind == "progress")
    press_on(app, "dialog:Stop")
    wait(app, lambda: not backend.busy)
    assert calls == [2]


def test_starting_a_game_for_sign_in_asks_first(world, open_app):
    app, _ = open_app()
    app.show("game", "alphagame")
    press_on(app, "more")
    pick(app, "Start it now (sign-in check)")
    assert app.focused.key == "dialog:Cancel"
    app.press("B")
    assert app._overlay is None


@pytest.mark.skipif(os.name != "nt", reason="Windows drive letters")
def test_choosing_a_drive_never_waits_for_one_that_is_offline(world, open_app, monkeypatch):
    """Windows can take a minute to answer for a network drive that is not there."""
    app, _ = open_app()
    asked, real = [], os.path.exists
    monkeypatch.setattr("os.path.exists", lambda p: (
        asked.append(p) if str(p).endswith(":\\") else real(p)))
    app.browse("Choose", lambda path: None)
    assert not asked
    assert [os.environ["SystemDrive"] + "\\"] in rows(app)
