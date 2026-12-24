"""The 0.7 look: cover art, fallback tiles, the grid, the Trip numbers and Play."""
from __future__ import annotations

import base64
import itertools
import json
import re
import sys
from datetime import datetime, timedelta, timezone

import pytest

from travelready import launch_tester as lt
from travelready.library import GameEntry
from travelready.textnorm import plain_error
from travelready.ui import art, backend as backend_mod
from travelready.ui.model import Game, Status, Trip, ready_count, steps, tile_status, trip_line

tk = pytest.importorskip("tkinter")

#: A made-up 12x18 JPEG: red above blue.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsL"
    "EBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQU"
    "FBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAASAAwDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcI"
    "CQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRol"
    "JicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ip"
    "qrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAA"
    "AAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLR"
    "ChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaX"
    "mJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEA"
    "PwD50orxL/hIdU/6CV5/3/f/ABo/4SHVP+glef8Af9/8a/VP+Ja82/6GNP8A8Bkf1N/xMDln/QDU/wDAomfRRRX9/n8Qn//Z")

windows = pytest.mark.skipif(sys.platform != "win32", reason="GDI+ is Windows only")


def _put(steam, *parts):
    path = steam.joinpath("appcache", "librarycache", *parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(JPEG)
    return str(path)


# -- finding ------------------------------------------------------------------

@pytest.mark.parametrize("parts, kind", [
    (("7", "library_600x900.jpg"), "tile"),
    (("7", "0f3a", "library_600x900.jpg"), "tile"),
    (("7", "header.jpg"), "tile"),
    (("7", "0f3a", "library_header.jpg"), "tile"),
    (("7", "library_hero.jpg"), "hero"),
    (("7", "0f3a", "header.jpg"), "hero"),
    (("7", "library_600x900.jpg"), "wide"),
])
def test_art_is_found_in_each_layout(tmp_path, parts, kind):
    wanted = _put(tmp_path, *parts)
    assert art.find_art(str(tmp_path), "7", kind) == wanted


def test_the_cover_wins_over_a_header_and_two_folders_down_is_not_searched(tmp_path):
    _put(tmp_path, "7", "header.jpg")
    cover = _put(tmp_path, "7", "ab12", "library_600x900.jpg")
    _put(tmp_path, "8", "a", "b", "library_600x900.jpg")
    assert art.find_art(str(tmp_path), "7", "tile") == cover
    assert art.find_art(str(tmp_path), "8", "tile") == ""


@pytest.mark.parametrize("appid", ["", "..", "7\\..\\..", "nine", "9"])
def test_no_folder_no_art(tmp_path, appid):
    _put(tmp_path, "7", "header.jpg")
    assert art.find_art(str(tmp_path), appid, "tile") == ""
    assert art.find_art("", "7", "tile") == ""


def test_a_huge_or_missing_file_is_not_read(tmp_path, monkeypatch):
    big = tmp_path / "big.jpg"
    big.write_bytes(b"x" * 101)
    monkeypatch.setattr(art, "MAX_BYTES", 100)
    assert art.read_art(str(big)) == b""
    assert art.read_art(str(tmp_path / "gone.jpg")) == b""


# -- decoding -----------------------------------------------------------------

def _pixel(ppm, width, x, y):
    body = ppm.split(b"\n", 3)[3]
    at = (y * width + x) * 3
    return tuple(body[at:at + 3])


@windows
def test_a_jpeg_is_scaled_to_the_tile_the_right_way_round():
    ppm = art.decode(JPEG, 40, 60, "#000000")
    assert ppm.startswith(b"P6\n40 60\n255\n") and len(ppm) == 13 + 40 * 60 * 3
    red, _green, blue = _pixel(ppm, 40, 20, 5)
    assert red > 180 and blue < 80                      # red on top: not BGR, not upside down
    red, _green, blue = _pixel(ppm, 40, 20, 54)
    assert blue > 180 and red < 80


@windows
def test_a_very_different_shape_is_shown_whole_on_the_fill():
    ppm = art.decode(JPEG, 120, 30, "#00ff00")
    assert _pixel(ppm, 120, 2, 15) == (0, 255, 0)


@windows
@pytest.mark.parametrize("data", [b"", b"not a picture", JPEG[:40], b"\xff\xd8" + b"\0" * 500])
def test_a_damaged_picture_is_no_picture(data):
    assert art.decode(data, 40, 60, "#000000") is None


@windows
def test_a_picture_with_too_many_pixels_is_refused(monkeypatch):
    monkeypatch.setattr(art, "MAX_PIXELS", 100)         # the JPEG has 216
    assert art.decode(JPEG, 40, 60, "#000000") is None


# -- on screen ----------------------------------------------------------------

def _open(games=8, steam="", size=(1280, 720)):
    from travelready.ui.demo import DemoBackend, open_window

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.tk.call("tk", "scaling", 96 / 72)
    backend = DemoBackend(games)
    backend.steam = steam
    app = open_window(root, backend, size=size)
    root.update()
    return root, app, backend


def _until(root, ready, seconds=10):
    end = datetime.now() + timedelta(seconds=seconds)
    while not ready():
        assert datetime.now() < end
        root.update()
        root.after(10)


@windows
def test_covers_arrive_in_the_background_and_others_get_a_named_tile(tmp_path):
    _put(tmp_path, "1", "library_600x900.jpg")          # game 1 (Steam) has a cover
    (tmp_path / "appcache" / "librarycache" / "8").mkdir(parents=True)
    (tmp_path / "appcache" / "librarycache" / "8" / "header.jpg").write_bytes(b"broken")
    root, app, _ = _open(steam=str(tmp_path))
    try:
        app.show("games")
        _until(root, lambda: not app.art.busy)
        root.update()
        grid = app.item("games")
        assert len(grid.find_withtag("art")) == 1
        words = [grid.itemcget(i, "text") for i in grid.find_all() if grid.type(i) == "text"]
        assert any(w.startswith("Dune") for w in words)     # EA: a coloured tile with the name
    finally:
        root.destroy()


def test_the_cache_stays_inside_its_budget(monkeypatch):
    root, app, _ = _open(games=0)
    try:
        monkeypatch.setattr(art, "CACHE_BYTES", 3 * 10 * 10 * 4)
        for n in range(8):
            app.art._keep((str(n), "tile", 10, 10, "#000000"), tk.PhotoImage(master=root))
        assert app.art.size <= art.CACHE_BYTES and len(app.art._ready) == 3
    finally:
        root.destroy()


def test_the_grid_moves_predictably_through_a_short_last_row():
    root, app, _ = _open(games=11)
    try:
        app.show("games")
        root.update()
        grid = app.item("games")
        app.set_focus(grid)
        cols = grid.layout()["cols"]
        assert 1 < cols < 11
        app.press("DPAD_LEFT")
        assert grid.index == 0 and app.focused is grid
        for _ in range(20):
            app.press("DPAD_RIGHT")
        assert grid.index == cols - 1                   # the end of the row, not the next one
        for _ in range(10):
            app.press("DPAD_DOWN")
        assert grid.index == 10 and app.focused is grid  # the short row's last tile
        for _ in range((10 // cols)):
            app.press("DPAD_UP")
        assert grid.index == 10 % cols
        app.press("DPAD_UP")
        assert app.focused is not grid                  # off the top, to the buttons
    finally:
        root.destroy()


@pytest.mark.parametrize("games", [0, 1, 11, 150])
@pytest.mark.parametrize("size", [(1280, 720), (1280, 427)])
def test_only_whole_tiles_are_drawn_and_nothing_leaves_the_window(games, size):
    root, app, _ = _open(games, size=size)
    try:
        for screen in ("trip", "games"):
            app.show(screen)
            root.update()
            grid = app.item(screen)
            shape = grid.layout()
            for index in range(min(games, shape["rows"] * shape["cols"])):
                x0, y0, x1, y1 = grid.box(index, shape)
                assert x0 >= 0 and y0 >= 0 and x1 <= grid.winfo_width(), (screen, index)
                assert y1 <= grid.winfo_height(), (screen, index)
            assert grid.winfo_rooty() + grid.winfo_height() <= app.hints.winfo_rooty()
    finally:
        root.destroy()


def test_down_from_the_top_bar_reaches_the_main_button_then_the_grid():
    root, app, _ = _open()
    try:
        app.set_focus(app.item("tab:trip"))
        app.press("DPAD_DOWN")
        assert app.focused.key == "main"
        app.press("DPAD_DOWN")                      # the step cards are between
        assert app.focused.key == "step:3"
        app.press("DPAD_DOWN")
        assert app.focused.key == "trip"
        app.press("DPAD_UP")
        assert app.focused.key.startswith("step:")
    finally:
        root.destroy()


@pytest.mark.parametrize("size", [(1280, 672), (1920, 1025)])
@pytest.mark.parametrize("games", [1, 11, 150])
def test_the_grid_lines_up_with_the_cards_and_uses_the_room(games, size):
    root, app, _ = _open(games, size=size)
    try:
        for screen in ("trip", "games"):
            app.show(screen)
            root.update()
            grid = app.item(screen)
            shape = grid.layout()
            assert grid.winfo_rootx() + grid.box(0, shape)[0] == app.body.winfo_rootx() + px_body(app)
    finally:
        root.destroy()


def test_a_few_games_on_a_big_screen_get_two_rows_of_large_covers(monkeypatch):
    root, app, _ = _open(games=11)
    try:
        app.show("games")
        root.update()
        grid = app.item("games")
        # The size is given here: a build machine's screen is smaller than a 4K window.
        monkeypatch.setattr(grid, "winfo_width", lambda: 1900)
        monkeypatch.setattr(grid, "winfo_height", lambda: 660)
        shape = grid.layout()
        assert shape["rows"] == 2 and shape["rows"] * shape["cols"] >= 11
        assert shape["cover"] > 200                     # one row would leave it half empty
    finally:
        root.destroy()


def px_body(app):
    return int(str(app.body.cget("padx")))


def test_name_store_and_status_are_under_the_picture():
    root, app, _ = _open(games=8)
    try:
        app.show("games")
        root.update()
        grid = app.item("games")
        shape = grid.layout()
        cover_bottom = grid.box(0, shape)[1] + shape["cover"]
        texts = [i for i in grid.find_all() if grid.type(i) == "text"]
        assert texts and shape["cover"]
        x0, y0, x1, y1 = grid.box(0, shape)
        mine = [i for i in texts if x0 <= grid.coords(i)[0] < x1 and y0 <= grid.coords(i)[1] < y1]
        assert [grid.itemcget(i, "text") for i in mine][:2] == ["Dune Courier", "EA"]
        assert all(grid.coords(i)[1] >= cover_bottom for i in mine)
        assert max(grid.bbox(i)[3] for i in mine) <= y1
    finally:
        root.destroy()


def test_trip_names_the_focused_game_in_full():
    root, app, backend = _open()
    try:
        grid = app.item("trip")
        app.set_focus(grid)
        app.press("DPAD_RIGHT")
        name = grid.tiles[grid.index].name
        assert name in _labels(app.body)
    finally:
        root.destroy()


def _labels(widget):
    for child in widget.winfo_children():
        if child.winfo_class() == "Label":
            yield child.cget("text")
        yield from _labels(child)


def test_a_short_window_keeps_covers_on_trip():
    root, app, _ = _open(games=11, size=(853, 427))
    try:
        assert app.item("trip").layout()["cover"] > 0
        assert app.item("trip").tiles[0].name in _labels(app.body)
    finally:
        root.destroy()


def test_apply_says_that_the_file_is_backed_up():
    root, app, _ = _open(size=(1280, 672))
    try:
        app.show("game", "g0")
        root.update()
        found = []

        def walk(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == "Label" and "backed up" in child.cget("text"):
                    found.append(child)
                walk(child)

        walk(app.body)
        assert app.item("apply") and found and found[0].winfo_ismapped()
    finally:
        root.destroy()


def test_play_runs_only_when_pressed():
    root, app, backend = _open()
    try:
        app.show("game", "g0")
        root.update()
        assert app.focused.key == "rehearse"            # never the default button
        assert backend.calls == []
        app.item("play").activate()
        assert backend.calls == [("play", "g0")]
        assert app.focused.key == "dialog:OK"
    finally:
        root.destroy()


# -- Trip numbers -------------------------------------------------------------

def _games():
    return (Game("a", "A", "Steam", Status.PROVEN), Game("b", "B", "Steam", Status.LAUNCHED),
            Game("c", "C", "EA", Status.NEEDS_YOU, "sign in"),
            Game("d", "D", "Epic", Status.NEEDS_YOU, "not prepared yet", auto=True,
                 to_prepare=True))


def test_the_summary_counts_and_the_line_under_it():
    trip = Trip(None, _games(), "prepare", 1, minutes=9)
    assert ready_count(trip.games) == 2
    assert trip_line(trip) == "1 to prepare, about 9 min. 1 needs you. 1 of the ready games is not tried offline yet."
    assert trip_line(Trip(None, _games()[:1], "ready")) == ""
    assert "min" not in trip_line(Trip(None, _games(), "prepare", 1))


#: Every way a game can stand: (status, Prepare sorts it out by itself).
KINDS = [(status, False) for status in Status] + [(Status.NEEDS_YOU, True), (Status.EXPIRES, True)]


@pytest.mark.parametrize("size", range(6))
def test_every_status_mix_adds_up_and_agrees(size):
    for mix in itertools.combinations_with_replacement(KINDS, size):
        games = tuple(Game(str(i), "G", "Steam", status, auto=auto)
                      for i, (status, auto) in enumerate(mix))
        starts = sum(g.auto for g in games)
        line = trip_line(Trip(None, games, "prepare" if starts else "ready", starts))
        said = {what: int(n) for n, what in re.findall(
            r"(\d+) (to prepare|needs? you|expires? too soon|won't work)", line)}
        assert ready_count(games) + sum(said.values()) == size, (mix, line)
        tiles = [tile_status(g)[0][0] for g in games]
        assert said.get("to prepare", 0) == tiles.count("To prepare"), mix
        assert ready_count(games) == tiles.count("Works offline") + tiles.count("Launched online")
        assert "Get ready starts" not in line
        if size:
            assert steps(Trip(None, games, "ready"))[2].detail.startswith(
                f"{ready_count(games)} of {size} ")


def test_what_get_ready_starts_is_said_when_it_is_not_the_to_prepare_number():
    games = (Game("a", "A", "EA", Status.EXPIRES), Game("b", "B", "Steam", Status.NEEDS_YOU, auto=True))
    assert trip_line(Trip(None, games, "prepare", 2, minutes=4)) == (
        "1 to prepare. 1 expires too soon. Get ready starts 2 games, about 4 min.")


def test_a_step_that_cannot_be_checked_is_never_done():
    everything = (Game("a", "A", "Steam", Status.PROVEN),)
    stores, updated, started, offline = steps(Trip(None, everything, "ready"))
    assert (stores.state, updated.state) == ("check", "check")
    assert stores.detail == updated.detail == "Check this yourself"
    assert (started.state, offline.state) == ("done", "done")


def test_the_steps_follow_the_statuses():
    stores, _updated, started, offline = steps(Trip(None, _games(), "prepare", 1))
    assert (stores.state, stores.detail) == ("attention", "1 game asked to sign in")
    assert (started.state, started.detail) == ("attention", "2 of 4 started")
    assert (offline.state, offline.detail) == ("todo", "1 of 4 proven")
    assert [s.state for s in steps(Trip(None, (), "scan"))] == ["check", "check", "todo", "todo"]


def test_status_is_words_and_a_mark_not_only_colour():
    seen = {tile_status(Game("g", "G", "Steam", status))[:2] for status in Status}
    assert len(seen) == len(Status)


def test_the_time_estimate_comes_from_earlier_runs_only(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    assert backend_mod._minutes(["A"]) is None
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def record(name, seconds, status="PASS"):
        return {"name": name, "status": status, "started_at": start.isoformat(),
                "finished_at": (start + timedelta(seconds=seconds)).isoformat()}

    (tmp_path / "history.json").write_text(json.dumps([
        record("A", 300), record("A", 120), record("B", 60), record("C", 9000),
        record("D", 500, lt.STATUS_STOPPED), {"name": "E"}]), encoding="utf-8")
    assert backend_mod._minutes(["A", "B", "New"]) == 5     # 120 + 60 + the middle one, 120
    assert backend_mod._minutes([]) is None


def test_size_comes_from_steams_manifest(tmp_path):
    steamapps = tmp_path / "steamapps"
    game = steamapps / "common" / "Made Up"
    game.mkdir(parents=True)
    (steamapps / "appmanifest_42.acf").write_text('"SizeOnDisk"\t\t"65498251264"', "utf-8")
    entry = GameEntry(name="Made Up", launcher="steam", install_dir=str(game),
                      launch_target="steam://rungameid/42")
    assert backend_mod.size_on_disk(entry) == "61 GB"
    entry.launch_target = "steam://rungameid/43"
    assert backend_mod.size_on_disk(entry) == ""


# -- Play ---------------------------------------------------------------------

def test_play_starts_the_game_and_records_and_closes_nothing(monkeypatch):
    started = []
    monkeypatch.setattr(lt, "_start_process",
                        lambda entry, command: started.append(command) or (None, None, "", ""))
    entry = GameEntry(name="Made Up", launcher="steam", launch_method="uri",
                      launch_target="steam://rungameid/42")
    before = entry.to_dict()
    assert lt.start_for_player(entry) == ""
    assert started == [["steam://rungameid/42"]] and entry.to_dict() == before


@pytest.mark.parametrize("result, words", [
    ((lt.STATUS_NOT_FOUND, r"C:\Users\Someone\game.exe not found"), "was not found"),
    ((lt.STATUS_ACCESS_DENIED, "requires elevation"), "administrator"),
    ((lt.STATUS_UNKNOWN, "boom"), "could not start it"),
])
def test_play_says_why_without_a_path(monkeypatch, result, words):
    monkeypatch.setattr(lt, "_start_process", lambda e, c: (None, None, *result))
    entry = GameEntry(name="Made Up", launch_method="uri", launch_target="steam://rungameid/1")
    said = lt.start_for_player(entry)
    assert words in said and "Someone" not in said


def test_play_without_a_way_to_start_says_so(monkeypatch):
    monkeypatch.setattr(lt, "_start_process", lambda *a: pytest.fail("nothing to start"))
    assert "does not know how" in lt.start_for_player(GameEntry(name="Made Up"))


@pytest.mark.parametrize("error, shown", [
    (PermissionError(13, "Access is denied", r"C:\Users\Someone\a.ini"),
     "Windows did not allow that file to be opened or changed."),
    (OSError(28, "No space left on device", r"D:\x"),
     "The disk is full. Free some space and try again."),
    (ValueError(r"Failed to replace C:\Users\Some One\Docs\options.xml"),
     "Failed to replace options.xml"),
    (ValueError(r"Cannot back up '\\server\share\saves\a.ini': busy"),
     "Cannot back up 'a.ini': busy"),
])
def test_file_errors_are_plain_and_have_no_full_path(error, shown):
    assert plain_error(error) == shown


@pytest.mark.parametrize("size", [(1280, 720), (1280, 427)])
def test_a_very_long_name_pushes_nothing_off_the_game_page(size):
    root, app, _ = _open(size=size)
    try:
        app.show("game", "g6")                  # the longest name in the example data
        root.update()
        for key in ("play", "rehearse", "more"):
            item = app.item(key)
            assert item.button.winfo_width() >= item.button.winfo_reqwidth(), key
            assert item.winfo_rootx() + item.winfo_width() <= (
                root.winfo_rootx() + root.winfo_width()), key
            assert item.winfo_rooty() + item.winfo_height() <= app.hints.winfo_rooty(), key
    finally:
        root.destroy()
