"""cli.py - command-line interface to TravelReady.

Every capability the GUI offers is available here, which keeps the engine
testable and makes the tool usable over a remote session on the handheld.

Commands
--------
``scan``              discover installed games and update the library
``list``              show the library, optionally filtered by launcher
``test``              launch and verify games
``prepare``           Prepare-for-Travel over a launcher tab or the whole library
``status``            readiness dashboard
``report``            the trip report
``history``           recent test results
``settings show``     current vs proposed for a preset; writes no game file
``settings dry-run``  print the exact diff a write would produce
``settings apply``    apply a preset with a backup (asks first unless --yes)
``settings undo``     put the settings file back
``settings preset``   choose battery, balanced or performance
``catalog check``     validate every game file
``settings restore``  restore a configuration backup
``device``            which device this is, and how TravelReady decided
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from . import (
    checks,
    __version__, classification, device as device_mod, discovery,
    doctor as doctor_mod, environment, history, identity as identity_mod,
    launch_tester as lt, launchers, offline, preferences, preparation, prepare_run, readiness,
)
from .apppaths import data_file, window_open
from .textnorm import name_key
from .library import (
    GameEntry, LIBRARY_FILE, SCAN_FOLDERS_FILE, LAUNCHERS, export_games,
    import_games, load_library, load_scan_folders, merge_library_updates,
    save_library,
)
from .optimiser import catalog as opt_catalog
from .optimiser import transaction as opt_tx
from .optimiser.model import (
    DEVICE_UNKNOWN, KNOWN_DEVICES, device_name,
)
def _library_path(args) -> Path:
    return Path(args.library) if getattr(args, "library", None) else data_file(LIBRARY_FILE)


def _history_path(args) -> Path:
    return Path(args.history) if getattr(args, "history", None) else data_file("history.json")


def _load(args) -> List[GameEntry]:
    entries, message = load_library(_library_path(args))
    if not getattr(args, "quiet", False):
        print(message, file=sys.stderr)
    return entries


def _filtered(entries: Sequence[GameEntry], args) -> List[GameEntry]:
    out = list(entries)
    if getattr(args, "launcher", None):
        out = [e for e in out if e.launcher == args.launcher]
    if getattr(args, "name", None):
        needle = args.name.strip().lower()
        out = [e for e in out if needle in e.name.lower()]
    return out


def _progress(message: str) -> None:
    print(f"  {message}", file=sys.stderr)


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_scan(args) -> int:
    if args.explain:
        entries = _load(args)
        print(classification.classification_report(entries))
        return 0
    folders = load_scan_folders(data_file(SCAN_FOLDERS_FILE))
    print("Scanning for installed games...", file=sys.stderr)
    found = discovery.auto_scan(sources=args.sources or None,
                                progress=_progress if args.verbose else None,
                                custom_folders=folders)
    existing = _load(args)
    merged, added, updated = merge_library_updates(existing, found)
    save_library(merged, _library_path(args))
    games, non_games = classification.split_games(merged)
    identities = identity_mod.build_identities(games)
    print(f"Discovered {len(found)} entries: {added} new, {updated} updated.")
    print(f"Library: {len(merged)} entries \u2192 {len(games)} games "
          f"({len(identities)} distinct), {len(non_games)} non-games excluded.")
    print("Run 'travelready scan --explain' to see why anything was excluded.")
    return 0


def cmd_list(args) -> int:
    loaded = _load(args)
    if not getattr(args, "all", False):
        # Ensure CLI game listings exclude non-game shortcuts
        loaded = [e for e in loaded
                  if not ((e.launch_method == "shortcut" or getattr(e, "source", "") == "shortcut")
                          and not classification.classify_entry(e).is_game)]
        entries = _filtered(loaded, args)
    else:
        entries = _filtered(loaded, args)
    if args.json:
        print(json.dumps([e.to_dict() for e in entries], indent=2))
        return 0
    counts = readiness.tab_counts(entries)
    print(f"{'GAME':<44} {'LAUNCHER':<10} {'STATE':<10} {'VERIFY':<8} LAST")
    print("-" * 92)
    for entry in sorted(entries, key=lambda e: (e.launcher, name_key(e.name))):
        state = readiness.state_of(entry)
        print(f"{entry.name[:43]:<44} {entry.launcher:<10} {state:<10} "
              f"{entry.verification:<8} {readiness.age_text(entry)}")
    print("-" * 92)
    print("  ".join(f"{tab}:{counts[tab]}" for tab in readiness.TAB_ORDER if counts[tab]))
    return 0


def _offline_statuses(entries: Sequence[GameEntry]) -> list:
    """``(game, status)`` for every game, in the words the window uses."""
    trip = offline.Trip.load()
    return [(i, offline.game_status(i, trip))
            for i in identity_mod.build_identities(entries)]


def cmd_status(args) -> int:
    entries = _filtered(_load(args), args)
    games = _offline_statuses(entries)
    print(f"Library: {len(games)} games")
    for name in offline.STATUSES:
        count = sum(1 for _, s in games if s.status == name)
        if count:
            print(f"  {name:<34} {count}")
    blind = [e for e in entries if not lt.build_detection_plan(e).has_any_signal]
    if blind:
        print(f"\n{len(blind)} game(s) cannot be verified automatically:")
        for entry in blind[:20]:
            print(f"  - {entry.name} ({entry.launcher})")
    return 0


def _run_tests(entries: Sequence[GameEntry], args, mode: str) -> int:
    results = []

    def tested(entry, result):
        lt.record(entry, result)
        results.append(result)
        marker = "PASS" if result.status == lt.STATUS_PASS else result.status
        print(f"    {entry.name}: {marker}  {result.outcome}")
        if result.failure_hint:
            print(f"    hint: {result.failure_hint}")

    def starting(entry):
        print(f"[{len(results) + 1}/{len(entries)}] {entry.name}", file=sys.stderr)

    state = lt.run_sequential_queue(
        entries, mode=mode,
        on_progress=_progress if args.verbose else None,
        cleanup=args.cleanup,
        smoke_duration=getattr(args, "smoke_duration", None),
        manual_confirm=_ask_manual if not args.no_prompt else None,
        on_start=starting, on_result=tested,
    )
    if state.halted_reason:
        print(state.halted_reason, file=sys.stderr)
    history.append_results(results, _history_path(args))
    entries_all, _ = load_library(_library_path(args))
    by_id = {e.id: e for e in entries}
    save_library([by_id.get(e.id, e) for e in entries_all], _library_path(args))
    summary = lt.summarize(results)
    print("\n" + "  ".join(f"{k}:{v}" for k, v in summary.items() if v))
    return 0 if summary.get(lt.STATUS_PASS) == summary.get("total") else 1


def _ask_manual(entry: GameEntry) -> bool:
    answer = input(f"    Did '{entry.name}' start correctly? [y/N] ").strip().lower()
    return answer in ("y", "yes")


def cmd_test(args) -> int:
    entries = _filtered(_load(args), args)
    if not entries:
        print("No games matched.", file=sys.stderr)
        return 2
    return _run_tests(entries, args, args.mode)


def _identities(args, entries=None):
    """The library as game identities, merged and classified."""
    entries = entries if entries is not None else _filtered(_load(args), args)
    games, _non_games = classification.split_games(entries)
    return identity_mod.build_identities(games)


def _environment(args):
    return environment.current(check_network=not getattr(args, "offline", False))


def cmd_doctor(args) -> int:
    """Diagnose the application, the environment, the library and the source."""
    report = doctor_mod.run_doctor(
        library_path=_library_path(args),
        check_network=not args.offline)
    print(report.describe())
    if args.fix:
        repairs = doctor_mod.apply_fixes(report)
        print()
        if repairs:
            print("Repaired:")
            for line in repairs:
                print(f"  [OK] {line}")
        else:
            print("Nothing to repair.")
        print("\nAnything involving credentials, DRM, anti-cheat or account "
              "state is never repaired automatically - follow the "
              "instructions above instead.")
    return 0 if report.healthy else 1


def cmd_ready(args) -> int:
    """Per-game travel readiness, with the reason for every verdict."""
    identities = _identities(args)
    if not identities:
        print("No games in the library. Run 'travelready scan' first.",
              file=sys.stderr)
        return 2
    env = _environment(args)
    if args.game:
        found = identity_mod.find_identity(identities, args.game)
        if found is None:
            matches = [i for i in identities
                       if args.game.strip().lower() in i.canonical_title.lower()]
            if len(matches) != 1:
                print(f"'{args.game}' matched {len(matches)} games.", file=sys.stderr)
                for i in matches[:10]:
                    print(f"  - {i.canonical_title}", file=sys.stderr)
                return 2
            found = matches[0]
        print(preparation.assess(found, env=env).describe())
        return 0

    reports = preparation.assess_all(identities, env=env)
    counts = preparation.summarise(reports)
    print(f"{'GAME':<40}{'LAUNCHER':<11}READINESS")
    print("-" * 73)
    for report in sorted(reports, key=lambda r: (
            preparation.READINESS_ORDER.index(r.readiness), r.game.lower())):
        if args.only and report.readiness != args.only:
            continue
        print(f"{report.game[:39]:<40}{report.launcher:<11}"
              f"{report.readiness.replace('_', ' ')}")
    print("-" * 73)
    print("  ".join(f"{v.replace('_', ' ')}: {counts[v]}"
                    for v in preparation.READINESS_ORDER if counts.get(v)))
    return 0


def cmd_launchers(args) -> int:
    """What each launcher supports, and whether it is installed."""
    env = _environment(args)
    print(launchers.capability_matrix())
    print()
    print("FULL = reliable \u00b7 PARTIAL = works when a precondition holds \u00b7 "
          "NONE = cannot \u00b7 UNKNOWN = not established")
    if env.windows:
        print()
        print("Installed on this machine:")
        for key in ("steam", "xbox", "ea", "epic", "ubisoft", "gog", "battlenet"):
            adapter = launchers.ADAPTERS[key]
            present = adapter.launcher_installed(refresh=True)
            mark = {True: "yes", False: "no", None: "unknown"}[present]
            print(f"  {adapter.display_name:<24}{mark}")
    else:
        print("\nLauncher detection needs Windows.")
    return 0


def cmd_prepare(args) -> int:
    """The primary workflow: prepare the library for offline play."""
    identities = _identities(args)
    if not identities:
        print("No games in the library. Run 'travelready scan' first.",
              file=sys.stderr)
        return 2
    env = _environment(args)
    options = prepare_run.PrepareOptions(
        launch=not args.no_launch,
        cleanup=not args.no_cleanup,
        smoke_duration=args.smoke_duration,
        reverify_ready=args.reverify,
        resume=args.resume,
    )
    if args.resume:
        existing = prepare_run.load_run()
        if existing is None or not existing.resumable:
            print("No interrupted run to resume; starting a fresh one.",
                  file=sys.stderr)
            options.resume = False

    if options.launch and not env.windows:
        print("Launching needs Windows. Assessing without launching instead.",
              file=sys.stderr)
        options.launch = False

    if window_open():       # both would write the same list
        print("TravelReady's window is open. Close it first, or prepare there.",
              file=sys.stderr)
        return 1

    if options.launch:
        blockers, warnings = prepare_run.preflight()
        update = checks.update_warning(
            [i.best_installation().entry for i in identities if i.best_installation()])
        for line in blockers + ([update] if update else []) + warnings:
            print(line, file=sys.stderr)
        if blockers:
            return 1

    def save_games(_entry=None):
        by_id = {e.id: e for i in identities for e in i.entries}
        save_library([by_id.get(e.id, e) for e in _load(args)], _library_path(args))

    run = prepare_run.run_preparation(
        identities, options, env=env,
        on_progress=_progress if args.verbose else None, on_game=save_games)
    save_games()

    print()
    print(prepare_run.render_run_report(run, identities))
    if run.resumable:
        print("Continue with: travelready prepare --resume")
    return 0 if run.status == prepare_run.STATUS_COMPLETE else 1


def cmd_rehearse(args) -> int:
    """Start each game with the network off; only this proves offline play."""
    if window_open():
        print("TravelReady's window is open. Close it first, or rehearse there.",
              file=sys.stderr)
        return 1
    if environment.network_answers():
        offline.open_airplane_settings()
        print("Turn on airplane mode (and unplug any network cable), then run "
              "'travelready rehearse' again.", file=sys.stderr)
        return 1
    identities = _identities(args)
    if not identities:
        print("No games in the library. Run 'travelready scan' first.",
              file=sys.stderr)
        return 2

    def save_games(_entry=None):
        by_id = {e.id: e for i in identities for e in i.entries}
        save_library([by_id.get(e.id, e) for e in _load(args)], _library_path(args))

    state = prepare_run.run_rehearsal(identities, on_progress=print,
                                      on_game=save_games)
    if state.halted_reason:
        print(state.halted_reason, file=sys.stderr)
        return 1
    return 0


def cmd_report(args) -> int:
    entries = _filtered(_load(args), args)
    games = sorted(_offline_statuses(entries), key=lambda g: name_key(g[0].canonical_title))
    print("=" * 60)
    print("TRAVELREADY TRIP REPORT")
    print("=" * 60)
    for name in offline.STATUSES:                   # worst first, as in the window
        rows = [g for g in games if g[1].status == name]
        if not rows:
            continue
        print(f"\n{name} ({len(rows)})")
        print("-" * 60)
        for identity, status in rows:
            installation = identity.best_installation()
            store = f" [{installation.entry.launcher}]" if installation else ""
            print(f"  {identity.canonical_title}{store}\n      {status.reason}")
    return 0


def cmd_history(args) -> int:
    rows = (history.for_game(_history_path(args), args.name, args.limit)
            if args.name else history.recent(_history_path(args), args.limit))
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    for row in rows:
        print(f"{row.get('finished_at', ''):<26} {row.get('status', ''):<16} "
              f"{row.get('name', '')}")
    return 0


def cmd_export(args) -> int:
    print(export_games(_filtered(_load(args), args), Path(args.path)))
    return 0


def cmd_import(args) -> int:
    imported, message = import_games(Path(args.path))
    existing = _load(args)
    merged, added, updated = merge_library_updates(existing, imported)
    save_library(merged, _library_path(args))
    print(f"{message} {added} new, {updated} updated.")
    return 0


_MARKS = {"game": classification.OVERRIDE_GAME,
          "not-game": classification.OVERRIDE_NOT_GAME, "auto": ""}


def cmd_mark(args) -> int:
    """Count an entry as a game, or not, whatever classification decides."""
    entries = _load(args)
    needle = args.game.strip().lower()
    matches = ([e for e in entries if e.name.strip().lower() == needle]
               or [e for e in entries if needle in e.name.lower()])
    names = sorted({e.name for e in matches}, key=name_key)
    if not matches:
        print(f"Nothing in the library is called '{args.game}'. "
              f"'travelready scan --explain' lists everything that was found.",
              file=sys.stderr)
        return 2
    if len(names) > 1:
        print(f"'{args.game}' matches {len(names)} entries. Use the full name:",
              file=sys.stderr)
        for name in names[:20]:
            print(f"  {name}", file=sys.stderr)
        return 2
    for entry in matches:
        classification.set_override(entry, _MARKS[args.mark_as])
    save_library(entries, _library_path(args))
    result = classification.classify_entry(matches[0])
    verdict = "counted as a game" if result.is_game else "not counted as a game"
    print(f"{names[0]}: {verdict} — {result.reason}")
    return 0


# -- settings ---------------------------------------------------------------

def _entry_for(args) -> Optional[GameEntry]:
    entries = _load(args)
    needle = args.game.strip().lower()
    exact = [e for e in entries if e.name.strip().lower() == needle]
    partial = exact or [e for e in entries if needle in e.name.lower()]
    if not partial:
        print(f"No game matching '{args.game}'.", file=sys.stderr)
        return None
    if len(partial) > 1 and not exact:
        print(f"'{args.game}' matched {len(partial)} games:", file=sys.stderr)
        for entry in partial[:10]:
            print(f"  - {entry.name}", file=sys.stderr)
        return None
    return partial[0]


def _preview(args, entry):
    prefs = preferences.Preferences.load()
    device = getattr(args, "device", "auto")
    return opt_catalog.preview(
        entry, args.preset or opt_catalog.preset_for(entry, prefs),
        device=None if device == "auto" else device, online=not args.offline)


def _print_preview(result) -> None:
    print(f"{result.game} - {result.preset.title()} preset")
    print(f"Source: {result.source}")
    if result.source_url:
        print(f"  {result.source_url}")
    for row in result.rows:
        how = "" if row.applicable else "  (set in the game's menu)"
        print(f"  {row.setting:<20} {row.current or '-':>8} -> {row.proposed}{how}")
    for note in result.notes:
        print(f"Note: {note}")
    print("Can be applied." if result.can_apply else f"Not applied: {result.reason}")


def cmd_settings_show(args) -> int:
    entry = _entry_for(args)
    if entry is None:
        return 2
    _print_preview(_preview(args, entry))
    return 0


def cmd_settings_dry_run(args) -> int:
    entry = _entry_for(args)
    if entry is None:
        return 2
    result = _preview(args, entry)
    print(opt_catalog.diff(entry, result) or f"Nothing to change: {result.reason}")
    return 0


def cmd_settings_apply(args) -> int:
    entry = _entry_for(args)
    if entry is None:
        return 2
    result = _preview(args, entry)
    _print_preview(result)
    if not result.can_apply:
        return 0
    print(opt_catalog.diff(entry, result))
    if not args.yes:
        answer = input("\nApply these changes? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Nothing was changed.")
            return 0
    try:
        record = opt_catalog.apply(entry, result)
    except opt_tx.TransactionError as exc:
        print(f"Not applied: {exc}", file=sys.stderr)
        return 1
    except opt_tx.CriticalRestoreError as exc:
        print(f"CRITICAL: {exc}", file=sys.stderr)
        return 3
    print(f"Applied {', '.join(record.applied)} to {record.file_path}")
    print(f"Backup: {record.backup['backup_path']}")
    return 0


def cmd_settings_undo(args) -> int:
    entry = _entry_for(args)
    if entry is None:
        return 2
    try:
        record = opt_catalog.undo(entry)
    except opt_tx.TransactionError as exc:
        print(f"Not undone: {exc}", file=sys.stderr)
        return 1
    except opt_tx.CriticalRestoreError as exc:
        print(f"CRITICAL: {exc}", file=sys.stderr)
        return 3
    print(f"Restored {record.file_path}")
    return 0


def cmd_settings_preset(args) -> int:
    """Choose the library's preset, or one game's own."""
    prefs = preferences.Preferences.load()
    if args.game:
        entry = _entry_for(args)
        if entry is None:
            return 2
        if args.name == "default":
            prefs.game_presets.pop(entry.id, None)
        else:
            prefs.game_presets[entry.id] = args.name
    elif args.name == "default":
        print("'default' clears one game's choice; name the game.", file=sys.stderr)
        return 2
    else:
        prefs.preset = args.name
    prefs.save()
    print(f"{args.game or 'Library'}: {args.name}")
    return 0


def cmd_catalog_check(args) -> int:
    problems = opt_catalog.check(args.directory)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print("All game files are valid.")
    return 0


def cmd_settings_restore(args) -> int:
    backups = opt_tx.list_backups()
    if not backups:
        print("No backups found.")
        return 2
    if args.list or not args.game:
        for index, backup in enumerate(backups, 1):
            print(f"{index:>3}. {backup.created_at}  {backup.game_name}  "
                  f"{backup.original_path}")
        return 0
    needle = args.game.strip().lower()
    matches = [b for b in backups if needle in b.game_name.lower()]
    if not matches:
        print(f"No backup for '{args.game}'.", file=sys.stderr)
        return 2
    backup = matches[0]
    if not args.yes:
        answer = input(f"Restore {backup.original_path} from "
                       f"{backup.created_at}? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            return 0
    opt_tx.restore_game_settings(backup)
    print(f"Restored {backup.original_path}")
    return 0


def cmd_device(args) -> int:
    """Which device this is, and how TravelReady decided."""
    if args.set and args.auto:
        print("Choose one of --set or --auto.", file=sys.stderr)
        return 2
    if args.set:
        if args.set not in KNOWN_DEVICES:
            print(f"Unknown device '{args.set}'. Choose one of: "
                  f"{', '.join(KNOWN_DEVICES)}.", file=sys.stderr)
            return 2
        preferences.set_device_override(args.set)
        print(f"Device set to {device_name(args.set)}. Use --auto to return to detection.")
    elif args.auto:
        preferences.set_device_override("")
        print("Device detection restored.")
    spec = device_mod.current_spec()
    chosen = device_mod.resolve_device(spec=spec)
    if args.json:
        print(json.dumps({"device_class": chosen.device_class, "origin": chosen.origin,
                          "reason": chosen.reason, "detected": device_mod.classify(spec).device_class,
                          "spec": spec.to_dict()}, indent=2))
        return 0
    print(device_mod.describe(spec, chosen))
    detected = device_mod.classify(spec)
    if chosen.origin != "detected" and detected.device_class != chosen.device_class:
        print(f"\nDetection alone would say: {detected.name} — {detected.reason}")
    if chosen.device_class == DEVICE_UNKNOWN:
        print("\nRecommendations are shown for reference only on an unrecognised device.")
        print(f"If this is one of the supported handhelds, choose it: "
              f"travelready device --set <{'|'.join(KNOWN_DEVICES)}>")
    return 0


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------

def add_trip(p) -> None:
    p.add_argument("--return-date", help="YYYY-MM-DD you are back; \"\" clears it")
    p.add_argument("--xbox-offline-since",
                   help="YYYY-MM-DD you turned on Offline permissions in the Xbox app")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="travelready",
        description="Prepare a Windows gaming handheld for offline travel.")
    parser.add_argument("--version", action="version", version=f"TravelReady {__version__}")
    parser.add_argument("--library", help="path to games.json")
    parser.add_argument("--history", help="path to history.json")
    parser.add_argument("-q", "--quiet", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_filters(p):
        p.add_argument("--launcher", choices=LAUNCHERS)
        p.add_argument("--name", help="substring match on the game name")

    p = sub.add_parser("device", help="which device this is, and how TravelReady decided")
    p.add_argument("--set", metavar="CLASS",
                   help=f"choose the device yourself ({', '.join(KNOWN_DEVICES)})")
    p.add_argument("--auto", action="store_true", help="return to automatic detection")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_device)

    p = sub.add_parser("scan", help="discover installed games")
    p.add_argument("--sources", nargs="*", choices=list(discovery.AUTO_SCAN_SOURCES))
    p.add_argument("--explain", action="store_true",
                   help="show how each library entry was classified, and why")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("doctor", help="diagnose the application and environment")
    p.add_argument("--fix", action="store_true",
                   help="repair TravelReady's own local state where it is safe to")
    p.add_argument("--offline", action="store_true", help="skip the network check")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("ready", help="per-game travel readiness, with reasons")
    add_filters(p)
    p.add_argument("game", nargs="?", help="one game, for the full check list")
    p.add_argument("--only", choices=list(preparation.READINESS_ORDER),
                   help="show only games with this verdict")
    p.add_argument("--offline", action="store_true")
    p.set_defaults(func=cmd_ready)

    p = sub.add_parser("launchers", help="what each launcher supports")
    p.add_argument("--offline", action="store_true")
    p.set_defaults(func=cmd_launchers)

    p = sub.add_parser("list", help="show the library")
    add_filters(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true", help="include non-game entries in the listing")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("status", help="readiness dashboard")
    add_filters(p)
    add_trip(p)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("test", help="launch and verify games")
    add_filters(p)
    p.add_argument("--mode", choices=lt.ALL_MODES, default=lt.MODE_STANDARD)
    p.add_argument("--cleanup", action="store_true", help="close the game afterwards")
    p.add_argument("--smoke-duration", type=float)
    p.add_argument("--no-prompt", action="store_true",
                   help="never ask for manual confirmation")
    p.set_defaults(func=cmd_test)

    p = sub.add_parser("prepare", help="prepare the library for offline play")
    add_filters(p)
    p.add_argument("--resume", action="store_true",
                   help="continue an interrupted run instead of starting over")
    p.add_argument("--no-launch", action="store_true",
                   help="assess only; do not start any game")
    p.add_argument("--no-cleanup", action="store_true",
                   help="leave games running after verifying them")
    add_trip(p)
    p.add_argument("--smoke-duration", type=float, default=lt.SMOKE_DEFAULT_DURATION,
                   help="seconds a game's window must stay up (a first launch gets at least 90)")
    p.add_argument("--reverify", action="store_true",
                   help="re-verify games that already passed")
    p.add_argument("--offline", action="store_true")
    p.set_defaults(func=cmd_prepare)

    p = sub.add_parser("rehearse",
                       help="start games with airplane mode on to prove they work offline")
    add_filters(p)
    add_trip(p)
    p.set_defaults(func=cmd_rehearse)

    p = sub.add_parser("report", help="trip report")
    add_filters(p)
    add_trip(p)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("history", help="recent results")
    p.add_argument("--name")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("export", help="export the library")
    add_filters(p)
    p.add_argument("path")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("import", help="import games")
    p.add_argument("path")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("mark", help="count an entry as a game, or not")
    p.add_argument("game", help="the entry's name, as 'scan --explain' or 'list' shows it")
    p.add_argument("--as", dest="mark_as", required=True, choices=list(_MARKS),
                   help="'auto' hands the decision back to TravelReady")
    p.set_defaults(func=cmd_mark)

    catalog = sub.add_parser("catalog", help="the per-game settings files")
    csub = catalog.add_subparsers(dest="catalog_command", required=True)
    sp = csub.add_parser("check", help="validate every game file")
    sp.add_argument("directory", nargs="?")
    sp.set_defaults(func=cmd_catalog_check)

    settings = sub.add_parser("settings", help="game settings optimisation")
    ssub = settings.add_subparsers(dest="settings_command", required=True)

    def add_preset(p_):
        p_.add_argument("game")
        p_.add_argument("--preset", choices=opt_catalog.PRESETS,
                        help="instead of the saved choice")
        p_.add_argument("--offline", action="store_true",
                        help="use only cached Deck Verified reports")
        p_.add_argument("--device", choices=["auto", *KNOWN_DEVICES, DEVICE_UNKNOWN],
                        default="auto",
                        help="plan for this device instead of the one detected")

    sp = ssub.add_parser("show", help="current vs proposed (writes no game file)")
    add_preset(sp)
    sp.set_defaults(func=cmd_settings_show)

    sp = ssub.add_parser("dry-run", help="print the exact diff a write would make")
    add_preset(sp)
    sp.set_defaults(func=cmd_settings_dry_run)

    sp = ssub.add_parser("apply", help="apply a preset, with a backup")
    add_preset(sp)
    sp.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    sp.set_defaults(func=cmd_settings_apply)

    sp = ssub.add_parser("undo", help="put a game's settings file back")
    sp.add_argument("game")
    sp.set_defaults(func=cmd_settings_undo)

    sp = ssub.add_parser("preset", help="choose battery, balanced or performance")
    sp.add_argument("name", choices=[*opt_catalog.PRESETS, "default"])
    sp.add_argument("game", nargs="?")
    sp.set_defaults(func=cmd_settings_preset)

    sp = ssub.add_parser("restore", help="restore a configuration backup")
    sp.add_argument("game", nargs="?")
    sp.add_argument("--list", action="store_true")
    sp.add_argument("--yes", action="store_true")
    sp.set_defaults(func=cmd_settings_restore)

    return parser


def _write_utf8() -> None:
    """Write UTF-8 whatever the Windows code page.

    Reports use characters such as ✓, → and —. With output redirected to a
    file or pipe, Python on Windows encodes with the ANSI code page (cp1252),
    which has no ✓, and the packaged build ignores ``PYTHONIOENCODING``, so a
    redirected ``doctor`` or ``scan`` stopped with ``UnicodeEncodeError``. The
    windowed build has no stream at all when no console is attached; that is
    left alone.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def main(argv: Optional[Sequence[str]] = None) -> int:
    _write_utf8()
    args = build_parser().parse_args(argv)
    try:
        offline.set_trip(return_date=getattr(args, "return_date", None),
                         xbox_offline_since=getattr(args, "xbox_offline_since", None))
    except ValueError as exc:
        print(f"Dates are written YYYY-MM-DD: {exc}", file=sys.stderr)
        return 2
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
