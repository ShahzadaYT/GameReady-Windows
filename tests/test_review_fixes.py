"""The part B review: duplicates, programs that are not games, retries, damaged library."""
from __future__ import annotations

import json
import urllib.error

import pytest

from travelready import anticheat, appstate, classification, gui_app, identity, offline
from travelready.library import GameEntry, effective_launch_target, load_library
from travelready.optimiser import catalog

EXE = r"C:\Program Files (x86)\Steam\steamapps\common\Ace Combat 7\Ace7Game.exe"


def steam(**kw):
    values = dict(id="s", name="ACE COMBAT 7: SKIES UNKNOWN", launcher="steam", source="steam",
                  launch_target="steam://rungameid/502500", exe_path=EXE.lower())
    return GameEntry(**dict(values, **kw))


def folder(**kw):
    values = dict(id="f", name="Ace7 Skies Unknown Deluxe Launch Edition", source="folder",
                  exe_path=EXE)
    return GameEntry(**dict(values, **kw))


# -- 1. one program, one game -------------------------------------------------

@pytest.mark.parametrize("order", [1, -1])
def test_same_program_is_one_game_launched_from_the_store(order):
    games = identity.build_identities([steam(), folder()][::order])
    assert len(games) == 1
    assert games[0].canonical_title == "ACE COMBAT 7: SKIES UNKNOWN"
    assert games[0].best_installation().entry.id == "s"


# A folder scan can file its find under the store's own launcher name.
REAL_SHAPES = {
    "steam": ("ACE COMBAT\u21227: SKIES UNKNOWN", "steam://rungameid/502500", EXE),
    "epic": ("Alan Wake 2: Deluxe", "com.epicgames.launcher://apps/AlanWake2?action=launch&silent=true",
             r"C:\Program Files\Epic Games\AlanWake2\AlanWake2.exe"),
}


@pytest.mark.parametrize("store", sorted(REAL_SHAPES))
@pytest.mark.parametrize("order", [1, -1])
def test_a_folder_find_under_the_stores_name_never_wins(store, order):
    title, target, exe = REAL_SHAPES[store]
    listed = GameEntry(id="s", name=title, launcher=store, source=store,
                       launch_method="uri", launch_target=target, exe_path=exe.lower())
    found = GameEntry(id="f", name="ACE COMBAT 7" if store == "steam" else "Alan Wake 2",
                      launcher=store, source="folder", launch_method="exe", exe_path=exe,
                      last_result="PASS", last_ready="2026-12-01T10:00:00+00:00",
                      online_launch_at="2026-12-01T10:00:00+00:00")
    games = identity.build_identities([listed, found][::order])
    assert len(games) == 1
    best = games[0].best_installation().entry
    assert best.id == "s"
    assert effective_launch_target(best) == target
    assert games[0].canonical_title == title
    assert anticheat.assess(best) == anticheat.assess(listed)
    assert (best.last_result, best.online_launch_at) == ("PASS", "2026-12-01T10:00:00+00:00")


@pytest.mark.parametrize("target", ["", EXE])
def test_a_store_entry_that_starts_its_program_beats_a_folder_find(target):
    """EA, GOG and Ubisoft list games with no store route; the source still tells."""
    listed = GameEntry(id="s", name="Zed Full Title", launcher="gog", source="gog", exe_path=EXE)
    found = GameEntry(id="f", name="Aaa", launcher="gog", source="folder", exe_path=EXE,
                      launch_target=target)
    games = identity.build_identities([found, listed])
    assert [g.best_installation().entry.id for g in games] == ["s"]
    assert games[0].canonical_title == "Zed Full Title"


def test_results_of_both_entries_count():
    old = folder(last_result="PASS", last_ready="2026-12-01T10:00:00+00:00",
                 online_launch_at="2026-12-01T10:00:00+00:00", windows_build="26300")
    best = identity.build_identities([steam(), old])[0].best_installation().entry
    assert (best.last_result, best.online_launch_at, best.windows_build) == (
        "PASS", "2026-12-01T10:00:00+00:00", "26300")
    newer = steam(online_launch_at="2026-12-20T10:00:00+00:00")
    best = identity.build_identities([newer, old])[0].best_installation().entry
    assert best.online_launch_at == "2026-12-20T10:00:00+00:00"


@pytest.mark.parametrize("other", [
    folder(id="x", name="Another Program", exe_path=EXE.replace("Ace7Game", "Editor")),
    folder(id="x", name="Ace Combat 8", exe_path="", category_override="game"),
    steam(id="x", name="Other Title On The Same Starter",
          launch_target="steam://rungameid/999"),
])
def test_different_programs_stay_separate(other):
    assert len(identity.build_identities([steam(), other])) == 2


def test_two_entries_without_a_program_are_not_joined():
    a, b = (GameEntry(id=n, name=n, launcher="xbox", launch_target=f"shell:AppsFolder\\{n}!App")
            for n in ("Alpha", "Beta"))
    assert len(identity.build_identities([a, b])) == 2


def test_hiding_the_joined_game_hides_both():
    state = appstate.AppState()
    state.set_entries([steam(category_override="not_game"),
                       folder(category_override="not_game")])
    assert state.identities == []


# -- 2. programs that are not games -------------------------------------------

def app(family, name, **kw):
    return GameEntry(name=name, launcher="xbox", source="xbox",
                     launch_target=f"shell:AppsFolder\\{family}!App", **kw)


NETFLIX = "4DF9E0F8.Netflix_mcm4njqhnhss8"
HDR = "MicrosoftCorporationII.WindowsHDRCalibration_8wekyb3d8bbwe"


@pytest.mark.parametrize("entry", [
    app(NETFLIX, "Netflix"),
    app(HDR, "Windows HDR Calibration"),
    GameEntry(name="Lossless Scaling", launcher="steam",
              launch_target="steam://rungameid/993090"),
])
def test_known_tools_are_hidden_unless_the_user_says_game(entry):
    assert not classification.classify_entry(entry).is_game
    entry.category_override = classification.OVERRIDE_GAME
    assert classification.classify_entry(entry).is_game


@pytest.mark.parametrize("files, is_game", [
    (["MicrosoftGame.config"], True),
    (["app.exe"], False),
    (["UnityPlayer.dll"], True),        # an older Store game without the config
    (None, True),                       # package folder unreadable: never hide
])
def test_store_package_is_judged_by_what_it_contains(tmp_path, monkeypatch, files, is_game):
    root = tmp_path / "package"
    if files is not None:
        root.mkdir()
        for name in files:
            (root / name).write_text("")
    monkeypatch.setattr(classification, "package_folder", lambda family: str(root))
    classification.clear_evidence_cache()
    assert classification.classify_entry(app("Some.Thing_abc", "Some Thing")).is_game is is_game


# -- 3 and 4, in the window ----------------------------------------------------

@pytest.fixture
def window(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr("travelready.launchers.LauncherAdapter.launcher_installed",
                        lambda *a, **k: None)
    catalog.retry_network()
    roots = []

    def open_it():
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            pytest.skip(f"no display: {exc}")
        roots.append(root)
        ui = gui_app.build(root)
        root.update()
        return ui

    yield open_it, tmp_path
    for root in roots:
        root.destroy()
    catalog.retry_network()


def lose_network():
    def down(url, timeout):
        raise urllib.error.URLError("offline")

    with pytest.raises(urllib.error.URLError):
        catalog._get(down, "https://example.invalid")
    assert catalog.network_failed()


def test_optimise_and_opening_a_page_try_the_network_again(window):
    open_it, data = window
    (data / "games.json").write_text(json.dumps(
        {"version": "3", "games": [steam(exe_path="").to_dict()]}), encoding="utf-8")
    ui = open_it()
    ui.backend._look_up = lambda *a: None          # no real preview, no request
    lose_network()
    game = ui.backend.library()[0].id
    ui.show("game", game)
    assert not catalog.network_failed()
    lose_network()
    ui.refresh()                                   # the same page: no second attempt
    assert catalog.network_failed()
    ui.backend._task = lambda *a, **k: None
    ui.backend.optimise()
    assert not catalog.network_failed()


@pytest.mark.parametrize("damaged", ["{not json", '"a string"', b"\xff\xfe\x00"])
def test_damaged_library_is_reported_and_kept(window, damaged):
    open_it, data = window
    path = data / "games.json"
    path.write_bytes(damaged if isinstance(damaged, bytes) else damaged.encode())
    ui = open_it()
    ui.after(600, ui.quit)
    ui.mainloop()
    assert ui.focused.key == "dialog:OK"
    assert "kept" in ui.backend.damaged
    assert len(list(data.glob("games.json.corrupt-*"))) == 1


def test_a_first_run_shows_no_damage_message(window):
    open_it, _ = window
    ui = open_it()
    assert ui.backend.damaged == ""


def test_load_library_never_raises_on_bytes(tmp_path):
    path = tmp_path / "games.json"
    path.write_bytes(b"\xff\xfe\x00")
    assert load_library(path)[0] == []
