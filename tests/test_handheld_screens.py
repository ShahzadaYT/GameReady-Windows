"""The handheld screens, driven by controller button names against example data.

Opens real windows; skipped without a display.
"""
from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, timedelta

import pytest

tk = pytest.importorskip("tkinter")


def _open(scaling: float = 96 / 72, games: int = 8):
    from travelready.ui.demo import DemoBackend, open_window

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.tk.call("tk", "scaling", scaling)
    backend = DemoBackend(games)
    app = open_window(root, backend)
    root.update()
    return root, app, backend


@pytest.fixture
def ui():
    root, app, backend = _open()
    yield app, backend
    root.destroy()


def steer(app, key: str) -> None:
    """Reach a control using the D-pad only: breadth-first over the four directions."""
    paths = [[]]
    seen = {app.focused.key}
    start = app.focused
    for path in paths:
        app.set_focus(start)
        for step in path:
            app.press(step)
        if app.focused.key == key:
            return
        for direction in ("DPAD_UP", "DPAD_DOWN", "DPAD_LEFT", "DPAD_RIGHT"):
            app.set_focus(start)
            for step in path + [direction]:
                app.press(step)
            if app.focused.key not in seen:
                seen.add(app.focused.key)
                paths.append(path + [direction])
    raise AssertionError(f"{key} not reachable from {start.key}; reached {sorted(seen)}")


def test_prepare_apply_undo_with_the_controller_only(ui):
    app, backend = ui
    assert app.focused.key == "main"
    assert app.focused.text == "Get ready"
    app.press("A")
    assert backend.calls == [("prepare",)]
    assert app.focused.text == "Rehearse offline"

    app.press("DPAD_DOWN")
    app.press("DPAD_DOWN")                          # past the step cards
    assert app.focused.key == "trip"
    app.press("A")                                  # first row: the worst one
    assert app.screen == "game" and app.game_id == "g0"
    steer(app, "apply")
    app.press("A")
    assert backend.calls[-1] == ("apply", "g0")
    steer(app, "undo")
    app.press("A")
    assert backend.calls[-1] == ("undo", "g0")
    app.press("B")
    assert app.screen == "trip"


def test_every_control_on_every_screen_is_reachable(ui):
    app, _ = ui
    for screen in ("trip", "games", "settings", "game"):
        app.show(screen, "g0")
        for item in list(app._items):
            steer(app, item.key)


def test_x_prepares_and_shoulders_change_screen(ui):
    app, backend = ui
    app.press("X")
    assert backend.calls == [("prepare",)]
    app.press("RB")
    assert app.screen == "games"
    app.press("RB")
    assert app.screen == "settings"
    app.press("RB")
    assert app.screen == "trip"
    app.press("LB")
    assert app.screen == "settings"


def test_dialog_keeps_the_controller_and_b_cancels(ui):
    app, backend = ui
    app.show("settings")
    steer(app, "optimise")
    app.press("A")
    assert app.focused.key == "dialog:Cancel"
    app.press("X")
    app.press("RB")
    app.press("DPAD_DOWN")
    assert app.screen == "settings" and app.focused.key.startswith("dialog:")
    app.press("B")
    assert backend.calls == [] and app.focused.key == "optimise"
    app.press("A")
    steer(app, "dialog:Optimise")
    app.press("A")
    assert backend.calls == [("optimise",)]
    assert app.focused.key == "dialog:OK"           # the result is shown
    app.press("A")


def test_return_date_and_backup_restore_by_controller(ui):
    app, backend = ui
    steer(app, "date")
    app.press("A")
    app.press("A")                                  # starts on "+ 1 day"
    steer(app, "dialog:Save")
    app.press("A")
    assert backend.calls[-1][0] == "set_return_date" and backend.calls[-1][1].day == 15
    app.show("settings")
    steer(app, "backups")
    app.press("DPAD_DOWN")
    app.press("A")
    steer(app, "dialog:Restore")
    app.press("A")
    assert backend.calls[-1] == ("restore_backup", "b1")


def test_blocked_game_has_advice_and_no_apply(ui):
    app, _ = ui
    app.show("game", "g1")
    assert not [i for i in app._items if i.key == "apply"]


def test_progress_is_not_stopped_by_b(ui):
    app, backend = ui
    app.show_progress("Starting Signal Fox", 3, 100)
    app.press("B")
    app.press("RB")
    assert app.screen == "trip" and app.focused.key == "dialog:Stop"
    app.press("A")                                  # asks first
    app.press("DPAD_RIGHT")
    app.press("A")
    assert backend.calls == [("stop",)]
    app.hide_progress()
    assert app.focused.key == "main"


def test_a_failing_action_is_shown_not_swallowed(ui):
    app, backend = ui
    backend.prepare = lambda: (_ for _ in ()).throw(RuntimeError("disk full"))
    app.press("X")
    assert app.focused.key == "dialog:OK"


@pytest.mark.parametrize("scaling", [96 / 72, 144 / 72])
def test_targets_and_text_at_both_scalings(scaling):
    from travelready.ui.widgets import BODY, Button, RowList, px

    root, app, _ = _open(scaling)
    try:
        assert BODY[1] >= 12
        # less than 720: a real window loses height to the title bar and taskbar
        # maxsize: without it a screen smaller than this (CI's) shrinks the window
        root.maxsize(px(root, 1280), px(root, 720))
        root.geometry(f"{px(root, 1280)}x{px(root, 650)}+0+0")
        root.update()
        assert (root.winfo_width(), root.winfo_height()) == (px(root, 1280), px(root, 650))
        for screen in ("trip", "games", "settings", "game"):
            app.show(screen, "g0")
            root.update()
            for item in app._items:
                if isinstance(item, Button):
                    assert item.winfo_height() >= px(root, 44), (screen, item.key)
                    assert item.button.winfo_width() >= item.button.winfo_reqwidth(), item.key
                elif isinstance(item, RowList) and item.on_open:
                    assert item.row_h >= px(root, 44)
                right = item.winfo_rootx() + item.winfo_width()
                bottom = item.winfo_rooty() + item.winfo_height()
                assert right <= root.winfo_rootx() + root.winfo_width(), (screen, item.key)
                assert bottom <= app.hints.winfo_rooty(), (screen, item.key)
    finally:
        root.destroy()


def test_150_games_stay_quick_and_the_last_one_opens():
    root, app, _ = _open(games=150)
    try:
        started = time.perf_counter()
        app.show("games")
        rows = app.item("games")
        app.set_focus(rows)
        cols = rows.layout()["cols"]
        for _ in range(149 // cols):
            app.press("DPAD_DOWN")
        for _ in range(149 % cols):
            app.press("DPAD_RIGHT")
        root.update()
        elapsed = time.perf_counter() - started
        assert rows.index == 149
        assert len(rows.find_all()) < 100           # only the visible tiles are drawn
        assert elapsed < 5, f"{elapsed:.1f}s for 149 moves"
        app.press("A")
        assert app.screen == "game"
        app.press("B")
        assert app.item("games").index == 149       # the place is remembered
    finally:
        root.destroy()


def _texts(app):
    """Every string shown on the current screen, labels and list cells."""
    found, todo = [], [app]
    while todo:
        widget = todo.pop()
        todo.extend(widget.winfo_children())
        if isinstance(widget, (tk.Label, tk.Button)):
            found.append(widget.cget("text"))
        elif hasattr(widget, "rows"):
            found += [cell[0] for row in widget.rows for cell in row]
    return found


def _trip(backend, **changes):
    real = type(backend).trip
    backend.trip = lambda: replace(real(backend), **changes)


@pytest.mark.parametrize("step, call", [("prepare", ("prepare",)),
                                        ("rehearse", ("rehearse", None)),
                                        ("ready", None)])
def test_x_does_exactly_what_the_main_button_does(ui, step, call):
    app, backend = ui
    _trip(backend, next_step=step)
    app.refresh()
    if not call:                                    # "ready" is a line, not a button
        assert app.focused.key == "trip" and "X  " not in app.hints.cget("text")
        app.press("X")
        assert backend.calls == []
        return
    words = app.item("main").text
    hint = app.hints.cget("text")
    assert "X  " not in hint                        # A does it while it has the ring
    assert (f"A  {words}" in hint) == bool(call)
    for button in ("X", "A"):
        backend.calls.clear()
        app.set_focus(app.item("main"))
        app.press(button)
        assert backend.calls == ([call] if call else []), button
        if app._overlay is not None:
            app.press("A")


def test_a_trip_without_a_return_date(ui):
    app, backend = ui
    backend.return_date = None
    app.refresh()
    assert app.item("date").text == "Set return date"
    app.set_focus(app.item("date"))
    app.press("A")
    steer(app, "dialog:Save")
    app.press("A")
    assert backend.calls[-1] == ("set_return_date", date.today())


@pytest.mark.parametrize("saved", [date.today(), date.today() - timedelta(days=30)])
def test_the_return_date_cannot_be_in_the_past(ui, saved):
    app, backend = ui
    backend.return_date = saved
    app.refresh()
    app.set_focus(app.item("date"))
    app.press("A")
    for key in ("dialog:− 1 week", "dialog:− 1 day"):
        app.set_focus(app.item(key))
        app.press("A")
    app.set_focus(app.item("dialog:Save"))
    app.press("A")
    assert backend.calls[-1] == ("set_return_date", date.today())


def _game(backend, *rows, **changes):
    from travelready.ui.model import GamePage, GameSettings

    real = type(backend).game_page

    def page(game_id):
        game = real(backend, game_id).game
        return GamePage(game, GameSettings("balanced", tuple(rows), **changes))

    backend.game_page = page


def test_rows_say_what_the_app_writes_and_what_the_menu_needs(ui):
    from travelready.ui.model import Setting

    app, backend = ui
    _game(backend, Setting("Shadows", "Ultra", "Medium"),
          Setting("Ray tracing", None, "Off", applicable=False),
          Setting("Textures", "High", "High", changed=False))
    app.show("game", "g0")
    table = next(w for w in _walk(app) if getattr(w, "key", "") == "table")
    cells = [[c[0] for c in row] for row in table.rows]
    assert cells == [["Shadows", "Ultra", "Medium", "Will change"],
                     ["Ray tracing", "—", "Off", "Set in the game's menu, if it has it"],
                     ["Textures", "High", "High", "No change"]]
    assert app.item("apply").text == "Apply 1 change"


@pytest.mark.parametrize("row", [dict(applicable=False), dict(changed=False)])
def test_apply_is_not_offered_when_nothing_would_be_written(ui, row):
    from travelready.ui.model import Setting

    app, backend = ui
    _game(backend, Setting("Shadows", "Ultra", "Medium", **row), can_apply=True)
    app.show("game", "g0")
    assert not [i for i in app._items if i.key == "apply"]


def test_blocked_game_shows_the_table_under_the_reason(ui):
    app, _ = ui
    app.show("game", "g1")
    table = next(w for w in _walk(app) if getattr(w, "key", "") == "table")
    assert len(table.rows) > 3
    assert {row[-1][0] for row in table.rows} <= {"Set in the game's menu", "Set in the game's menu, if it has it", "No change"}
    reason = app.backend.game_page("g1").settings.blocked_reason
    assert reason in _texts(app)


def test_settings_still_being_looked_up(ui):
    app, backend = ui
    _game(backend, loading=True)
    app.show("game", "g0")
    assert "Looking up settings…" in _texts(app) + [
        w.empty for w in _walk(app) if getattr(w, "key", "") == "table"]
    assert not [i for i in app._items if i.key == "apply"]


def test_a_long_reason_stays_out_of_the_badge(ui):
    from travelready.ui.model import Game, Status

    long = "The 30-day window ends 09 Jan 2027, before you are back."
    game = Game("g", "Name", "EA", Status.NEEDS_YOU, long)
    assert game.badge == "Needs you"
    app, backend = ui
    real = type(backend).game_page
    backend.game_page = lambda i: replace(real(backend, i), game=game)
    app.show("game", "g0")
    assert long in _texts(app)          # with no explanation, the sentence still shows


def test_only_the_source_the_engine_uses_has_a_switch(ui):
    app, _ = ui
    app.show("settings")
    assert [i.key for i in app._items if i.key.startswith("source:")] == ["source:deckverified"]


def _walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from _walk(child)


@pytest.mark.parametrize("game_id", ["g0", "g1"])
def test_game_page_keeps_setting_rows_on_a_short_screen(game_id):
    """1280x720 real pixels at 150% left the table with a header and no rows."""
    root, app, backend = _open(144 / 72)
    real = backend.game_page
    backend.game_page = lambda i: replace(real(i), settings=replace(
        real(i).settings, advice="Set this in the game's own menu. " * 6))
    try:
        root.geometry("1280x720+0+0")
        app.show("game", game_id)
        root.update()
        app.show("game", game_id)          # laid out again now the size is real
        root.update()
        table = app.item("table") if any(i.key == "table" for i in app._items) else None
        table = table or next(w for w in _walk(app.body) if getattr(w, "key", "") == "table")
        assert table.winfo_height() >= 3 * table.row_h
        steer(app, "notes")
        app.press("A")
        assert app.focused.key == "dialog:OK"
    finally:
        root.destroy()


def _walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from _walk(child)
