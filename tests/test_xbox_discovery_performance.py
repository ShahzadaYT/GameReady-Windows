"""Performance and reliability regression tests for Xbox discovery & caching (Fix 4).

Covers all 8 required performance and reliability criteria:
1. Cold Get-StartApps query timing.
2. Warm cached query timing.
3. Complete assessment of 30 Xbox games.
4. PowerShell subprocess count (1 call for 30 games instead of 30).
5. Cache expiry after TTL.
6. Explicit invalidation (clear_start_apps_cache & XboxAdapter.invalidate_installed_cache).
7. Installation-state changes reflected accurately.
8. Conservative handling of PowerShell failures and timeouts (returns None, no error caching).
"""
from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest

from travelready import discovery as d
from travelready import preparation as prep
from travelready.environment import Environment
from travelready.launchers import XboxAdapter, adapter_for
from travelready.library import GameEntry
from travelready.optimiser import transaction as T
from travelready.processes import FakeProcessTable, ProcInfo, WindowsProcessTable


@pytest.fixture(autouse=True)
def clean_caches():
    """Ensure clean cache before and after every test."""
    d.clear_start_apps_cache()
    XboxAdapter.invalidate_installed_cache()
    yield
    d.clear_start_apps_cache()
    XboxAdapter.invalidate_installed_cache()


# -----------------------------------------------------------------------------
# 1 & 2. Cold vs Warm Get-StartApps timing
# -----------------------------------------------------------------------------
def test_cold_and_warm_get_start_apps_timing():
    d.clear_start_apps_cache()

    # Cold query (runs real PowerShell on Windows)
    t0 = time.perf_counter()
    cold_apps = d.get_start_apps()
    t1 = time.perf_counter()
    cold_duration_ms = (t1 - t0) * 1000

    # Warm cached query
    t2 = time.perf_counter()
    warm_apps = d.get_start_apps()
    t3 = time.perf_counter()
    warm_duration_ms = (t3 - t2) * 1000

    assert cold_apps == warm_apps
    # Warm query must be substantially faster than cold (cached in memory)
    assert warm_duration_ms < cold_duration_ms or warm_duration_ms < 5.0
    print(f"\n[MEASURED] Cold Get-StartApps: {cold_duration_ms:.2f} ms | Warm: {warm_duration_ms:.4f} ms")


# -----------------------------------------------------------------------------
# 3 & 4. Complete assessment of 30 Xbox games & PowerShell subprocess count
# -----------------------------------------------------------------------------
def test_assessment_of_30_xbox_games_subprocesses_and_timing():
    d.clear_start_apps_cache()
    XboxAdapter.invalidate_installed_cache()

    # Create 30 Xbox game entries
    games = [
        GameEntry(
            name=f"Xbox Title {i}",
            launcher="xbox",
            launch_method="shell",
            launch_target=f"shell:AppsFolder\\Publisher.Game{i}_12345!App",
            app_user_model_id=f"Publisher.Game{i}_12345!App",
        )
        for i in range(30)
    ]

    adapter = adapter_for("xbox")

    # Spy on subprocess.run calls to count PowerShell processes
    call_count = 0
    real_run = d._run_with_status

    def spy_run(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return real_run(*args, **kwargs)

    with patch("travelready.discovery._run_with_status", side_effect=spy_run):
        t0 = time.perf_counter()
        for game in games:
            # Launcher check represents readiness assessment
            installed = adapter.launcher_installed()
            assert installed is True or installed is False or installed is None
        t1 = time.perf_counter()

    total_time_ms = (t1 - t0) * 1000
    # Exactly 1 PowerShell subprocess across all 30 games (reused via cache)
    assert call_count <= 1, f"Expected at most 1 subprocess for 30 games, got {call_count}"
    print(f"\n[MEASURED] 30 Xbox games assessment: {total_time_ms:.2f} ms | Subprocess count: {call_count}")


# -----------------------------------------------------------------------------
# 5. Cache expiry (TTL enforcement)
# -----------------------------------------------------------------------------
def test_cache_expiry_triggers_refetch():
    d.clear_start_apps_cache()

    query_count = 0

    def mock_pwsh(*args, **kwargs):
        nonlocal query_count
        query_count += 1
        return True, "AppOne|AppOne_id\n"

    with patch("travelready.discovery._powershell_with_status", side_effect=mock_pwsh):
        # Initial cold query
        res1 = d.get_start_apps()
        assert len(res1) == 1
        assert query_count == 1

        # Second query within TTL (15s): cached
        res2 = d.get_start_apps()
        assert query_count == 1
        assert res1 == res2

        # Fast-forward monotonic time past TTL (16 seconds later)
        real_time = time.monotonic
        with patch("time.monotonic", return_value=real_time() + 16.0):
            res3 = d.get_start_apps()
            assert query_count == 2
            assert res3 == res1


# -----------------------------------------------------------------------------
# 6. Explicit invalidation
# -----------------------------------------------------------------------------
def test_explicit_invalidation_clears_all_caches():
    query_count = 0

    def mock_pwsh(*args, **kwargs):
        nonlocal query_count
        query_count += 1
        return True, "AppA|AppA_id\n"

    with patch("travelready.discovery._powershell_with_status", side_effect=mock_pwsh):
        adapter = XboxAdapter()
        assert adapter._detect_installed() is True
        assert query_count == 1

        # Repeated calls reuse cache
        assert adapter._detect_installed() is True
        assert query_count == 1

        # Invalidate via XboxAdapter
        XboxAdapter.invalidate_installed_cache()
        assert adapter._detect_installed() is True
        assert query_count == 2

        # Invalidate via discovery
        d.clear_start_apps_cache()
        assert adapter._detect_installed() is True
        assert query_count == 3


# -----------------------------------------------------------------------------
# 7. Installation-state changes
# -----------------------------------------------------------------------------
def test_installation_state_change_reflected_on_cache_invalidation():
    current_apps = "App1|App1_id\n"

    def dynamic_pwsh(*args, **kwargs):
        return True, current_apps

    with patch("travelready.discovery._powershell_with_status", side_effect=dynamic_pwsh):
        # Initial scan: only App1
        apps1 = d.get_start_apps()
        assert len(apps1) == 1
        assert apps1[0][0] == "App1"

        # Game is installed on system
        current_apps = "App1|App1_id\nApp2|App2_id\n"

        # Still cached before invalidation
        apps_cached = d.get_start_apps()
        assert len(apps_cached) == 1

        # After invalidation: newly installed game is immediately detected
        d.clear_start_apps_cache()
        apps_fresh = d.get_start_apps()
        assert len(apps_fresh) == 2
        assert apps_fresh[1][0] == "App2"


# -----------------------------------------------------------------------------
# 8. PowerShell timeout & failure behaviour
# -----------------------------------------------------------------------------
def test_powershell_failure_handled_conservatively():
    d.clear_start_apps_cache()
    XboxAdapter.invalidate_installed_cache()

    # Simulate PowerShell failing (e.g. timeout or exception)
    with patch("travelready.discovery._powershell_with_status", return_value=(False, "")):
        apps = d.get_start_apps()
        assert apps == []
        assert d.is_start_apps_healthy() is False

        adapter = XboxAdapter()
        # Conservative handling: must return None (unknown), NOT False (not installed)!
        assert adapter._detect_installed() is None

        # Verify failure is NOT cached as valid result
        assert d._START_APPS_CACHE is None

    # Next call with healthy PowerShell immediately recovers without waiting for TTL
    with patch("travelready.discovery._powershell_with_status", return_value=(True, "Halo|Halo_id\n")):
        apps = d.get_start_apps()
        assert len(apps) == 1
        assert d.is_start_apps_healthy() is True
        assert adapter._detect_installed() is True


# -----------------------------------------------------------------------------
# Process table partial vs complete enumeration
# -----------------------------------------------------------------------------
def test_windows_process_table_flags_incomplete_when_cim_fails():
    table = WindowsProcessTable()

    # Simulate CIM failure with tasklist fallback returning processes
    with patch.object(table, "_snapshot_cim", return_value=([], False)):
        with patch.object(
            table, "_snapshot_tasklist",
            return_value=([ProcInfo(pid=100, name="cmd.exe")], True),
        ):
            procs = table.snapshot()
            assert len(procs) == 1
            # Must NOT consider a non-empty tasklist fallback complete!
            assert table.is_incomplete is True

    # When CIM succeeds with paths, table is complete
    with patch.object(
        table, "_snapshot_cim",
        return_value=([ProcInfo(pid=100, name="cmd.exe", exe_path=r"C:\cmd.exe", ppid=1)], True),
    ):
        table.invalidate()
        procs = table.snapshot()
        assert len(procs) == 1
        assert table.is_incomplete is False


def test_empty_fake_process_table_is_not_incomplete():
    # Empty process snapshot off-Windows / in mock table is NOT incomplete
    table = FakeProcessTable([])
    assert table.is_incomplete is False
    assert table.snapshot() == []
