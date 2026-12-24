"""What the 0.6.0 screenshots showed: a vague device name, an unexplained
"Unknown", the Python feather icon, half a row and a promise in "Optimise"."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from conftest import ROOT
from travelready import device as D
from travelready import discovery, launchers
from travelready.optimiser import catalog
from travelready.ui import backend as ui_backend

tk = pytest.importorskip("tkinter")


def _label(**spec) -> str:
    probed = D.DeviceSpec(**spec)
    return ui_backend.device_label(D.classify(probed), probed)


# -- Settings > Device -------------------------------------------------------

def test_an_ordinary_pc_is_described_from_what_was_read():
    text = _label(model="NucBox K8 Plus", cpu="AMD Ryzen 7 8845HS")
    assert "Windows PC (not a known handheld)" in text and "estimates" in text
    assert "NucBox K8 Plus" in text and "8845HS" in text
    assert "unrecognised" not in text


def test_nothing_readable_invents_nothing():
    text = _label()
    assert "Windows PC (not a known handheld)" in text and "Model" not in text


def test_a_known_handheld_is_just_named():
    assert _label(model="ROG Ally X RC72LA", cpu="AMD Ryzen Z1 Extreme") == "ROG Ally X"


def test_an_ally_with_an_unreadable_processor_is_not_called_an_ordinary_pc():
    text = _label(model="ROG Ally RC71L")
    assert "not a known handheld" not in text and "ROG Ally" in text and "estimates" in text


# -- Settings > Launchers ----------------------------------------------------

@pytest.mark.parametrize("entries,found", [([("GOG GALAXY", r"C:\GOG Galaxy")], True), ([], False)])
def test_gog_is_found_by_the_same_rule_as_its_games(monkeypatch, entries, found):
    monkeypatch.setattr(discovery, "_uninstall_entries",
                        lambda match: [e for e in entries if match(e[1].lower(), e[0])])
    assert launchers.ADAPTERS["gog"]._detect_installed() is found


def test_a_store_that_could_not_be_checked_says_so():
    engine = ui_backend.EngineBackend()
    engine._launchers = {"gog": None}
    assert dict(engine.app_settings().launchers)["GOG"] == "Could not check"


# -- the icon ----------------------------------------------------------------

def test_the_window_and_the_exe_use_our_icon():
    icon = ROOT / "src" / "travelready" / "data" / "app.ico"
    assert icon.read_bytes()[:4] == b"\x00\x00\x01\x00"
    spec = (ROOT / "travelready.spec").read_text(encoding="utf-8")
    assert 'icon="src/travelready/data/app.ico"' in spec
    assert '("src/travelready/data/app.ico", "travelready/data")' in spec
    assert "data/*.ico" in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_the_window_sets_the_icon(monkeypatch):
    from travelready import gui_app
    from travelready.ui.demo import DemoBackend

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    used = []
    monkeypatch.setattr(root, "iconbitmap", lambda *a, **k: used.append(k.get("default")))
    demo = DemoBackend(2)
    demo.attach = lambda app: None               # build() expects the engine backend
    gui_app.build(root, demo)
    root.destroy()
    assert used and used[0].endswith("app.ico")


# -- whole rows ----------------------------------------------------------------

def test_a_list_never_shows_part_of_a_row():
    from travelready.ui.widgets import RowList

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    try:
        rows = [((f"Game {i}", "#fff", None),) for i in range(20)]
        widget = RowList(root, rows, columns=(0.0,), key="k", height=40)
        root.geometry("400x300+0+0")
        widget.place(x=0, y=0, width=400, height=int(widget.row_h * 3.5) + 4)
        root.update()

        def shown():
            return [widget.itemcget(i, "text") for i in widget.find_all()
                    if widget.type(i) == "text"]

        assert shown() == ["Game 0", "Game 1", "Game 2"]
        widget.scroll(widget.row_h // 2 + 1)            # a finger drag stops mid-row
        assert widget.offset % widget.row_h == 0
        assert len(shown()) == 3
        for _ in range(30):
            widget.move(1)
        assert shown()[-1] == "Game 19" and len(shown()) == 3
    finally:
        root.destroy()


# -- Optimise ------------------------------------------------------------------

def test_no_shipped_game_file_can_be_written_yet():
    assert catalog.can_write_any() is False


def test_a_game_file_with_keys_can_be_written(tmp_path):
    from test_catalog import game_dict

    (tmp_path / "test-game.json").write_text(json.dumps(game_dict()), encoding="utf-8")
    assert catalog.can_write_any(tmp_path) is True


@pytest.mark.parametrize("can_write,button", [(False, "Check every game"), (True, "Optimise")])
def test_the_button_and_question_say_what_will_happen(can_write, button):
    from travelready.ui.demo import DemoBackend, open_window

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    try:
        demo = DemoBackend(3)
        real = demo.app_settings
        demo.app_settings = lambda: replace(real(), can_write=can_write)
        app = open_window(root, demo)
        app.show("settings")
        root.update()
        control = next(i for i in app._items if i.key == "optimise")
        assert control.text == button
        app.set_focus(control)
        app.press("A")
        words = " ".join(str(w.cget("text")) for w in _walk(app) if isinstance(w, tk.Label))
        assert ("cannot change any game" in words) is (not can_write)
    finally:
        root.destroy()


def _walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from _walk(child)
