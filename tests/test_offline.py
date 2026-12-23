"""Phase 3: the offline engine (A1, A3-A6).

No real game, network or library is used.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from travelready import environment, launch_tester as lt, offline, prepare_run
from travelready import preparation, readiness
from travelready.anticheat import Assessment, CLEAR
from travelready.identity import build_identities
from travelready.library import GameEntry, load_library, merge_library_updates, save_library
from travelready.preferences import Preferences

from test_launch_cycle import Sim, Table, game, proc, queue, starting

TODAY = date(2026, 12, 23)
BUILD = "26100.1234"
# Taken before any fixture replaces them.
_INTERNET_OK, _NETWORK_ANSWERS = environment.internet_ok, environment.network_answers


def stamp(days_ago=0, hour=12):
    day = TODAY - timedelta(days=days_ago)
    return datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc).isoformat()


def entry(launcher="steam", **extra):
    return GameEntry(name="Game", launcher=launcher, **extra)


def launched(launcher="steam", days_ago=0, **extra):
    fields = dict(last_result="PASS", last_ready=stamp(days_ago),
                  online_launch_at=stamp(days_ago), windows_build=BUILD)
    fields.update(extra)
    return entry(launcher, **fields)


def trip(**extra):
    fields = dict(today=TODAY, windows_build=BUILD)
    fields.update(extra)
    return offline.Trip(**fields)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(lt.anticheat, "assess", lambda e: Assessment(CLEAR, "test"))
    monkeypatch.setattr(environment, "windows_build", lambda: BUILD)
    monkeypatch.setattr(environment, "network_answers", lambda: True)


# -- the rules table ---------------------------------------------------------

def test_every_launcher_row_cites_a_page_and_only_published_limits_are_numbers():
    assert set(offline.RULES) == {"xbox", "ea", "ubisoft", "steam", "epic",
                                  "gog", "battlenet"}
    assert all(r.source_url.startswith("https://") for r in offline.RULES.values())
    assert {k: r.days for k, r in offline.RULES.items() if r.days} == {"xbox": 30, "ea": 30}
    assert offline.RULES["xbox"].owned_days == 365


@pytest.mark.parametrize("launcher", ["steam", "epic", "gog", "ubisoft"])
def test_a_store_with_no_published_limit_says_so(launcher):
    status = offline.evaluate(launched(launcher, days_ago=300), trip())
    assert status.status == offline.LAUNCHED and status.expires is None
    assert "no published limit" in status.reason


# -- statuses ----------------------------------------------------------------

def test_an_old_pass_is_launched_but_not_confirmed_online():
    old = entry(last_result="PASS", last_ready=stamp(1))
    status = offline.evaluate(old, trip())
    assert status.status == offline.NEEDS_YOU and status.launch_again
    assert "not confirmed online" in status.reason
    assert readiness.state_of(old, trip=trip()) != readiness.STATE_READY


def test_old_libraries_load_without_being_upgraded(tmp_path):
    path = tmp_path / "games.json"
    save_library([entry(last_result="PASS", last_ready=stamp(1))], path)
    loaded = load_library(path)[0][0]
    assert loaded.online_launch_at == "" and loaded.offline_verified_at == ""


def test_merging_duplicates_keeps_the_proof():
    kept, _, _ = merge_library_updates(
        [entry(), launched(offline_verified_at=stamp())], [])
    assert kept[0].online_launch_at and kept[0].offline_verified_at
    assert kept[0].windows_build == BUILD


@pytest.mark.parametrize("days_ago,back_in,expected", [
    (0, 29, offline.LAUNCHED), (0, 30, offline.EXPIRES),
    (30, 0, offline.EXPIRES), (29, 0, offline.LAUNCHED),
    (31, None, offline.EXPIRES), (10, None, offline.LAUNCHED)])
def test_expiry_is_compared_with_the_return_date(days_ago, back_in, expected):
    back = TODAY + timedelta(days=back_in) if back_in is not None else None
    status = offline.evaluate(launched("ea", days_ago), trip(return_date=back))
    assert status.status == expected
    assert status.expires == TODAY - timedelta(days=days_ago) + timedelta(days=30)


def test_relaunching_today_cannot_help_a_trip_longer_than_the_window():
    status = offline.evaluate(launched("ea"), trip(return_date=TODAY + timedelta(days=60)))
    assert status.status == offline.EXPIRES and not status.launch_again


def test_a_rehearsal_does_not_renew_the_licence():
    proven = launched("ea", days_ago=31, offline_verified_at=stamp())
    assert offline.evaluate(proven, trip()).status == offline.EXPIRES


def test_proven_offline_and_a_failed_rehearsal():
    assert offline.evaluate(launched(offline_verified_at=stamp()), trip()).status == offline.PROVEN
    failed = launched(offline_failed_at=stamp())
    assert offline.evaluate(failed, trip()).status == offline.WONT_WORK


def test_statuses_are_listed_worst_first():
    assert offline.STATUSES == ("Won't work offline", "Needs you",
                                "Expires before you're back", "Launched online",
                                "Proven offline")


def test_one_status_per_game():
    identity = build_identities([launched("steam"), entry("epic")])[0]
    assert offline.game_status(identity, trip()).status in offline.STATUSES


# -- Xbox (A3) ---------------------------------------------------------------

def test_xbox_needs_offline_permission():
    status = offline.evaluate(launched("xbox"), trip())
    assert status.status == offline.NEEDS_YOU and "Offline permissions" in status.reason


@pytest.mark.parametrize("days_ago", [1, 0])
def test_xbox_launch_before_permission_does_not_count(days_ago):
    status = offline.evaluate(launched("xbox", days_ago),
                              trip(xbox_offline_since=stamp(0, hour=13)))
    assert status.status == offline.NEEDS_YOU and status.launch_again
    assert "before" in status.reason


def test_xbox_rehearsal_without_permission_is_not_proof():
    proven = launched("xbox", offline_verified_at=stamp())
    assert offline.evaluate(proven, trip()).status == offline.NEEDS_YOU


def test_xbox_launch_after_permission_counts_for_30_days_or_a_year_if_owned():
    since = trip(xbox_offline_since=stamp(40))
    assert offline.evaluate(launched("xbox"), since).expires == TODAY + timedelta(days=30)
    owned = launched("xbox", ownership="owned")
    assert offline.evaluate(owned, since).expires == TODAY + timedelta(days=365)


def test_xbox_windows_build_change_means_launch_again():
    status = offline.evaluate(launched("xbox"), trip(xbox_offline_since=stamp(40),
                                                     windows_build="26100.9999"))
    assert status.status == offline.NEEDS_YOU and status.launch_again
    assert "Windows" in status.reason


def test_the_permission_date_is_asked_once_and_kept():
    offline.set_trip(xbox_offline_since="2026-12-01", return_date="2027-01-10")
    loaded = offline.Trip.load()
    assert loaded.xbox_offline_since.startswith("2026-12-01")
    assert loaded.return_date == date(2027, 1, 10)
    offline.set_trip(return_date="")
    assert offline.Trip.load().return_date is None
    assert Preferences.load().xbox_offline_since


@pytest.mark.parametrize("bad", ["soon", "2027-13-01", "2999-01-01"])
def test_a_bad_permission_date_is_refused(bad):
    with pytest.raises(ValueError):
        offline.set_trip(xbox_offline_since=bad)
    assert Preferences.load().xbox_offline_since == ""


@pytest.mark.parametrize("why,proof", [
    ("another Windows build", dict(offline_verified_build="26100.1")),
    ("no build recorded", dict()),
    ("before permission", dict(offline_verified_build=BUILD)),
])
def test_an_old_xbox_proof_does_not_count(why, proof):
    old = launched("xbox", offline_verified_at=stamp(9), **proof)
    since = stamp(5) if why == "before permission" else stamp(40)
    assert offline.evaluate(old, trip(xbox_offline_since=since)).status == offline.LAUNCHED


def test_a_current_xbox_proof_counts():
    proven = launched("xbox", offline_verified_at=stamp(), offline_verified_build=BUILD)
    assert offline.evaluate(proven, trip(xbox_offline_since=stamp(40))).status == offline.PROVEN


def test_other_stores_keep_their_proof_across_windows_updates():
    proven = launched(offline_verified_at=stamp(9), offline_verified_build="26100.1")
    assert offline.evaluate(proven, trip()).status == offline.PROVEN


def test_a_rehearsal_records_its_own_build(monkeypatch):
    monkeypatch.setattr(environment, "network_answers", lambda: False)
    one, table, sim, starter = one_game(online_launch_at=stamp(), windows_build="26100.1")
    run(None, one, table, sim, starter, offline=True)
    assert one.offline_verified_build == BUILD
    assert one.windows_build == "26100.1"          # still the online launch's


def test_merging_keeps_a_proof_with_its_own_build():
    kept, _, _ = merge_library_updates(
        [launched(offline_verified_at=stamp()),
         launched(offline_verified_at=stamp(9), offline_verified_build="26100.1")], [])
    assert kept[0].offline_verified_build == ""


# -- Battle.net --------------------------------------------------------------

def test_battlenet_needs_internet_until_a_rehearsal_passes():
    status = offline.evaluate(launched("battlenet"), trip())
    assert status.status == offline.NEEDS_YOU and "Needs internet" in status.reason
    assert not status.launch_again
    proven = launched("battlenet", offline_verified_at=stamp())
    assert offline.evaluate(proven, trip()).status == offline.PROVEN


# -- recording through the launch cycle (A1) ---------------------------------

def one_game(**extra):
    table = Table()
    sim = Sim(table)
    one = game("Game", **extra)
    return one, table, sim, starting(table, sim, {"Game": [proc(100, "Game.exe")]})


def run(monkeypatch, one, table, sim, starter, **kwargs):
    return queue([one], table, sim, starter, on_result=lt.record, **kwargs)


def test_no_internet_records_nothing(monkeypatch):
    monkeypatch.setattr(environment, "internet_ok", lambda: False)  # or a captive portal
    one, table, sim, starter = one_game()
    state = run(monkeypatch, one, table, sim, starter)
    assert state.phase == "halted" and starter.started == []
    assert one.last_result == "" and one.online_launch_at == ""


def test_connection_lost_mid_launch_records_nothing(monkeypatch):
    one, table, sim, starter = one_game()
    monkeypatch.setattr(environment, "internet_ok", lambda: sim.t < 5)
    run(monkeypatch, one, table, sim, starter)
    assert one.online_launch_at == "" and one.last_result == ""


def test_an_online_pass_is_launched_online_not_proven(monkeypatch):
    one, table, sim, starter = one_game()
    run(monkeypatch, one, table, sim, starter)
    assert one.online_launch_at and one.windows_build == BUILD
    assert one.offline_verified_at == ""


def test_a_captive_portal_is_not_the_internet(monkeypatch):
    import urllib.request

    monkeypatch.setattr(environment, "internet_ok", _INTERNET_OK)
    monkeypatch.setattr(environment, "network_answers", _NETWORK_ANSWERS)

    class Portal:
        def read(self, _n):
            return b"<html>Sign in to Wi-Fi</html>"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Portal())
    assert not environment.internet_ok()
    assert environment.network_answers()          # so no rehearsal either


def test_network_capability_is_the_real_internet_not_one_site(monkeypatch):  # A5
    monkeypatch.setattr(environment, "internet_ok", lambda: False)
    assert not environment.detect().network
    monkeypatch.setattr(environment, "internet_ok", lambda: True)
    assert environment.detect().network


# -- rehearsal ---------------------------------------------------------------

def test_rehearsal_is_refused_while_online():
    one, table, sim, starter = one_game(online_launch_at=stamp())
    state = run(None, one, table, sim, starter, offline=True)
    assert state.phase == "halted" and "airplane" in state.halted_reason
    assert starter.started == [] and one.offline_verified_at == ""


def test_rehearsal_offline_records_proof_and_closes_the_game(monkeypatch):
    monkeypatch.setattr(environment, "internet_ok", lambda: False)
    monkeypatch.setattr(environment, "network_answers", lambda: False)
    one, table, sim, starter = one_game(online_launch_at=stamp())
    before = one.online_launch_at
    state = run(None, one, table, sim, starter, offline=True)
    assert state.phase == "completed" and starter.started == ["Game"]
    assert one.offline_verified_at and one.online_launch_at == before
    assert not [p for p in table.snapshot() if p.pid >= 100]


def test_rehearsal_stops_and_records_nothing_when_the_internet_returns(monkeypatch):
    one, table, sim, starter = one_game(online_launch_at=stamp())
    monkeypatch.setattr(environment, "network_answers", lambda: sim.t >= 5)
    state = run(None, one, table, sim, starter, offline=True)
    assert state.phase == "halted"
    assert one.offline_verified_at == "" and one.offline_failed_at == ""


def test_a_failed_rehearsal_is_remembered_and_keeps_the_online_launch(monkeypatch):
    monkeypatch.setattr(environment, "network_answers", lambda: False)
    one = game("Game", online_launch_at=stamp(), last_result="PASS")
    table = Table()
    sim = Sim(table)
    run(None, one, table, sim, starting(table, sim, {}), offline=True)
    assert one.offline_failed_at and one.online_launch_at and one.last_result == "PASS"


def test_run_rehearsal_only_takes_games_launched_online(monkeypatch):
    monkeypatch.setattr(environment, "network_answers", lambda: False)
    table = Table()
    sim = Sim(table)
    entries = [game("Ready", online_launch_at=stamp(), last_result="PASS"),
               game("Never", launcher="epic")]
    starter = starting(table, sim, {"Ready": [proc(100, "Ready.exe")]})
    state = prepare_run.run_rehearsal(build_identities(entries), table=table,
                                      clock=sim.clock, sleep=sim.sleep, starter=starter)
    assert starter.started == ["Ready"] and state.phase == "completed"
    assert entries[0].offline_verified_at


def test_doctor_still_probes_the_source(monkeypatch):
    from travelready import doctor, preferences

    preferences.set_rogallylife_sync(True, note="test")
    monkeypatch.setattr(doctor, "probe_network",
                        lambda: environment.Capability("network", False, "down"))
    report = doctor.run_doctor(env=environment.offline_environment())
    assert any(f.detail == "down" for f in report.findings)


def test_a_rehearsal_with_nothing_to_do_says_why():
    entries = [game("Never", launcher="epic"), game("Also", launcher="steam"),
               game("Done", launcher="gog", online_launch_at=stamp(),
                    offline_verified_at=stamp(), last_result="PASS")]
    state = prepare_run.run_rehearsal(build_identities(entries))
    assert "Nothing was rehearsed" in state.halted_reason
    assert "2 not launched online yet" in state.halted_reason
    assert "1 already proven offline" in state.halted_reason


def test_the_rehearse_command_fails_when_nothing_was_rehearsed(monkeypatch, capsys):
    from travelready import apppaths, cli

    save_library([game("Never")], apppaths.data_file("games.json"))
    monkeypatch.setattr(environment, "network_answers", lambda: False)
    assert cli.main(["rehearse"]) == 1
    assert "Nothing was rehearsed" in capsys.readouterr().err


# -- the older screens read the same engine ----------------------------------

def test_prepare_skips_only_what_a_launch_cannot_improve():
    entries = [game("Done", online_launch_at=datetime.now(timezone.utc).isoformat(),
                    last_result="PASS"),
               game("Old", launcher="epic", last_result="PASS", last_ready=stamp())]
    targets, skipped = prepare_run.plan_run(build_identities(entries),
                                            prepare_run.PrepareOptions())
    assert [t.canonical_title for t in targets] == ["Old"] and len(skipped) == 1


def test_only_a_rehearsal_makes_a_report_offline_ready():
    one = game("Game", online_launch_at=datetime.now(timezone.utc).isoformat(),
               last_result="PASS")
    report = preparation.assess(build_identities([one])[0],
                                env=environment.offline_environment())
    assert report.check("first_launch").label == "Launched online"
    assert report.state != preparation.OFFLINE_READY


def test_the_rehearse_command_refuses_while_online(monkeypatch, capsys):
    from travelready import cli

    opened = []
    monkeypatch.setattr(offline, "open_airplane_settings", lambda: opened.append(1))
    assert cli.main(["rehearse"]) == 1 and opened == [1]
    assert "airplane" in capsys.readouterr().err
