"""The real data behind the handheld screens.

Reads are called on every redraw, so they only touch memory and small files;
anything that probes the PC, the network or a game folder runs on a thread and
comes back through :meth:`EngineBackend.post`.
"""
from __future__ import annotations

import json
import os
import re
import queue
import threading
import webbrowser
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from .. import (__version__, appstate, checks, classification, device as device_mod,
                discovery, doctor, environment, history, launch_tester as lt, launchers, offline,
                prepare_run, report, tasks)
from ..apppaths import data_dir, data_file
from ..library import (LIBRARY_FILE, SCAN_FOLDERS_FILE, VERIFY_AUTO, GameEntry, export_games,
                       import_games, load_library, load_scan_folders, merge_library_updates,
                       save_library)
from ..optimiser import catalog, transaction as tx
from ..preferences import Preferences, set_device_override
from ..textnorm import atomic_write, name_key, plain_error
from .model import (AppSettings, Backup, Game, GamePage, GameSettings, Setting, Source, Status,
                    Trip)

STORES = checks.STORES
ALREADY_SET = "Already set this way."
UNCLOSABLE = prepare_run.UNCLOSABLE


#: How the settings files spell a switch, and names that need their own capitals.
_WORDS = {"true": "On", "false": "Off", "vsync": "VSync"}


def pretty(value: str) -> str:
    if str(value).lower() in _WORDS:
        return _WORDS[str(value).lower()]
    text = str(value).replace("_", " ")
    return text[:1].upper() + text[1:]


def _store(launcher: str) -> str:
    return STORES.get(launcher, "Other")


def _legacy_scan_folders() -> List[str]:
    """v0.4.0 kept the folders it scanned in the window's own settings file."""
    try:
        data = json.loads(data_file("gui_settings.json").read_text(encoding="utf-8"))
        return [str(f) for f in data.get("scan_folders") or []]
    except (OSError, ValueError, AttributeError):
        return []


class EngineBackend:
    def __init__(self) -> None:
        self.app = None
        self._events: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self.runner = tasks.TaskRunner()
        self.cancel_event = threading.Event()
        self._previews: Dict[tuple, object] = {}     # (id, preset, source) -> (Preview, undo)
        self._looking: set = set()
        self._sizes: Dict[str, str] = {}             # id -> "61 GB", or "" if not known
        self._unreached: set = set()                 # previews made without the network
        self._device = "Looking…"
        self._checks: Optional[checks.Checks] = None
        self._saving = threading.Lock()         # the run's thread saves too
        self._launchers: Dict[str, Optional[bool]] = {}
        self.state = appstate.AppState(environment=environment.current(check_network=False))
        entries, self.load_message = load_library(data_file(LIBRARY_FILE))
        self.damaged = ""
        if self.load_message.startswith("Library corrupt"):
            kept = ("The old file was kept." if "backed up to" in self.load_message else
                    "It could not be copied: close TravelReady and copy games.json first.")
            self.damaged = f"The file games.json is damaged. {kept} The list starts empty."
        self.state.set_entries(entries)

    # -- wiring --------------------------------------------------------------
    def attach(self, app) -> None:
        self.app = app
        self._probe()
        app.after(100, self._pump)
        if self.damaged:
            app.after(300, lambda: app.dialog("Your game list could not be read", self.damaged))
        else:
            app.after(300, self._offer_resume)

    def post(self, job: Callable[[], None]) -> None:
        """Run ``job`` on the Tk thread. Safe to call from any thread."""
        self._events.put(job)

    def _pump(self) -> None:
        try:
            self.drain()
        finally:
            self.app.after(100, self._pump)

    def drain(self) -> None:
        while True:
            try:
                job = self._events.get_nowait()
            except queue.Empty:
                break
            self._safely(job)
        self.runner.pump()          # after the progress messages, so the result wins

    def _safely(self, job: Callable, *args) -> None:
        try:
            job(*args)
        except Exception as exc:    # one broken update must not freeze the window
            self.app.failed(exc)

    @property
    def busy(self) -> bool:
        return self.runner.busy

    def _task(self, title: str, work: Callable[[], object], done: Callable[[object], None],
              total: int = 0) -> Optional[str]:
        """Run ``work`` off the Tk thread behind a progress screen with Stop."""
        if self.busy:
            return "Something else is still running."

        def finished(task) -> None:
            self.app.hide_progress()

        def failed(task) -> None:
            self.app.hide_progress()
            self._try_save()
            reason = plain_error(task.error)
            if not isinstance(task.error, (OSError, tx.TransactionError)):
                reason = "The details are in error.log in the data folder."
                self.app.failed(task.error)
            self.app.dialog(f"{title} did not work", reason)

        def stopped(task) -> None:
            self.app.hide_progress()
            if task.result is not None:
                self._safely(done, task.result)
            else:
                self.app.refresh()

        def succeeded(task) -> None:
            self.app.hide_progress()
            self._safely(done, task.result)

        self.cancel_event.clear()
        self.app.show_progress(title, 0, total)
        self.runner.start(title, lambda _context: work(), on_success=succeeded,
                          on_cancelled=stopped, on_failure=failed,
                          stop_event=self.cancel_event)
        return None

    def _progress(self, title: str, total: int = 0):
        """``(on_progress, on_game)`` for an engine run, safe from its thread."""
        count = [0]

        def show(message: str) -> None:
            self.post(lambda: self.busy and self.app.show_progress(
                message.strip() or title, count[0], total))

        def game_done(_entry) -> None:
            count[0] += 1
            self._try_save()        # here, on the run's thread: a kill then loses nothing

        return show, game_done

    def _probe(self) -> None:
        entries = self._entries()

        def work() -> None:
            device = device_mod.resolve_device()
            found = {}
            for key in STORES:
                try:
                    found[key] = launchers.ADAPTERS[key].launcher_installed(refresh=True)
                except Exception:           # one store's probe must not hide the others
                    found[key] = None
            self.post(lambda: self._probed(device, found))
            try:                    # manifests may sit on a slow drive: after the rest
                result = checks.check(entries)
            except Exception:       # the step cards then say to check by hand
                result = checks.Checks()
            self.post(lambda: self._checked(result))

        threading.Thread(target=work, daemon=True).start()

    def _probed(self, device, found) -> None:
        self._device = device_label(device, device_mod.current_spec())
        self._launchers = found
        if self.app is not None and self.app.screen == "settings":
            self.app.refresh()

    def _checked(self, result) -> None:
        self._checks = result
        if self.app is not None and self.app.screen == "trip":
            self.app.refresh()

    def check_again(self) -> None:
        self._checks = None
        self._probe()

    # -- library -------------------------------------------------------------
    def _save(self) -> None:
        with self._saving:
            save_library(self.state.entries, data_file(LIBRARY_FILE))

    def _try_save(self) -> bool:
        """For runs: a full disk is reported at the end, it does not stop them."""
        try:
            self._save()
        except OSError:
            return False
        return True

    def _changed(self, entries: Sequence[GameEntry]) -> None:
        self.state.set_entries(list(entries))
        self._previews.clear()
        self._save()

    def _identity(self, game_id: str):
        return next((i for i in self.state.identities if i.key == game_id), None)

    def _entries(self) -> List[GameEntry]:
        """The copy of each game that is checked and prepared."""
        return [inst.entry for inst in (i.best_installation() for i in self.state.identities)
                if inst is not None]

    def _game(self, identity, trip, causes) -> Game:
        status = prepare_run.trip_status(identity, trip, causes.get(identity.key, ""))
        inst = identity.best_installation()
        auto = prepare_run.handled(identity, status)
        cause = causes.get(identity.key, "")
        if (not auto and inst and status.status == offline.EXPIRES and status.launch_again
                and not cause.startswith(UNCLOSABLE) and lt.can_auto_close(inst.entry)[0]):
            # Sorted by Prepare only if a launch today would reach past the return date.
            relaunched = replace(inst.entry, online_launch_at=lt._now_iso())
            auto = offline.evaluate(relaunched, trip).status != offline.EXPIRES
        return Game(identity.key, identity.canonical_title,
                    _store(inst.entry.launcher if inst else ""),
                    Status(offline.STATUSES.index(status.status)), status.short, status.reason,
                    auto,
                    status.launch_again and status.status != offline.WONT_WORK,
                    catalog.steam_appid(inst.entry) if inst else "")

    def _causes(self) -> Dict[str, str]:
        run = prepare_run.load_run()
        return dict(run.causes) if run else {}

    # -- reads ---------------------------------------------------------------
    def trip(self) -> Trip:
        trip = offline.Trip.load()
        identities = self.state.identities
        causes = self._causes()
        games = tuple(self._game(i, trip, causes) for i in identities)
        statuses = [offline.game_status(i, trip) for i in identities]
        launchable = sum(
            1 for identity, status in zip(identities, statuses)
            if status.launch_again and not causes.get(identity.key, "").startswith(UNCLOSABLE))
        ready_until = min((s.expires for s in statuses if s.expires and s.status
                           in (offline.PROVEN, offline.LAUNCHED)), default=None)
        if not games:
            step, count = "scan", 0
        elif launchable:
            # The count is what Prepare will really start: it skips what it cannot close.
            startable = [i for i, s in zip(identities, statuses)
                         if s.launch_again and not causes.get(i.key, "").startswith(UNCLOSABLE)
                         and lt.can_auto_close(i.best_installation().entry)[0]]
            step, count = "prepare", len(startable)
        elif any(s.status == offline.LAUNCHED or s.short == "try it offline" for s in statuses):
            step, count = "rehearse", 0
        else:
            count = sum(1 for g in games if g.status <= Status.EXPIRES)
            step = "blocked" if count else "ready"
        minutes = None
        if step == "prepare":
            minutes = _minutes([i.best_installation().entry.name for i in startable])
        return Trip(trip.return_date, games, step, count, ready_until, minutes, self._checks)

    def steam_root(self) -> str:
        """Where Steam is, for its cover pictures. Called from the picture thread."""
        return discovery._steam_install_path()

    def play(self, game_id: str) -> str:
        """Start the game for the player: nothing is watched, closed or recorded."""
        if self.busy:
            return "Something else is still running."
        entry = self._entry(game_id)
        problem = lt.start_for_player(entry)
        return problem or (f"Starting {entry.name}. It can take a moment. "
                           "TravelReady does not record or close this start.")

    def library(self):
        trip, causes = offline.Trip.load(), self._causes()
        return tuple(self._game(i, trip, causes) for i in self.state.identities)

    def app_settings(self) -> AppSettings:
        prefs = Preferences.load()
        states = {True: "Found", False: "Not installed", None: "Could not check"}
        return AppSettings(
            self._device,
            tuple((name, "Looking…" if key not in self._launchers else
                   "Not needed to play" if key == "gog" and self._launchers[key] is False else
                   states[self._launchers[key]]) for key, name in STORES.items()),
            (Source("deckverified", "Deck Verified", prefs.deck_verified),),
            tuple(Backup(b.backup_path, b.game_name or Path(b.original_path).name,
                         _when(b.created_at)) for b in tx.list_backups()),
            prefs.preset if prefs.preset in catalog.PRESETS else "balanced",
            catalog.can_write_any(),
        )

    def view(self):
        prefs = Preferences.load()
        return str(prefs.games_sort), str(prefs.games_store), str(prefs.games_status)

    def set_view(self, sort: str, store: str, status: str) -> None:
        prefs = Preferences.load()
        prefs.games_sort, prefs.games_store, prefs.games_status = sort, store, status
        prefs.save()

    # -- settings ------------------------------------------------------------
    def _settings_key(self, entry: GameEntry) -> tuple:
        prefs = Preferences.load()
        return entry.id, catalog.preset_for(entry, prefs), prefs.deck_verified

    def game_page(self, game_id: str) -> Optional[GamePage]:
        identity = self._identity(game_id)
        inst = identity.best_installation() if identity else None
        if inst is None:
            return None
        game = self._game(identity, offline.Trip.load(), self._causes())
        entry = inst.entry
        key = self._settings_key(entry)
        cached = self._previews.get(key)
        if isinstance(cached, tuple) and cached[0].file_hash != _hash(cached[0].file_path):
            del self._previews[key]             # the game changed its file
            cached = None
        if cached is None:
            self._look_up(game_id, entry, key)
            return GamePage(game, GameSettings(key[1], loading=True), self._sizes.get(game_id, ""))
        size = self._sizes.get(game_id, "")
        if isinstance(cached, str):
            return GamePage(game, GameSettings(key[1], blocked_reason=cached, can_apply=False),
                            size)
        preview, can_undo = cached
        rows = tuple(
            Setting(pretty(r.setting), pretty(r.current) if r.current is not None else None,
                    pretty(r.proposed), r.applicable,
                    r.changed if r.applicable
                    else str(r.current or "").lower() != r.proposed.lower())
            # What will change comes first, so it is on screen without scrolling.
            for r in sorted(preview.rows, key=lambda r: (not r.changed, not r.applicable)))
        already = preview.reason == ALREADY_SET
        status, undo_warning = _written(preview.file_path)
        if already:
            status = " ".join(filter(None, (status, "Nothing to change: already set this way.")))
        safety = ("No anti-cheat found. The file is backed up first."
                  if preview.can_apply else "")
        return GamePage(game, GameSettings(
            key[1], rows, preview.source, "" if already else preview.reason,
            " ".join(preview.notes), preview.can_apply, can_undo, status=status,
            safety=safety, undo_warning=undo_warning), size)

    def _look_up(self, game_id: str, entry: GameEntry, key: tuple) -> None:
        if key in self._looking:
            return
        self._looking.add(key)

        def work() -> None:
            self._sizes[game_id] = size_on_disk(entry)
            try:
                preview = catalog.preview(entry, key[1], reports=None if key[2] else [])
                result = (preview, _can_undo(preview.file_path))
            except Exception as exc:        # shown on the page, not lost on a thread
                result = f"The settings could not be worked out: {plain_error(exc)}"
            self.post(lambda: arrived(result))

        def arrived(result) -> None:
            self._looking.discard(key)
            self._previews[key] = result
            if catalog.network_failed():
                self._unreached.add(key)
            if self.app and self.app.screen == "game" and self.app.game_id == game_id:
                self.app.refresh()

        threading.Thread(target=work, daemon=True).start()

    def opened(self, game_id: str) -> None:
        """A game page was opened: one more try if the services could not be reached."""
        identity = self._identity(game_id)
        if identity is None:
            return
        key = self._settings_key(identity.best_installation().entry)
        if catalog.network_failed() or key in self._unreached:
            catalog.retry_network()
            self._unreached.discard(key)
            self._previews.pop(key, None)

    def _entry(self, game_id: str) -> GameEntry:
        return self._identity(game_id).best_installation().entry

    def select_preset(self, game_id: str, preset: str) -> None:
        prefs = Preferences.load()
        prefs.game_presets[self._entry(game_id).id] = preset
        prefs.save()

    def set_default_preset(self, preset: str) -> None:
        prefs = Preferences.load()
        prefs.preset = preset
        prefs.save()

    def set_source(self, source_id: str, enabled: bool) -> None:
        prefs = Preferences.load()
        prefs.deck_verified = enabled
        prefs.save()

    def apply(self, game_id: str) -> Optional[str]:
        entry = self._entry(game_id)
        cached = self._previews.get(self._settings_key(entry))
        if not isinstance(cached, tuple):
            return "The settings are still being looked up."

        def done(_record) -> None:
            self._previews.clear()
            self.app.refresh()

        return self._task("Applying the settings",
                          lambda: catalog.apply(entry, cached[0]), done)

    def undo(self, game_id: str) -> Optional[str]:
        entry = self._entry(game_id)

        def done(_record) -> None:
            self._previews.clear()
            self.app.refresh()

        return self._task("Undoing", lambda: catalog.undo(entry), done)

    def restore_backup(self, backup_id: str) -> Optional[str]:
        backup = next((b for b in tx.list_backups() if b.backup_path == backup_id), None)
        if backup is None:
            return "That backup is no longer there."
        entries = [e for e in self.state.entries if e.name == backup.game_name]
        if not entries:             # unknown counts as protected
            return (f"{backup.game_name or 'This game'} is no longer in your list, so its "
                    "protection cannot be checked. Add it again, then restore.")

        def work():
            for entry in entries:
                problems = tx.check_preconditions(entry, None, backup.original_path)
                if problems:
                    raise tx.TransactionError(" ".join(problems))
            return tx.restore_game_settings(backup)

        def done(_result) -> None:
            self._previews.clear()
            self.app.refresh()
            self.app.dialog("Restored", f"{backup.game_name}: the settings file was put back.")

        return self._task("Restoring", work, done)

    def optimise(self) -> Optional[str]:
        entries = self._entries()
        source = Preferences.load().deck_verified

        catalog.retry_network()
        self._previews.clear()

        def work():
            lines, changed = [], 0
            show, _ = self._progress("Optimising", len(entries))
            for number, entry in enumerate(entries, 1):
                if self.cancel_event.is_set():
                    lines.append(("Stopped", "the rest were not touched"))
                    break
                show(f"[{number}/{len(entries)}] {entry.name}")
                try:
                    preview = catalog.preview(
                        entry, catalog.preset_for(entry, Preferences.load()),
                        reports=None if source else [])
                    if preview.can_apply:
                        catalog.apply(entry, preview)
                        changed += 1
                        lines.append((entry.name, "Changed"))
                    else:
                        lines.append((entry.name, preview.reason))
                except Exception as exc:    # one game must not end the rest
                    lines.append((entry.name, plain_error(exc)))
            return changed, lines

        def done(result) -> None:
            changed, lines = result
            self._previews.clear()
            self.app.refresh()
            self.app.choose(f"Changed {changed} of {len(entries)} games" if changed
                            else "No game settings were changed", lines,
                            columns=(0.0, 0.34))

        return self._task("Optimising", work, done, len(entries))

    # -- preparing -----------------------------------------------------------
    def set_return_date(self, day: Optional[date]) -> None:
        offline.set_trip(return_date=day.isoformat() if day else "")

    def prepare(self, game_id: Optional[str] = None) -> None:
        """Ask for the date, plan once, show that list, run exactly it. One game or all."""
        only = [game_id] if game_id else []
        if not self.state.identities:
            self.scan()
            return
        back = offline.Trip.load().return_date
        if back is None or back < date.today():
            def chosen(day) -> None:
                self.set_return_date(day)
                self.app.refresh()
                self._ask_xbox(only)

            self.app.pick_date("When are you back?", None, chosen,
                               extra=("No date", lambda: chosen(None)))
            return
        self._ask_xbox(only)

    def _ask_xbox(self, only: Sequence[str] = ()) -> None:
        def plan() -> None:
            self._plan(only)

        if (offline.Trip.load().xbox_offline_since
                or not any(e.launcher == "xbox" for e in
                           ([self._entry(only[0])] if only else self._entries()))):
            plan()
            return

        def since(day: date) -> None:
            offline.set_trip(xbox_offline_since=day.isoformat())
            plan()

        self.app.dialog(
            "Xbox offline play",
            "Is Xbox app > Settings > App > Offline permissions enabled on this device? "
            "Only launches after it was turned on count.",
            (("Cancel", None), ("Not yet", plan),
             ("On from today", lambda: since(date.today())),
             ("On since earlier", lambda: self._ask_xbox_date(plan))))

    def _ask_xbox_date(self, then: Optional[Callable[[], None]] = None) -> None:
        def chosen(day: date) -> None:
            offline.set_trip(xbox_offline_since=day.isoformat())
            (then or self._plan)()

        self.app.pick_date("Offline permissions on since", date.today(), chosen,
                           minimum=None, maximum=date.today())

    def _plan(self, only: Sequence[str] = ()) -> Optional[str]:
        identities = [i for i in self.state.identities if not only or i.key in only]
        options = prepare_run.PrepareOptions()

        def work():
            blockers, warnings = prepare_run.preflight()
            plan = prepare_run.plan_run(identities, options, env=environment.current())
            update = checks.update_warning([i.best_installation().entry for i in plan[0]])
            return blockers, ([update] if update else []) + warnings, plan

        def done(result) -> None:
            blockers, warnings, (targets, skipped) = result
            names = {i.key: i.canonical_title for i in identities}
            if blockers:
                self.app.dialog("Cannot start yet", " ".join(blockers))
            elif not targets:
                self.app.choose("Nothing to launch",
                                [(names[k], why) for k, why in skipped.items()],
                                columns=(0.0, 0.34))
            else:
                self.app.choose(
                    f"Start {len(targets)} game{'' if len(targets) == 1 else 's'}?",
                    [(i.canonical_title, _store(i.best_installation().entry.launcher))
                     for i in targets],
                    message=" ".join(warnings + [
                        "Each one is started and closed, one at a time."]),
                    columns=(0.0, 0.7),
                    buttons=(("Cancel", None),
                             ("Start", lambda: self._run(identities, options,
                                                         (targets, skipped)))))

        return self._task("Checking what needs doing", work, done)

    def _run(self, identities, options, plan) -> Optional[str]:
        saved = prepare_run.load_run() if options.resume else None
        total = len(plan[0]) if plan else len(saved.remaining) if saved else 0
        show, game_done = self._progress("Preparing", total)

        def work():
            return prepare_run.run_preparation(
                identities, options, env=environment.current(), plan=plan,
                on_progress=show, on_game=game_done, stop_event=self.cancel_event)

        def done(run) -> None:
            if not self._try_save():
                run.unsaved.append("your game list")
            self.state.invalidate_readiness()
            self.app.refresh()
            self.check_again()      # Steam may have taken updates during the run
            text = prepare_run.render_run_report(run, self.state.identities)
            buttons = [("Close", None)]
            if run.causes:
                keys = list(run.causes)
                buttons.append((f"Retry {len(keys)}", lambda: self._plan(keys)))
            summary, *rest = text.splitlines()      # a stop reason is long: wrap it
            self.app.choose("Preparation", [(line,) for line in rest if line],
                            message=summary, columns=(0.0,), buttons=buttons)

        return self._task("Preparing", work, done, total)

    def _offer_resume(self) -> None:
        run = prepare_run.load_run()
        if run and run.resumable:
            self.app.dialog(
                "Continue the last run?",
                f"It stopped after {run.completed} of {run.total} games.",
                (("Not now", None), ("Continue", self.resume)))

    def resume(self) -> Optional[str]:
        run = prepare_run.load_run()
        if not (run and run.resumable):
            return "There is no unfinished run."
        return self._run(self.state.identities,
                         prepare_run.PrepareOptions(resume=True), None)

    def rehearse(self, game_id: Optional[str]) -> None:
        identities = [i for i in self.state.identities if game_id in (None, i.key)]

        def work():
            show, game_done = self._progress("Rehearsing")
            return prepare_run.run_rehearsal(identities, on_progress=show, on_game=game_done,
                                             stop_event=self.cancel_event)

        def done(state) -> None:
            self._try_save()
            self.state.invalidate_readiness()
            self.app.refresh()
            results = [(e.name, r.status) for e, r in getattr(state, "completed", []) if r]
            failed = [name for name, status in results if status != lt.STATUS_PASS]
            summary = [f"Proven offline: {len(results) - len(failed)}. "
                       f"Did not start: {len(failed)}."] if results else []
            summary += [getattr(state, "halted_reason", ""), "Turn airplane mode off again."]
            message = " ".join(part for part in summary if part)
            if failed:
                self.app.choose("Rehearsal", [(name,) for name in failed], message=message,
                                columns=(0.0,))
            else:
                self.app.dialog("Rehearsal", message)

        self.app.dialog(
            "Rehearse offline",
            "Turn on airplane mode and unplug any network cable, then press Start. Games "
            "already started online are started and closed one at a time.",
            (("Cancel", None), ("Airplane mode settings", self._airplane_then(game_id)),
             ("Start", lambda: self._task("Rehearsing", work, done))))

    def _airplane_then(self, game_id):
        def go() -> None:
            offline.open_airplane_settings()
            self.rehearse(game_id)          # ask again, so Start is one press away

        return go

    def stop(self) -> None:
        self.runner.cancel()

    def _start_games(self, entries: List[GameEntry]) -> Optional[str]:
        """Start and close these, so any store sign-in window shows up now."""
        show, game_done = self._progress("Starting", len(entries))

        def work():
            def finished(entry, result) -> None:
                if result is not None:
                    lt.record(entry, result)
                game_done(entry)

            started: List[str] = []

            def starting(entry) -> None:
                started.append(entry.name)
                show(f"[{len(started)}/{len(entries)}] {entry.name}")

            return lt.run_sequential_queue(entries, mode=lt.MODE_SMOKE, on_result=finished,
                                           on_start=starting,
                                           on_progress=show, stop_event=self.cancel_event)

        def done(state) -> None:
            self._try_save()
            self.app.refresh()
            self.app.dialog("Done", getattr(state, "halted_reason", "")
                            or "If a store asked you to sign in, do that and try again.")

        return self._task("Starting", work, done, len(entries))

    def _confirm_start(self, entries: List[GameEntry]) -> None:
        if not entries:
            self.app.dialog("Nothing to start", "Scan for games first.")
            return
        self.app.dialog(
            "Start and close these games?",
            ", ".join(f"{e.name} ({_store(e.launcher)})" for e in entries),
            (("Cancel", None), ("Start", lambda: self._start_games(entries))))

    def _one_per_store(self) -> Optional[str]:
        entries = self._entries()
        return self._task("Choosing one game per store",
                          lambda: lt.one_per_store(entries), self._confirm_start)

    # -- adding and removing -------------------------------------------------
    def scan(self) -> Optional[str]:
        folders = load_scan_folders(data_file(SCAN_FOLDERS_FILE)) or _legacy_scan_folders()
        show, _ = self._progress("Scanning")

        def work():
            return discovery.auto_scan(cancel_event=self.cancel_event, progress=show,
                                       custom_folders=folders)

        def done(found) -> None:
            merged, added, updated = merge_library_updates(self.state.entries, found)
            launchers.forget_presence()
            classification.clear_evidence_cache()
            self._changed(merged)
            self.app.refresh()
            self._probe()
            self.app.dialog("Scan finished",
                            f"{added} new, {updated} updated. "
                            f"{len(self.state.identities)} games in your library.")

        return self._task("Scanning for games", work, done)

    def _add_folder(self) -> None:
        def chosen(folder: str) -> None:
            folders = load_scan_folders(data_file(SCAN_FOLDERS_FILE)) or _legacy_scan_folders()
            if folder not in folders:
                atomic_write(data_file(SCAN_FOLDERS_FILE), json.dumps(folders + [folder]))
            self.scan()

        self.app.browse("Choose a folder that holds games", chosen)

    def _add_game(self) -> None:
        def chosen(path: str) -> None:
            folder = os.path.dirname(path)
            program = os.path.normcase(os.path.normpath(path))
            known = next((e for e in self.state.entries if e.exe_path
                          and os.path.normcase(os.path.normpath(e.exe_path)) == program), None)
            if known:
                self._mark([known], classification.OVERRIDE_GAME)
                self.app.refresh()
                self.app.dialog("Added", f"{known.name} is already in your list.")
                return
            entry = GameEntry(
                name=os.path.basename(folder) or Path(path).stem,
                launcher=discovery.infer_launcher_from_path(path), source="manual",
                exe_path=path, install_dir=folder, working_dir=folder,
                expected_process=os.path.basename(path), launch_method="exe",
                origin="manual", category_override=classification.OVERRIDE_GAME)
            self._changed(self.state.entries + [entry])
            self.app.refresh()
            self.app.dialog("Added", entry.name)

        self.app.browse("Choose the game's program", chosen, suffixes=(".exe",))

    def _mark(self, entries: Sequence[GameEntry], value: str) -> None:
        for entry in entries:
            classification.set_override(entry, value)
        self._changed(self.state.entries)

    def _hidden_games(self) -> None:
        hidden = sorted(self.state.non_games, key=lambda e: name_key(e.name))

        def pick(index: int) -> str:
            self._mark([hidden[index]], classification.OVERRIDE_GAME)
            return f"{hidden[index].name} is now counted as a game."

        self.app.choose(
            "Found but not counted as games",
            [(e.name, classification.classify_entry(e).reason) for e in hidden],
            message="Select one to count it as a game." if hidden else "Nothing is hidden.",
            on_pick=pick, columns=(0.0, 0.34),
            buttons=(("Close", None),))

    def _import(self) -> None:
        def chosen(path: str) -> None:
            try:
                imported, message = import_games(Path(path))
            except (ValueError, OSError) as exc:
                self.app.dialog("Import failed", plain_error(exc))
                return
            merged, added, updated = merge_library_updates(self.state.entries, imported)
            self._changed(merged)
            self.app.refresh()
            self.app.dialog("Imported", f"{message} {added} new, {updated} updated.")

        self.app.browse("Choose a library file", chosen, suffixes=(".json", ".csv", ".txt"))

    def _export(self) -> None:
        def chosen(folder: str) -> None:
            path = Path(folder) / "TravelReady library.json"
            export_games(self.state.entries, path)
            self.app.dialog("Exported", str(path))

        self.app.browse("Choose where to save the library", chosen)

    def _trip_report(self) -> None:
        trip, causes = offline.Trip.load(), self._causes()
        games = sorted((self._game(i, trip, causes) for i in self.state.identities),
                       key=lambda g: (g.status, name_key(g.name)))
        lines = [f"TravelReady {__version__} trip report, {date.today():%d %b %Y}",
                 f"Return date: {trip.return_date:%d %b %Y}" if trip.return_date
                 else "Return date: not set", ""]
        for g in games:
            lines += [f"{g.name} [{g.store}]: {g.badge}", f"    {g.explanation}"]

        def save(folder: str) -> None:
            path = Path(folder) / "TravelReady trip report.txt"
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.app.dialog("Saved", str(path))

        self.app.choose("Trip report", [(line,) for line in lines], columns=(0.0,),
                        buttons=(("Close", None), ("Save to a folder", lambda: self.app.browse(
                            "Choose where to save the report", save))))

    def _diagnostics(self) -> Optional[str]:
        def work():
            return doctor.run_doctor(library_path=data_file(LIBRARY_FILE))

        def done(report) -> None:
            self.app.choose(
                "Diagnostics",
                [(f.name, _finding(f)) for f in report.findings],
                message=f"TravelReady {__version__}. Data: {data_dir()}",
                columns=(0.0, 0.34))

        return self._task("Checking this PC", work, done)

    def problem_report(self) -> Optional[str]:
        device, identities = self._device, self.state.identities
        return self._task("Collecting the report", lambda: report.build(device, identities),
                          self._show_report)

    def _show_report(self, files) -> None:
        names = list(files)

        def pick(index: int) -> None:
            self.app.choose(names[index],
                            [(line,) for line in report.lines_of(files[names[index]])],
                            columns=(0.0,),
                            buttons=(("Back", lambda: self._show_report(files)),))

        def save(folder: str) -> None:
            try:
                path = report.save(files, folder)
            except OSError as exc:
                self.app.dialog("The report was not saved", plain_error(exc))
                return
            self.app.dialog("Saved", f"{path.name} is in the folder you chose. "
                                     "Nothing was sent.")

        self.app.choose(
            "Problem report", [(name, f"{len(files[name].splitlines())} lines")
                               for name in names],
            message="These files go into one zip. Select one to read it. Names, IDs and "
                    "folders are removed; game names stay. Nothing is sent.",
            columns=(0.0, 0.7), on_pick=pick,
            buttons=(("Cancel", None), ("Save to a folder", lambda: self.app.browse(
                "Choose where to save the report", save))))

    def _choose_device(self) -> None:
        keys = [""] + list(device_mod.KNOWN_DEVICES)
        names = ["Detect automatically"] + [device_mod.device_name(k) for k in keys[1:]]

        def pick(index: int) -> None:
            set_device_override(keys[index])
            self._previews.clear()
            self._device = "Looking…"
            self._probe()

        self.app.choose("Which device is this?", [(n,) for n in names], on_pick=pick,
                        columns=(0.0,), buttons=(("Cancel", None),))

    def _forget(self, identity) -> None:
        ids = {inst.entry.id for inst in identity.installations}

        def remove() -> None:
            self._changed([e for e in self.state.entries if e.id not in ids])
            self.app.show("games")

        self.app.dialog(
            f"Remove {identity.canonical_title}?",
            "It leaves the list; nothing is uninstalled. A later scan can find it again.",
            (("Cancel", None), ("Remove", remove)))

    # -- menus ---------------------------------------------------------------
    def actions(self, where: str, game_id: Optional[str] = None):
        """``(label, action)`` pairs for a menu on the games, game or settings screen."""
        if where == "games":
            return (("Add a folder of games", self._add_folder),
                    ("Add one game by its program", self._add_game),
                    ("Hidden games and other programs", self._hidden_games),
                    ("Import a library file", self._import),
                    ("Export the library", self._export))
        if where == "tools":
            return (("Set the return date", self.app.pick_return_date),
                    ("Xbox offline permissions: since when",
                     lambda: self._ask_xbox_date(self.app.refresh)),
                    ("Start one game per store (sign-in check)", self._one_per_store),
                    ("Rehearse every game offline", lambda: self.rehearse(None)),
                    ("Open airplane mode settings", offline.open_airplane_settings),
                    ("Continue an unfinished run", self.resume),
                    ("Trip report", self._trip_report),
                    ("Choose this device", self._choose_device),
                    ("Diagnostics", self._diagnostics))
        identity = self._identity(game_id)
        if identity is None:
            return ()
        entries = [inst.entry for inst in identity.installations]
        best = identity.best_installation()

        def result(value: str):
            def mark() -> None:
                for entry in entries:
                    entry.last_result = value
                    entry.offline_failed_at = ""
                    if value == lt.STATUS_FAIL:
                        entry.offline_verified_at = ""
                    if not value:
                        entry.online_launch_at = entry.offline_verified_at = ""
                self.state.invalidate_readiness()
                self._save()

            return mark

        def hide() -> None:
            self._mark(entries, classification.OVERRIDE_NOT_GAME)
            self.app.show("games")

        return (("Start it now (sign-in check)", lambda: self._confirm_start([best.entry])),
                ("Mark: it started for me", result(lt.STATUS_MANUAL)),
                ("Mark: it did not start", result(lt.STATUS_FAIL)),
                ("Forget its results", result("")),
                ("It is not a game (hide it)", hide),
                ("Remove from the library", lambda: self._forget(identity)),
                ("Open the ROG Ally Life guide in the browser",
                 lambda: webbrowser.open(_guide_url(identity.canonical_title))))

def size_on_disk(entry: GameEntry) -> str:
    """What Steam's manifest says the game takes, as "61 GB"; ``''`` if not known."""
    found = re.search(r'"SizeOnDisk"\s+"(\d{1,15})"', checks.manifest(entry))
    size = int(found[1]) if found else 0
    if size >= 1024 ** 3:
        return f"{round(size / 1024 ** 3)} GB"
    return f"{max(1, round(size / 1024 ** 2))} MB" if size else ""


def _minutes(names: Sequence[str]) -> Optional[int]:
    """About how long starting these takes, from how long starts took before.

    A game with no history counts as the middle one; with none at all, ``None``.
    """
    took: Dict[str, float] = {}
    for record in history.load_history(data_file("history.json")):
        try:
            seconds = (datetime.fromisoformat(record["finished_at"])
                       - datetime.fromisoformat(record["started_at"])).total_seconds()
        except (KeyError, TypeError, ValueError):
            continue
        if record.get("status") != lt.STATUS_STOPPED and 0 < seconds < 3600:
            took[str(record.get("name"))] = seconds         # the newest wins
    if not took or not names:
        return None
    usual = sorted(took.values())[len(took) // 2]
    return max(1, round(sum(took.get(name, usual) for name in names) / 60))


def _guide_url(game_name: str) -> str:
    """The ROG Ally Life search for this game. Only ever opened in the browser."""
    slug = re.sub(r"[^a-z0-9]+", "-", game_name.lower()).strip("-")
    return f"https://rogallylife.com/?s={slug}"


def device_label(found, spec) -> str:
    """What Settings says about this machine, from what was actually read."""
    if found.known:
        return found.name
    if found.family:
        head = f"{found.family} (the exact model could not be told)"
    else:
        head = "Windows PC (not a known handheld)"
    read = ", ".join(part for part in (spec.model and f"Model {spec.model}", spec.cpu) if part)
    return "\n".join(line for line in (head, read, "Presets are estimates for this device.")
                     if line)


def _finding(finding) -> str:
    lead = {"WARN": "Check: ", "FAIL": "Problem: "}.get(finding.status, "")
    return lead + (finding.detail or "OK")


def _when(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime("%d %b, %H:%M")
    except ValueError:
        return stamp


def _hash(path: str) -> str:
    """The file's hash, or ``''`` when there is no file to read."""
    try:
        return tx.file_hash(path) if path and os.path.isfile(path) else ""
    except OSError:
        return ""


def _written(path: str):
    """``(what to say about the last apply, what to ask before undoing it)``."""
    last = catalog.last_write(path)
    if last is None:
        return "", ""
    when = _when(last.at)
    if not last.rewritten:
        changes = ", ".join(f"{pretty(s)} {pretty(before)} \u2192 {pretty(after)}"
                            for s, (_k, _s, before, after) in last.values.items())
        return f"Written {when}: {changes}.", ""
    lost = ", ".join(pretty(s) for s in last.lost)
    return (f"The game has rewritten its settings file since {when}. "
            + (f"No longer set: {lost}." if lost else "The values written are still in it."),
            "The game has changed this file since TravelReady wrote it. Undo puts the whole "
            "old file back, so those later changes are lost.")


def _can_undo(path: str) -> bool:
    """Whether ``catalog.undo`` has something to put back."""
    if not path or not os.path.isfile(path):
        return False
    same, current = os.path.normcase(path), tx.file_hash(path)
    return any(os.path.normcase(b.original_path) == same and b.sha256 != current
               for b in tx.list_backups())
