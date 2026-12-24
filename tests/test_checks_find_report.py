"""0.7 part 3: the checks before a run, finding games, the problem report and poster tiles."""
from __future__ import annotations

import zipfile

import pytest

from travelready import checks, prepare_run, report
from travelready.library import GameEntry
from travelready.preferences import Preferences
from travelready.ui.model import (Game, Status, Trip, find_games, jump, step_detail, steps)


def steam_game(tmp_path, appid: str, flags=4, name="", **fields) -> GameEntry:
    apps = tmp_path / "steamapps"
    (apps / "common" / appid).mkdir(parents=True, exist_ok=True)
    extra = "".join(f'\t"{k}"\t\t"{v}"\n' for k, v in fields.items())
    if flags is not None:
        (apps / f"appmanifest_{appid}.acf").write_text(
            f'"AppState"\n{{\n\t"appid"\t"{appid}"\n\t"StateFlags"\t\t"{flags}"\n{extra}}}\n',
            encoding="utf-8")
    return GameEntry(name=name or f"Game {appid}", launcher="steam",
                     launch_target=f"steam://rungameid/{appid}",
                     install_dir=str(apps / "common" / appid))


# -- checks --------------------------------------------------------------------

@pytest.mark.parametrize("flags, extra, expected", [
    (4, {}, "ok"),
    (4, {"buildid": "7", "TargetBuildID": "7"}, "ok"),
    (4, {"buildid": "7", "TargetBuildID": "0"}, "ok"),
    (6, {}, "update"),                              # update required
    (1026, {}, "incomplete"),                       # first download: not installed yet
    (1030, {}, "update"),                           # started
    (1048580, {}, "update"),                        # downloading
    (4, {"buildid": "7", "TargetBuildID": "9"}, "update"),
    (36, {}, "incomplete"),                         # files missing
    (132, {}, "incomplete"),                        # files corrupt
    (None, {}, ""),                                 # no manifest: cannot tell
])
def test_what_a_manifest_says(tmp_path, flags, extra, expected):
    assert checks.steam_state(steam_game(tmp_path, "10", flags, **extra)) == expected


def test_a_damaged_manifest_or_another_store_cannot_be_told(tmp_path):
    entry = steam_game(tmp_path, "11")
    checks.manifest_path(entry).write_bytes(b"\x00\xff nonsense")
    assert checks.steam_state(entry) == ""
    assert checks.steam_state(GameEntry(name="X", launcher="xbox")) == ""


@pytest.fixture
def stores(monkeypatch):
    here = {"steam": True, "epic": False, "xbox": None, "gog": True}
    monkeypatch.setattr(checks, "_installed", lambda key: here.get(key, True))
    monkeypatch.setattr(checks, "_steam_signed_in", lambda: True)
    return here


def test_each_store_with_games_is_listed_and_named_games_need_updates(tmp_path, stores):
    games = [steam_game(tmp_path, "1", 6, "Zeta"), steam_game(tmp_path, "2", 6, "Alpha"),
             steam_game(tmp_path, "3", 1026, "Half"), steam_game(tmp_path, "4"),
             GameEntry(name="E", launcher="epic"), GameEntry(name="X", launcher="xbox"),
             GameEntry(name="G", launcher="gog"), GameEntry(name="Folder", launcher="other")]
    found = checks.check(games)
    assert found.updates == ("Alpha", "Zeta") and found.incomplete == ("Half",)
    assert (found.steam_read, found.unread) == (4, 4)
    words = {s.name: (s.state, s.games, s.words) for s in found.stores}
    assert words == {
        "Steam": (checks.SIGNED_IN, 4, "Installed, signed in"),
        "Epic": (checks.MISSING, 1, "Not installed"),
        "Xbox": (checks.CHECK, 1, "Could not check. Open Xbox and check"),
        "GOG": (checks.NO_SIGN_IN, 1, "No sign-in needed to play")}


def test_a_store_that_fails_to_answer_hides_no_other(monkeypatch):
    def installed(key):
        if key == "epic":
            raise OSError("registry")
        return True

    monkeypatch.setattr(checks, "_installed", installed)
    found = checks.check([GameEntry(name="E", launcher="epic"),
                          GameEntry(name="U", launcher="ubisoft")])
    assert [(s.name, s.words) for s in found.stores] == [
        ("Epic", "Could not check. Open Epic and check"),
        ("Ubisoft", "Installed. Open Ubisoft and check")]


def test_the_warning_before_a_run_names_the_games(tmp_path):
    games = [steam_game(tmp_path, str(n), 6, f"G{n}") for n in range(1, 8)]
    text = checks.update_warning(games + [steam_game(tmp_path, "9", 4, "Fine")])
    assert "G1, G2, G3, G4, G5 and 2 more" in text and "Fine" not in text
    assert "undo" in text
    assert checks.update_warning([steam_game(tmp_path, "9")]) == ""


def test_low_disk_and_battery_warn_and_do_not_block(monkeypatch):
    from travelready import environment

    monkeypatch.setattr(environment, "on_charger", lambda: False)
    monkeypatch.setattr(environment, "battery_percent", lambda: 35)
    monkeypatch.setattr(environment, "restart_waiting", lambda: False)
    monkeypatch.setattr(prepare_run.shutil, "disk_usage",
                        lambda _p: type("U", (), {"free": 300 * 1024 ** 2})())
    blockers, warnings = prepare_run.preflight()
    assert blockers == []
    text = " ".join(warnings)
    assert "battery is at 35%" in text and "Only 300 MB is free" in text


def test_a_data_folder_that_cannot_be_written_is_said_before_the_run(monkeypatch):
    def refuse(*_a, **_k):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(prepare_run, "atomic_write", refuse)
    assert any("cannot save in its data folder" in w for w in prepare_run.preflight()[1])


def game(name="A", store="Steam", status=Status.PROVEN, **kw) -> Game:
    return Game(name, name, store, status, **kw)


def trip(*games, found=None) -> Trip:
    return Trip(None, tuple(games), "ready", checks=found)


def store(name, state, games=1):
    return checks.StoreCheck(name, games, state, "words")


def test_a_step_is_done_only_with_evidence():
    signed = checks.Checks((store("Steam", checks.SIGNED_IN), store("GOG", checks.NO_SIGN_IN)))
    assert steps(trip(game(), found=signed))[0].state == "done"
    unsure = checks.Checks((store("Steam", checks.SIGNED_IN), store("Epic", checks.CHECK)))
    assert (steps(trip(game(), found=unsure))[0].state,
            steps(trip(game(), found=unsure))[0].detail) == ("check", "Open Epic and check")
    gone = checks.Checks((store("Epic", checks.MISSING),))
    assert steps(trip(game(), found=gone))[0].detail == "Epic is not installed"
    # Manifests say what Steam last heard: never "done", however clean they read.
    clean = checks.Checks((store("Steam", checks.SIGNED_IN),), steam_read=3)
    assert steps(trip(game(), found=clean))[1].state == "check"
    assert steps(trip(game(), found=clean))[1].detail == "Steam shows none waiting"
    for found in (None, checks.Checks()):
        assert [s.state for s in steps(trip(game(), found=found))[:2]] == ["check", "check"]


def test_a_card_opens_names_and_what_to_do():
    found = checks.Checks(updates=("Alpha",), incomplete=("Beta",), steam_read=2)
    detail = step_detail(1, trip(game(), found=found))
    assert detail.rows == (("Alpha", "Update waiting in Steam"), ("Beta", "Not fully installed"))
    assert detail.action == "check" and "Get ready" in detail.message
    new = game("New", status=Status.NEEDS_YOU, auto=True, to_prepare=True)
    detail = step_detail(2, trip(game(), new))
    assert detail.rows == (("New", "To prepare"),) and detail.action == "prepare"
    assert step_detail(3, trip(game(status=Status.LAUNCHED))).action == "rehearse"
    assert step_detail(3, trip(game())).rows == ()
    assert "Scan" in step_detail(2, trip()).message


# -- finding games -------------------------------------------------------------

LIBRARY = [
    game("Élan", "Steam", Status.PROVEN), game("elden Path", "Xbox", Status.NEEDS_YOU),
    game("7 Stars", "Epic", Status.LAUNCHED), game("Zulu", "EA", Status.EXPIRES),
    game("Ōkami 大神", "Steam", Status.WONT_WORK), game("Забег", "GOG", Status.PROVEN),
]


def names(found):
    return [g.name for g in found]


def test_search_ignores_case_and_accents_and_reads_other_scripts():
    assert names(find_games(LIBRARY, "el")) == ["Élan", "elden Path"]
    assert names(find_games(LIBRARY, "ELAN")) == ["Élan"]
    assert names(find_games(LIBRARY, "大神")) == ["Ōkami 大神"]
    assert names(find_games(LIBRARY, "забег")) == ["Забег"]
    assert find_games(LIBRARY, "nothing") == []


def test_sort_and_both_filters():
    assert names(find_games(LIBRARY))[:4] == ["7 Stars", "Élan", "elden Path", "Ōkami 大神"]
    assert names(find_games(LIBRARY, sort="status"))[0] == "elden Path"
    assert [g.store for g in find_games(LIBRARY, sort="store")] == sorted(
        (g.store for g in LIBRARY), key=str.casefold)
    assert names(find_games(LIBRARY, store="Steam")) == ["Élan", "Ōkami 大神"]
    assert names(find_games(LIBRARY, store="Steam", status="Works offline")) == ["Élan"]


def test_jump_goes_to_the_next_letter_and_round_again():
    shown = find_games(LIBRARY)             # 7, E, E, O, Z, Cyrillic
    seen, index = [], 0
    for _ in range(6):
        index = jump(shown, index, "name")
        seen.append(shown[index].name)
    assert seen == ["Élan", "Ōkami 大神", "Zulu", "Забег", "7 Stars", "Élan"]
    assert jump([], 0, "name") == 0
    assert jump([game()], 0, "name") == 0


# -- finding games, on screen ---------------------------------------------------

tk = pytest.importorskip("tkinter")


@pytest.fixture
def app():
    from test_handheld_screens import _open

    root, app, backend = _open(games=150)
    app.show("games")
    root.update()
    yield app, backend
    root.destroy()


def tiles(app):
    return [t.name for t in app.item("games").tiles]


def test_search_by_controller_then_by_keyboard(app):
    from test_handheld_screens import steer

    app, backend = app
    app.set_focus(app.item("search"))
    app.press("A")
    assert app._overlay_kind == "search" and app.focused.key == "type:A"
    for letter in "FOX":
        steer(app, f"type:{letter}")
        app.press("A")
    app.press("B")
    assert app._overlay is None and app.search == "fox"
    assert tiles(app) and all("Fox" in name for name in tiles(app))
    assert app.focused.key == "games"
    app.search_games()
    app.press("X")                      # the controller's X deletes
    app._key("Y", "y")                  # a typed y is a letter, not the controller's Y
    app._typed(type("E", (), {"char": "z"})())
    assert app.search == "foyz"
    app.press("Y")                      # the controller's Y is a space
    assert app.search == "foyz "
    app.press("B")
    assert tiles(app) == []
    app.search_games()
    steer(app, "dialog:Clear")
    app.press("A")
    app.press("B")
    assert len(tiles(app)) == 150


def test_sort_and_filter_are_remembered(app):
    app, backend = app
    for button, row in (("sort", "Store"), ("filter", "Store: Steam"),
                        ("filter", "Status: To prepare")):
        app.set_focus(app.item(button))
        app.press("A")
        table = app.item("dialog:list")
        wanted = next(i for i, r in enumerate(table.rows) if r[0][0] == row)
        while table.index != wanted:
            app.press("DPAD_DOWN")
        app.press("A")
    assert backend.shown == ("store", "Steam", "To prepare")
    assert tiles(app) and {t.store for t in app.item("games").tiles} == {"Steam"}
    assert app.item("filter").text == "Show: Steam + To prepare"
    assert "Y  Next store" in app.hints.cget("text")


def test_y_jumps_to_the_next_letter(app):
    app, _ = app
    grid = app.item("games")
    first = tiles(app)[0][0]
    app.press("Y")
    assert app.focused is grid and grid.tiles[grid.index].name[0] != first


def test_the_view_is_saved_with_the_preferences():
    from travelready.ui.backend import EngineBackend

    backend = EngineBackend()
    backend.set_view("status", "Epic", "Needs you")
    assert EngineBackend().view() == ("status", "Epic", "Needs you")
    assert Preferences.load().games_store == "Epic"


def test_a_step_card_opens_with_a_click_and_with_a():
    from test_handheld_screens import _open

    root, app, backend = _open()
    try:
        card = app.item("step:1")
        app.set_focus(card)
        app.press("A")
        assert app._overlay_kind == "dialog" and "Signal Fox" in str(
            [r for r in app.item("dialog:list").rows])
        app.press("B")
        root.update()
        label = app.item("step:0").winfo_children()[0]
        label.event_generate("<ButtonRelease-1>", x=2, y=2, rootx=label.winfo_rootx() + 2,
                             rooty=label.winfo_rooty() + 2)
        root.update()
        assert app._overlay_kind == "dialog"
        app.press("B")
        assert app.focused.key == "step:0"
    finally:
        root.destroy()


@pytest.mark.parametrize("width, height, scaling, poster", [
    (1920, 1027, 2.0, True),        # 3840x2054 at 200%
    (1280, 672, 1.5, False),        # the handheld: as before
])
def test_large_windows_keep_the_poster_shape(width, height, scaling, poster):
    from travelready.ui import tiles as module
    from test_handheld_screens import _open

    root, app, _ = _open(scaling=scaling * 96 / 72, games=150)
    try:
        root.geometry(f"{int(width * scaling)}x{int(height * scaling)}+0+0")
        for screen in ("games", "trip"):
            app.show(screen)
            root.update()
            shape = app.item(screen).layout()
            if root.winfo_height() <= module.LARGE * scaling and poster:
                pytest.skip("this display is too small for the window")
            if poster:
                assert shape["w"] / shape["cover"] <= 2 / 3 + 0.01, shape
            else:                           # the handheld's layout is what it was
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(module, "LARGE", 10 ** 6)
                    assert shape == app.item(screen).layout()
    finally:
        root.destroy()


# -- the problem report ----------------------------------------------------------

PLANTED = {
    "Windows user name": "zelda.fanatic",
    "computer name": "ZELDAS-ALLY",
    "account name": "DragonSlayer99",
    "SID": "S-1-5-21-1111111111-2222222222-3333333333-1001",
    "Steam ID": "76561198000000001",
    "Steam ID 3": "[U:1:39999999]",
    "GUID": "0f8fad5b-d9cb-469f-a165-70867728950e",
    "e-mail": "zelda@example.org",
    "serial": "R9N0CX123456789A",
    "hardware address": "a4:5e:60:c2:11:9f",
    "personal folder": "Zeldas Secret Games",
    "share": "nas-of-zelda",
    "company": "Hyrule Ltd",
}


@pytest.fixture
def planted(monkeypatch, tmp_path):
    monkeypatch.setenv("USERNAME", PLANTED["Windows user name"])
    monkeypatch.setenv("COMPUTERNAME", PLANTED["computer name"])
    monkeypatch.setenv("USERDOMAIN", PLANTED["computer name"])
    monkeypatch.setenv("USERPROFILE", r"C:\Users\zelda.fanatic")
    monkeypatch.setenv("OneDrive", rf"C:\Users\zelda.fanatic\OneDrive - {PLANTED['company']}")
    monkeypatch.setattr(report, "_display_name", lambda: "")
    monkeypatch.setattr(report, "_steam_login", lambda: "")
    p = PLANTED
    return "\n".join((
        rf"Data folder: C:\Users\{p['Windows user name']}\AppData\Local\TravelReady",
        f"On {p['computer name']} for {p['Windows user name']}",
        f"account name: {p['account name']}",
        f"owner={p['SID']}; {p['Steam ID']} {p['Steam ID 3']} id {p['GUID']}",
        f"mail {p['e-mail']}, Serial Number: {p['serial']}, mac {p['hardware address']}",
        rf"Watching install folder: D:\{p['personal folder']}\Elden Ring",
        rf"Watching install folder: D:/{p['personal folder']}/Elden Ring",
        rf"error: '\\{p['share']}\saves\a.ini' busy",
        r'File "C:\\Users\\zelda.fanatic\\code\\run.py", line 3',
        f"OneDrive - {p['company']}",
        "Testing 'Elden Ring' [steam]; steam://rungameid/1245620 2026-12-24T10:00:00",
    ))


def test_the_report_removes_every_planted_identifier(planted):
    clean = report.redact(planted)
    for what, value in PLANTED.items():
        assert value.lower() not in clean.lower(), what
    assert "Users" not in clean and "D:" not in clean
    # What says what broke stays.
    for kept in ("Elden Ring", "run.py", "a.ini", "steam://rungameid/1245620",
                 "2026-12-24T10:00:00", "line 3"):
        assert kept in clean, kept


def test_the_zip_holds_exactly_the_shown_text_and_no_library(planted, tmp_path, monkeypatch):
    from travelready import doctor
    from travelready.apppaths import data_file

    monkeypatch.setattr(doctor, "run_doctor",
                        lambda **_k: type("R", (), {"describe": lambda _s: planted})())
    data_file("launch.log").write_text(planted + "\n", encoding="utf-8")
    data_file("games.json").write_text('{"games": [{"name": "Hidden Title"}]}',
                                       encoding="utf-8")
    data_file("preferences.json").write_text('{"preset": "battery"}', encoding="utf-8")
    prepare_run.PrepareRun(planned=["k"], skipped={"k": planted},
                           status="interrupted").save()
    files = report.build("ROG Xbox Ally X", [])
    assert sorted(files) == ["about.txt", "diagnostics.txt", "last-run.txt", "launch.log"]
    out = tmp_path / "out"
    out.mkdir()
    first, second = report.save(files, str(out)), report.save(files, str(out))
    assert first != second and not list(out.glob("*.tmp"))
    with zipfile.ZipFile(first) as archive:
        saved = {n: archive.read(n).decode("utf-8") for n in archive.namelist()}
    assert saved == files
    everything = "\n".join(saved.values()).lower()
    for what, value in PLANTED.items():
        assert value.lower() not in everything, what
    assert "hidden title" not in everything and "battery" not in everything


def test_a_part_that_cannot_be_collected_is_said_and_the_rest_is_saved(monkeypatch):
    from travelready import doctor

    def broken(**_k):
        raise OSError("no")

    monkeypatch.setattr(doctor, "run_doctor", broken)
    assert "could not be collected" in report.build("d", [])["diagnostics.txt"]


def test_long_lines_are_shown_whole():
    lines = report.lines_of("a " * 200 + "\n\nend", width=40)
    assert max(map(len, lines)) <= 40 and "".join(lines).count("a") == 200 and lines[-1] == "end"


def test_a_changed_list_starts_at_its_first_game(app):
    app, backend = app
    app.set_focus(app.item("games"))
    app.item("games").select(120)
    app.search_games()
    app._search_show("fox")
    app._close_search()
    assert app.item("games").index == 0
    app.item("games").select(10)
    app.pick_sort()
    app.press("DPAD_DOWN")
    app.press("A")
    assert app.item("games").index == 0


def test_every_settings_button_is_in_view_on_a_low_screen():
    from test_handheld_screens import _open

    root, app, _ = _open(scaling=2.0, games=3)
    try:
        root.geometry("1280x640+0+0")           # 640 high at 150%
        app.show("settings")
        root.update()
        app.refresh()
        root.update()
        body = app.body.winfo_rooty() + app.body.winfo_height()
        for key in ("tools", "report", "source:deckverified", "optimise"):
            item = app.item(key)
            assert item.winfo_ismapped() and item.winfo_height() >= item.winfo_reqheight(), key
            assert item.winfo_rooty() + item.winfo_height() <= body, key
    finally:
        root.destroy()


@pytest.mark.parametrize("games, rows", [(150, 2), (4, 1)])
def test_a_long_list_shows_two_rows_on_the_handheld(games, rows):
    from test_handheld_screens import _open

    root, app, _ = _open(scaling=2.0, games=games)
    try:
        root.geometry("1920x1009+0+0")          # 1080p at 150%
        app.show("games")
        root.update()
        if root.winfo_height() < 1000:
            pytest.skip("this display is too small for the window")
        shape = app.item("games").layout()
        assert shape["rows"] == rows, shape
        assert shape["cover"] >= 225, shape     # 150 at 100%: still a picture
        app.show("trip")
        root.update()
        assert app.item("trip").layout()["rows"] == 1
    finally:
        root.destroy()


def test_names_sort_numbers_as_numbers():
    names = ["Dune Courier 10", "dune courier 2", "Dune Courier", "DUNE COURIER 1", "7 Days",
             "12 Minutes", "Élan 3", "elan 20", "Part 007", "Part 8"]
    games = [game(n) for n in names]
    assert [g.name for g in find_games(games)] == [
        "7 Days", "12 Minutes", "Dune Courier", "DUNE COURIER 1", "dune courier 2",
        "Dune Courier 10", "Élan 3", "elan 20", "Part 007", "Part 8"]
    detail = step_detail(2, trip(*[game(n, status=Status.NEEDS_YOU) for n in names]))
    assert [r[0] for r in detail.rows][:3] == ["7 Days", "12 Minutes", "Dune Courier"]
    shown, index, letters = find_games(games), 0, []
    for _ in range(4):
        index = jump(shown, index, "name")
        letters.append(shown[index].name)
    assert letters == ["Dune Courier", "Élan 3", "Part 007", "7 Days"]


def test_gog_without_its_app_is_said_and_holds_nothing_back(monkeypatch):
    monkeypatch.setattr(checks, "_installed", lambda key: False)
    found = checks.check([GameEntry(name="Old Game", launcher="gog")])
    assert [(s.state, s.words) for s in found.stores] == [
        (checks.NO_SIGN_IN, "Its games play without the GOG app")]
    assert steps(trip(game(), found=found))[0].state == "done"


@pytest.mark.parametrize("line", [
    'AccountName\t"mossy_badger"',
    '\t\t"AccountName"\t\t"mossy_badger"',
    '"PersonaName"\t\t"Quill Nettlewood"',
    "PersonaName 'Quill Nettlewood'",
    '{"user": "mossy_badger", "ok": true}',
    '{"personaName":"Quill Nettlewood"}',
    'user="Quill Nettlewood"',
    "Serial Number: ABC-123 456",
    "serial=ABC 123 456",
    "Account: Quill Nettlewood",
    "gamertag = Quill Nettlewood",
    "Computer name: Nettlewood Handheld",
    '"AutoLoginUser"\t\t"mossy_badger"',
    "AutoLoginUser=mossy_badger",
    'account name: "Quill Nettlewood',
])
def test_the_report_removes_names_as_steam_and_json_write_them(monkeypatch, line):
    monkeypatch.setattr(report, "_steam_login", lambda: "")
    clean = report.redact(line, ["nobody-here"])
    for piece in ("mossy", "badger", "Quill", "Nettlewood", "ABC", "123", "456", "Handheld"):
        assert piece not in clean, clean
    assert "<removed>" in clean


def test_the_account_steam_signs_in_is_removed_wherever_it_is_written(monkeypatch):
    monkeypatch.setattr(report, "_steam_login", lambda: "mossy_badger")
    assert "mossy_badger" not in report.redact("Cloud sync for mossy_badger failed")


def test_ordinary_log_lines_stay_readable(monkeypatch):
    monkeypatch.setattr(report, "_steam_login", lambda: "")
    lines = "\n".join((
        "Testing 'Elden Ring' [steam] session=ab12 mode=smoke validate=20s",
        "Ignoring 2 pre-existing process(es) so an already-running copy is never mistaken.",
        "The Steam window is open and no game appeared: it may want a sign-in.",
        "Waiting for the user to close it; 'Elden Ring' is still open.",
        "Sign in to your account, then press Get ready.",
        "GAME_PROCESS_STARTED — 'eldenring.exe' pid 4120 (after 12.0s).",
        "Computer says no: the owner of the window changed.",
    ))
    assert report.redact(lines, ["nobody-here"]) == lines
