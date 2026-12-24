"""The two shipped games that can be written, on copies of their real settings files."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from travelready.library import GameEntry
from travelready.optimiser import catalog as C
from travelready.optimiser import safety
from travelready.optimiser import transaction as tx
from travelready.processes import FakeProcessTable, ProcInfo

FIXTURES = Path(__file__).parent / "fixtures"

# game: (title, Steam ID, fixture, path below the root, what Battery changes)
GAMES = {
    "ac7": ("ACE COMBAT 7: SKIES UNKNOWN", "502500", "ace_combat_7_GameUserSettings.ini",
            "AppData/Local/BANDAI NAMCO Entertainment/ACE COMBAT 7/Config/GameUserSettings.ini",
            [(b"VSyncOn=False", b"VSyncOn=True"), (b"BloomOn=True", b"BloomOn=False"),
             (b"ScreenSpaceReflection=True", b"ScreenSpaceReflection=False")]),
    "sc2": ("Stronghold Crusader 2", "232890", "stronghold_crusader_2_options.xml",
            "OneDrive/Documents/Stronghold Crusader 2/Profiles/options.xml",
            [(b'vertical_sync="false"', b'vertical_sync="true"'), (b'dof="true"', b'dof="false"')]),
}


class World:
    def __init__(self, tmp: Path, key: str):
        title, appid, fixture, below, self.changes = GAMES[key]
        self.original = (FIXTURES / fixture).read_bytes()
        self.file = tmp.joinpath(*below.split("/"))
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(self.original)
        install = tmp / "install"
        install.mkdir()
        (install / "game.exe").write_bytes(b"MZ")
        self.entry = GameEntry(name=title, launcher="steam", install_dir=str(install),
                               expected_process="game.exe",
                               launch_target=f"steam://rungameid/{appid}")
        self.table = FakeProcessTable()

    def preview(self, preset="battery"):
        return C.preview(self.entry, preset, device="rog_ally_x", reports=[])

    def apply(self, preview=None):
        return C.apply(self.entry, preview or self.preview(), table=self.table)

    def written(self) -> bytes:
        expected = self.original
        for old, new in self.changes:
            assert expected.count(old) == 1
            expected = expected.replace(old, new)
        return expected


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A redirected Documents folder, as on a PC with OneDrive."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    monkeypatch.setattr(C, "documents_dir", lambda: str(tmp_path / "OneDrive" / "Documents"))
    return tmp_path


@pytest.fixture(params=sorted(GAMES))
def world(folders, request):
    return World(folders, request.param)


def refused(world, reason: str) -> None:
    preview = world.preview()
    assert not preview.can_apply and reason in preview.reason, preview.reason
    with pytest.raises(tx.TransactionError):
        world.apply(preview)


def test_apply_verify_and_undo_restore_the_original_bytes(world):
    preview = world.preview()
    assert preview.can_apply, preview.reason
    assert preview.file_path == str(world.file)
    record = world.apply(preview)
    assert record.succeeded and len(record.applied) == len(world.changes)
    assert world.file.read_bytes() == world.written()       # nothing else moved

    last = C.last_write(str(world.file))
    assert not last.rewritten and len(last.values) == len(world.changes)
    assert world.preview().reason == "Already set this way."

    C.undo(world.entry, table=world.table)
    assert world.file.read_bytes() == world.original
    assert C.last_write(str(world.file)) is None


def test_only_switches_are_ever_written(world):
    for preset in C.PRESETS:
        for row in world.preview(preset).rows:
            if row.applicable:
                assert row.file_value.lower() in ("true", "false"), row
            if row.setting == "frame_rate_limit":
                assert not row.applicable


def test_a_rewritten_file_is_reported(world):
    world.apply()
    world.file.write_bytes(world.file.read_bytes() + b"\n")     # touched, values kept
    last = C.last_write(str(world.file))
    assert last.rewritten and last.lost == []
    world.file.write_bytes(world.original)                      # values thrown away
    last = C.last_write(str(world.file))
    assert last.rewritten and len(last.lost) == len(world.changes)


def test_refused_while_the_game_runs(world):
    preview = world.preview()
    world.table = FakeProcessTable([ProcInfo(42, "game.exe")])
    with pytest.raises(tx.TransactionError, match="is running"):
        world.apply(preview)
    assert world.file.read_bytes() == world.original


def test_refused_with_anti_cheat(world):
    (Path(world.entry.install_dir) / "EasyAntiCheat").mkdir()
    refused(world, "Anti-cheat found")
    assert world.file.read_bytes() == world.original


def test_refused_when_anti_cheat_is_unknown(world):
    world.entry.install_dir = ""
    refused(world, "does not know which folder")


def test_refused_when_the_file_is_missing(world):
    world.file.unlink()
    refused(world, "Settings file not found")
    assert not world.file.exists()


def test_refused_when_the_file_is_read_only(world):
    os.chmod(world.file, stat.S_IREAD)
    try:
        refused(world, "read-only")
    finally:
        os.chmod(world.file, stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.parametrize("damage", [b"", b"\x00\x01\x02", b"<options><graphics dof="])
def test_refused_when_the_file_is_damaged(world, damage):
    world.file.write_bytes(damage)
    refused(world, "")
    assert world.file.read_bytes() == damage


def test_refused_when_the_file_changed_since_the_preview(world):
    preview = world.preview()
    changed = world.original + b"\n"
    world.file.write_bytes(changed)
    with pytest.raises(tx.TransactionError, match="changed after"):
        world.apply(preview)
    assert world.file.read_bytes() == changed


def test_documents_that_cannot_be_resolved_is_never_guessed(folders, monkeypatch):
    world = World(folders, "sc2")
    monkeypatch.setenv("USERPROFILE", str(folders / "OneDrive"))    # a tempting guess
    monkeypatch.setattr(C, "documents_dir", lambda: "")
    refused(world, "Settings file not found")


def test_a_redirected_folder_not_called_documents_is_left_alone(folders, monkeypatch):
    """The safety rules only trust known locations; this is not loosened."""
    world = World(folders, "sc2")
    moved = folders / "Papers"
    (folders / "OneDrive" / "Documents").rename(moved)
    monkeypatch.setattr(C, "documents_dir", lambda: str(moved))
    # The test's temporary folder is itself under AppData, which would pass.
    monkeypatch.setattr(safety, "USER_CONFIG_ROOTS", ("\\documents\\",))
    refused(world, "outside the usual user configuration folders")


def _link(link: Path, target: Path) -> None:
    if os.name == "nt":             # a junction needs no rights
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_link_below_documents_is_not_followed(folders):
    world = World(folders, "sc2")
    game = world.file.parents[1]
    elsewhere = folders / "elsewhere"
    game.rename(elsewhere)
    _link(game, elsewhere)
    assert C.expand_path("%DOCUMENTS%\\Stronghold Crusader 2\\Profiles\\options.xml") == ""
    refused(world, "Settings file not found")


def test_the_new_root_keeps_the_path_rules():
    assert C._path_problems("%DOCUMENTS%\\Game\\a.ini") == []
    for bad in ("%DOCUMENTS%\\..\\a.ini", "%DOCUMENTS%\\Game\\a.exe",
                "%DOCUMENTS%\\EasyAntiCheat\\a.ini", "%DOCUMENTS%a.ini"):
        assert C._path_problems(bad), bad


@pytest.mark.skipif(os.name != "nt", reason="Windows known folder")
def test_windows_says_where_documents_is():
    assert os.path.isdir(C.documents_dir())
