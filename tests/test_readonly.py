"""Proof that the read-only half of the settings system writes nothing.

Looking at a game's settings (the preview, safety classification, the diff and
the dry run) must perform ZERO writes, and the separation must be testable. This module enforces it two ways at once:

* a byte-level snapshot of the whole sandbox before and after, and
* a guard that makes any attempt to open a file for writing raise.
"""
from __future__ import annotations

import builtins
import hashlib
import io
import os
from pathlib import Path

import pytest

from travelready.library import GameEntry

from test_catalog import preview, world  # noqa: F401  (world is a fixture)
from travelready.optimiser import catalog, safety, transaction
from helpers import settings_plan

_WRITE_MODES = set("wax+")


def snapshot(root: Path) -> dict:
    """Every file under ``root`` as ``path -> (size, mtime_ns, sha256)``."""
    out = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            stat = path.stat()
            out[str(path)] = (stat.st_size, stat.st_mtime_ns,
                              hashlib.sha256(data).hexdigest())
    return out


class WriteGuard:
    """Context manager that makes any write-mode ``open()`` fail loudly."""

    def __init__(self) -> None:
        self.violations = []

    def __enter__(self):
        self._real_open = builtins.open
        self._real_replace = os.replace
        guard = self

        def guarded_open(file, mode="r", *args, **kwargs):
            if _WRITE_MODES & set(str(mode)):
                guard.violations.append(f"open({file!r}, {mode!r})")
                raise AssertionError(f"read-only phase attempted a write: {file!r} ({mode})")
            return guard._real_open(file, mode, *args, **kwargs)

        def guarded_replace(src, dst, **kwargs):
            guard.violations.append(f"os.replace({src!r}, {dst!r})")
            raise AssertionError(f"read-only phase attempted os.replace: {src!r}")

        builtins.open = guarded_open
        os.replace = guarded_replace
        return self

    def __exit__(self, *exc):
        builtins.open = self._real_open
        os.replace = self._real_replace
        return False


def _look(world):
    found = preview(world, online=False)
    safety.classify_path(str(world.ini))
    safety.classify_target("shadow_quality", "medium", str(world.ini),
                           "rog_ally_x", "rog_ally_x", must_exist=True, check_content=True)
    return found, catalog.diff(world.entry, found)


def test_looking_at_a_games_settings_changes_nothing_on_disk(world):
    before = snapshot(world.tmp)
    found, text = _look(world)
    assert snapshot(world.tmp) == before, "the read-only path modified the filesystem"
    assert found.can_apply and text, "sanity: there should still be something to apply"


def test_looking_at_a_games_settings_never_opens_a_file_for_writing(world):
    with WriteGuard() as guard:
        found, text = _look(world)
    assert guard.violations == []
    assert found.can_apply and text


def test_dry_run_is_write_free_even_when_it_produces_a_full_diff(tmp_path):
    config = tmp_path / "AppData" / "Local" / "MyGame" / "GameUserSettings.ini"
    config.parent.mkdir(parents=True)
    config.write_bytes(b"[ScalabilityGroups]\r\nsg.ShadowQuality=0\r\n")
    plan = settings_plan(GameEntry(name="My Game"), config, only=("shadow_quality",))
    plan.changes[0].approved = True
    before = snapshot(tmp_path)
    with WriteGuard() as guard:
        run = transaction.dry_run(plan, str(config))
    assert run.ok and run.diff
    assert guard.violations == []
    assert snapshot(tmp_path) == before


def test_only_the_transaction_module_writes():
    """No read-only module may call a filesystem write primitive.

    Checked structurally on the syntax tree. Names that are ambiguous with
    ordinary string/list methods (``replace``, ``remove``, ``rename``) are only
    flagged when called on ``os`` or ``shutil``; the rest are unambiguous.
    """
    import ast
    import inspect as pyinspect

    from travelready.optimiser import evidence
    from travelready.optimiser import model
    from travelready.optimiser import safety as safety_mod

    unambiguous = {"write_text", "write_bytes", "unlink", "rmtree", "copy2",
                   "copyfile", "makedirs", "mkdir", "chmod", "truncate",
                   "copytree", "move"}
    module_qualified = {"replace", "remove", "rename", "copy", "open"}

    for module in (model, safety_mod, evidence):
        tree = ast.parse(pyinspect.getsource(module))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            if node.attr in unambiguous:
                pytest.fail(f"{module.__name__} calls .{node.attr}")
            if node.attr in module_qualified and isinstance(node.value, ast.Name) \
                    and node.value.id in ("os", "shutil"):
                pytest.fail(f"{module.__name__} calls {node.value.id}.{node.attr}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "open" and len(node.args) > 1:
                mode = node.args[1]
                if isinstance(mode, ast.Constant) and _WRITE_MODES & set(str(mode.value)):
                    pytest.fail(f"{module.__name__} opens a file for writing")


def test_configio_only_writes_via_callers():
    """configio builds bytes; it never puts them on disk itself."""
    import ast
    import inspect as pyinspect

    from travelready.optimiser import configio

    tree = ast.parse(pyinspect.getsource(configio))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "open" and len(node.args) > 1:
            mode = node.args[1]
            if isinstance(mode, ast.Constant) and _WRITE_MODES & set(str(mode.value)):
                pytest.fail("configio opens a file for writing")
