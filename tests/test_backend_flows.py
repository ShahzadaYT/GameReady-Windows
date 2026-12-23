"""EngineBackend end to end: 0, 1, 11 and 150 games over every store. Nothing is started."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from travelready import environment, offline, prepare_run
from travelready import launch_tester as lt
from travelready.ui.backend import STORES

from test_backend import V040, open_app, press_on, wait, world  # noqa: F401  (fixtures)

STORE_NAMES = list(STORES)
REAL_QUEUE = lt.run_sequential_queue     # `world` closes it before `fake` runs
TARGET = {
    "steam": "steam://rungameid/{n}", "epic": "com.epicgames.launcher://apps/g{n}",
    "xbox": "shell:AppsFolder\\Made.Up{n}_abc!App", "ea": "link2ea://launch/{n}",
    "ubisoft": "uplay://launch/{n}", "battlenet": "battlenet://G{n}",
    "gog": "goggalaxy://openGameView/{n}",
}


def library(data, count):
    games = []
    for n in range(count):
        store = STORE_NAMES[n % len(STORE_NAMES)]
        games.append(dict(V040, id=f"g{n:03}", name=f"Game {n:03}", launcher=store, source=store,
                          launch_target=TARGET[store].format(n=n), expected_process=f"g{n}.exe",
                          last_result="", last_ready=""))
    (data / "games.json").write_text(json.dumps({"version": "3", "games": games}),
                                     encoding="utf-8")


@pytest.fixture
def fake(monkeypatch):
    """Every engine run goes through a scripted launch check."""
    state = {"started": [], "fail": {}, "online": True, "wired": False}

    def run_test(entry, **kw):
        state["started"].append(entry.name)
        hook = state.get("hook")
        if hook:
            hook(entry, kw)
        status, cause = state["fail"].get(entry.name, ("PASS", ""))
        return lt.TestResult(entry.name, entry.launcher, status=status, cause=cause,
                             finished_at=lt._now_iso())

    def queue(entries, **kw):
        kw.setdefault("sleep", lambda s: None)
        kw["table"] = kw.get("table") or EmptyTable()
        return REAL_QUEUE(entries, **kw)

    monkeypatch.setattr(lt, "run_test", run_test)
    monkeypatch.setattr(lt, "run_sequential_queue", queue)
    monkeypatch.setattr(prepare_run, "run_sequential_queue", queue)
    monkeypatch.setattr(environment, "internet_ok", lambda *a, **k: state["online"])
    monkeypatch.setattr(environment, "network_answers", lambda *a, **k: state["wired"])
    return state


class EmptyTable:
    is_incomplete = False

    def invalidate(self):
        pass

    def snapshot(self):
        return []

    def pids_by_name(self, name):
        return []

    def info(self, pid):
        return None

    def same_process(self, ref):
        return False


def plan_and_start(app):
    offline.set_trip(return_date=(date.today() + timedelta(days=7)).isoformat(),
                     xbox_offline_since=date.today().isoformat())
    app.refresh()
    press_on(app, "main")
    wait(app, lambda: app._overlay_kind == "dialog" and not app.backend.busy)


def finish(app):
    wait(app, lambda: not app.backend.busy)
    if app.backend.runner.history:
        task = app.backend.runner.history[-1]
        assert not task.failed, task.traceback_text
    app.backend.drain()
    app.update()


@pytest.mark.parametrize("count", [1, 11, 150])
def test_prepare_then_rehearse_every_store(world, open_app, fake, count):  # noqa: F811
    _, data, _ = world
    library(data, count)
    app, backend = open_app()
    assert backend.trip().next_step == "prepare" and backend.trip().count == count
    plan_and_start(app)
    press_on(app, "dialog:Start")
    finish(app)
    assert len(fake["started"]) == count
    trip = backend.trip()
    assert trip.next_step == "rehearse"
    fake["online"], fake["started"] = False, []
    app.press("B")
    backend.rehearse(None)
    press_on(app, "dialog:Start")
    finish(app)
    assert len(fake["started"]) == count
    assert backend.trip().next_step == "ready"


def test_no_games_offers_a_scan(world, open_app, fake):  # noqa: F811
    _, data, _ = world
    library(data, 0)
    app, backend = open_app()
    assert backend.trip().next_step == "scan"


def test_stop_keeps_the_rest_for_a_resume_after_restart(world, open_app, fake):  # noqa: F811
    _, data, _ = world
    library(data, 11)
    app, backend = open_app()
    fake["hook"] = lambda entry, kw: len(fake["started"]) == 3 and kw["stop_event"].set()
    plan_and_start(app)
    press_on(app, "dialog:Start")
    finish(app)
    run = prepare_run.load_run()
    assert run.resumable and len(run.remaining) >= 8
    app.winfo_toplevel().withdraw()
    fake["hook"], fake["started"] = None, []
    app, backend = open_app()
    wait(app, lambda: app._overlay_kind == "dialog")
    press_on(app, "dialog:Continue")
    finish(app)
    assert not prepare_run.load_run().resumable


def test_sign_in_stop_is_shown_and_retried(world, open_app, fake):  # noqa: F811
    _, data, _ = world
    library(data, 11)
    fake["fail"] = {"Game 001": (lt.STATUS_NEEDS_YOU, "Sign in to Epic")}
    app, backend = open_app()
    plan_and_start(app)
    press_on(app, "dialog:Start")
    finish(app)
    game = next(g for g in backend.library() if g.name == "Game 001")
    assert game.badge == "Needs you: sign in"
    assert "dialog:Retry 1" in [i.key for i in app._overlay_items if hasattr(i, "key")]
    fake["fail"], fake["started"] = {}, []
    press_on(app, "dialog:Retry 1")
    wait(app, lambda: app._overlay_kind == "dialog" and not backend.busy)
    press_on(app, "dialog:Start")
    finish(app)
    assert fake["started"] == ["Game 001"]


def test_internet_lost_records_nothing(world, open_app, fake):  # noqa: F811
    _, data, _ = world
    library(data, 1)
    app, backend = open_app()
    plan_and_start(app)
    fake["online"] = False
    press_on(app, "dialog:Start")
    finish(app)
    assert fake["started"] == []
    assert backend.trip().next_step == "prepare"



def full_disk(*a, **k):
    raise OSError(28, "No space left on device")


def test_a_record_that_cannot_be_saved_does_not_end_the_run(world, open_app, fake,  # noqa: F811
                                                            monkeypatch):
    _, data, _ = world
    library(data, 11)
    app, backend = open_app()
    plan_and_start(app)
    monkeypatch.setattr(prepare_run.PrepareRun, "save", full_disk)
    monkeypatch.setattr(prepare_run.history, "append_results", full_disk)
    monkeypatch.setattr("travelready.ui.backend.save_library", full_disk)
    press_on(app, "dialog:Start")
    finish(app)
    assert len(fake["started"]) == 11
    table = next(i for i in app._overlay_items if i.key == "dialog:list")
    shown = " ".join(row[0][0] for row in table.rows)
    assert "Could not be saved: run progress, history, your game list" in shown
