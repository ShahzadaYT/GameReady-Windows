"""One test for each problem the full audit confirmed."""
from __future__ import annotations

import os

import pytest

from travelready import textnorm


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
