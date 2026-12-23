"""transaction.py — the ONLY component in TravelReady that writes game files.

Every write goes through :func:`apply_plan`, which runs this sequence and
abandons the whole operation at the first failure:

  0. verify the game is free of anti-cheat (:mod:`travelready.anticheat`);
  1. verify the game is not running;
  2. verify the relevant launcher is not running, when it could rewrite the file;
  3. **re-resolve** the target path;
  4. verify it is the same file that was inspected (size + hash);
  5. re-classify the target — a stale plan cannot write somewhere new;
  6. create a backup and verify the backup by hash;
  7. build the edit in memory and produce a dry-run diff;
  8. require explicit approval for each change;
  9. write atomically;
 10. re-read and verify the result;
 11. record the transaction;
 12. on any failure, restore from the backup.

If restoration itself fails, a critical error is raised and the backup is
deliberately left in place. The user's original configuration is never
silently destroyed.

There is no force-apply path. A change that is not SAFE cannot be applied by
any argument to any function here, and :func:`assert_writable` re-checks the
target immediately before the write regardless of what the plan says.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from .. import anticheat
from ..apppaths import backups_dir, data_file
from ..library import GameEntry
from ..processes import ProcessTable, default_table
from ..textnorm import atomic_write, atomic_write_bytes
from .configio import ConfigError, IniDocument, JsonDocument, load_document, unified_diff
from .model import SAFE, ChangePlan, ProposedChange
from .safety import assert_writable, classify_path

TRANSACTION_LOG = "settings_transactions.json"


class TransactionError(Exception):
    """A transaction was abandoned. The file on disk is unchanged."""


class CriticalRestoreError(Exception):
    """A write failed AND the backup could not be restored. Backup preserved."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def file_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------
# backups
# --------------------------------------------------------------------------

@dataclass
class Backup:
    """A verified copy of a configuration file, taken before any write."""

    original_path: str
    backup_path: str
    sha256: str
    size: int
    created_at: str = field(default_factory=_now)
    game_name: str = ""
    original_mode: Optional[int] = None

    def to_dict(self) -> dict:
        return asdict(self)

    def verify(self) -> bool:
        """True when the backup still matches the hash recorded when taken."""
        try:
            return (os.path.getsize(self.backup_path) == self.size
                    and file_hash(self.backup_path) == self.sha256)
        except OSError:
            return False


def _safe_unlink(path: Path) -> None:
    """Safely unlink a file, clearing read-only on Windows if necessary."""
    try:
        if path.exists():
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            path.unlink(missing_ok=True)
    except OSError:
        pass


def create_backup(path: str, game_name: str = "",
                  directory: Optional[Path] = None) -> Backup:
    """Copy ``path`` somewhere safe and verify the copy by hash."""
    source = Path(path)
    if not source.is_file():
        raise TransactionError(f"Cannot back up {path}: it is not a file.")
    target_dir = Path(directory) if directory else backups_dir()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = "".join(c if c.isalnum() else "-" for c in (game_name or "game")).strip("-")
    # Never reuse a folder: a second write in the same second would replace
    # the only copy of the original.
    folder, n = target_dir / f"{slug}-{stamp}", 1
    while folder.exists():
        n += 1
        folder = target_dir / f"{slug}-{stamp}-{n:03}"
    target_dir = folder
    target_dir.mkdir(parents=True)
    destination = target_dir / source.name

    shutil.copy2(source, destination)
    source_stat = source.stat()
    backup = Backup(
        original_path=str(source), backup_path=str(destination),
        sha256=file_hash(str(destination)), size=destination.stat().st_size,
        game_name=game_name, original_mode=source_stat.st_mode,
    )
    if backup.sha256 != file_hash(str(source)):
        raise TransactionError("Backup does not match the original; aborting.")
    if not backup.verify():
        raise TransactionError("Backup could not be verified; aborting.")
    return backup


def restore_backup(backup: Backup) -> None:
    """Put a backed-up file back. Raises CriticalRestoreError on any failure."""
    if not backup.verify():
        raise CriticalRestoreError(
            f"Backup {backup.backup_path} is missing or does not match its recorded "
            f"hash; refusing to restore from it. The backup has been preserved.")
    dest = Path(backup.original_path)
    tmp = dest.with_name(dest.name + ".restore.tmp")

    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CriticalRestoreError(
            f"Failed to create destination directory '{dest.parent}': {exc}. "
            f"The backup at {backup.backup_path} has been preserved.") from exc

    was_readonly = False
    original_mode = getattr(backup, "original_mode", None)

    if dest.exists():
        try:
            dest_stat = dest.stat()
            if original_mode is None:
                original_mode = dest_stat.st_mode
            if not (dest_stat.st_mode & stat.S_IWRITE):
                was_readonly = True
        except OSError:
            pass

    if original_mode is not None and not (original_mode & stat.S_IWRITE):
        was_readonly = True

    try:
        # Clean up any stale staging file
        _safe_unlink(tmp)

        # Copy backup to temporary staging file
        try:
            shutil.copy2(backup.backup_path, tmp)
        except (OSError, PermissionError) as exc:
            raise CriticalRestoreError(
                f"Failed to copy backup from '{backup.backup_path}' to '{backup.original_path}': {exc}. "
                f"The backup has been preserved.") from exc

        # Verify staging file integrity
        try:
            staging_hash = file_hash(str(tmp))
            staging_size = tmp.stat().st_size
        except OSError as exc:
            raise CriticalRestoreError(
                f"Failed to verify restored file '{backup.original_path}': {exc}. "
                f"The backup at {backup.backup_path} has been preserved.") from exc

        if staging_hash != backup.sha256 or staging_size != backup.size:
            raise CriticalRestoreError(
                f"Restore of {backup.original_path} did not reproduce the original "
                f"contents. The backup at {backup.backup_path} has been preserved.")

        # Ensure destination is writable for replacement if it exists
        dest_chmodded = False
        if dest.exists():
            try:
                dest_is_ro = not (dest.stat().st_mode & stat.S_IWRITE)
                if dest_is_ro:
                    os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)
                    dest_chmodded = True
            except OSError as exc:
                raise CriticalRestoreError(
                    f"Failed to clear read-only attribute on '{dest}' for restore: {exc}. "
                    f"The backup at {backup.backup_path} has been preserved.") from exc

        # Replace destination with verified staging file
        try:
            os.replace(tmp, dest)
        except OSError as exc:
            if dest_chmodded and dest.exists():
                try:
                    os.chmod(dest, stat.S_IREAD)
                except OSError:
                    pass
            raise CriticalRestoreError(
                f"Failed to replace destination '{dest}' with restored file: {exc}. "
                f"The backup at {backup.backup_path} has been preserved.") from exc

        # Re-apply original permissions / read-only attribute
        if was_readonly or original_mode is not None:
            try:
                if was_readonly:
                    os.chmod(dest, stat.S_IREAD)
                elif original_mode is not None:
                    os.chmod(dest, original_mode)
            except OSError as exc:
                raise CriticalRestoreError(
                    f"Failed to restore original file permissions on '{dest}': {exc}. "
                    f"The backup at {backup.backup_path} has been preserved.") from exc

        # Final verification of restored destination
        try:
            actual_hash = file_hash(backup.original_path)
            actual_size = dest.stat().st_size
        except OSError as exc:
            raise CriticalRestoreError(
                f"Failed to verify restored file '{backup.original_path}': {exc}. "
                f"The backup at {backup.backup_path} has been preserved.") from exc

        if actual_hash != backup.sha256 or actual_size != backup.size:
            raise CriticalRestoreError(
                f"Restore of {backup.original_path} did not reproduce the original "
                f"contents. The backup at {backup.backup_path} has been preserved.")

    finally:
        _safe_unlink(tmp)


def list_backups(directory: Optional[Path] = None) -> List[Backup]:
    """Every backup on disk, newest first."""
    root = Path(directory) if directory else backups_dir()
    out: List[Backup] = []
    if not root.is_dir():
        return out
    for record in sorted(root.glob("*/backup.json"), reverse=True):
        try:
            out.append(Backup(**json.loads(record.read_text(encoding="utf-8"))))
        except (OSError, ValueError, TypeError):
            continue
    return out


def _write_backup_record(backup: Backup) -> None:
    record = Path(backup.backup_path).parent / "backup.json"
    record.write_text(json.dumps(backup.to_dict(), indent=2), encoding="utf-8")


# --------------------------------------------------------------------------
# preconditions
# --------------------------------------------------------------------------

#: Launchers that rewrite game configuration on exit, so must be closed first.
_CONFIG_REWRITING_LAUNCHERS = {"ea", "ubisoft", "epic"}

#: Specific process name prefixes for each launcher to prevent cross-launcher false positives.
_LAUNCHER_PREFIX_MAP = {
    "ea": ("ea", "origin"),
    "ubisoft": ("upc", "uplay", "ubisoft"),
    "epic": ("epic", "eos"),
}


def _safe_children(table: ProcessTable, pid: int) -> List[int]:
    """Return filtered child PIDs safely handling test mocks and real tables."""
    if not hasattr(table, "children"):
        return []
    try:
        raw = table.children(pid)
        if not isinstance(raw, (list, tuple, set)):
            return []
        out = []
        for c in raw:
            if not table.is_launcher_infra(c):
                prot = getattr(table, "is_protected", None)
                if prot is not None and prot(c) is True:
                    continue
                out.append(c)
        return out
    except Exception:
        return []


def check_preconditions(entry: GameEntry, table: Optional[ProcessTable] = None,
                        file_path: Optional[str] = None) -> List[str]:
    """Reasons the game's settings must not be written right now.

    An empty list means it is safe to proceed. TravelReady never terminates a
    process to make a write possible — if something is running, the user closes
    it.
    """
    table = table or default_table()
    problems: List[str] = []

    # Conservative failure handling: incomplete or failed process query blocks writes
    if getattr(table, "is_incomplete", False) is True:
        return [
            f"Process table query is incomplete or inaccessible for '{entry.name}'. "
            "Configuration modification blocked for safety."
        ]

    try:
        procs = table.snapshot()
    except Exception as exc:
        return [f"Unable to query running processes: {exc}. Close running games before applying settings."]

    if getattr(table, "is_incomplete", False) is True:
        return [
            f"Process table query is incomplete or inaccessible for '{entry.name}'. "
            "Configuration modification blocked for safety."
        ]

    # 1. Process name matches
    for name in entry.process_names():
        pids = table.pids_by_name(name)
        if pids:
            pid = pids[0]
            children = _safe_children(table, pid)
            child_suffix = f" (active child PIDs: {children})" if children else ""
            problems.append(
                f"'{entry.name}' is running ({name}, PID {pid}): matched by process name{child_suffix}. Close the game first."
            )
            break

    # 2. Executable path matches
    if entry.exe_path and not problems:
        from ..launch_tester import is_pseudo_path
        if not is_pseudo_path(entry.exe_path):
            try:
                norm_exe = os.path.normcase(os.path.abspath(entry.exe_path))
                for p in procs:
                    if p.exe_path and os.path.normcase(os.path.abspath(p.exe_path)) == norm_exe:
                        children = _safe_children(table, p.pid)
                        child_suffix = f" (active child PIDs: {children})" if children else ""
                        problems.append(
                            f"'{entry.name}' is running (executable match '{p.name}', PID {p.pid}): "
                            f"matched by executable path{child_suffix}. Close the game first."
                        )
                        break
            except (ValueError, OSError):
                pass

    # 3. Running under installation directory (catches helper/shipping binaries)
    if entry.install_dir and not problems:
        from ..launch_tester import safe_install_dir
        if safe_install_dir(entry.install_dir):
            under_pids = table.pids_under(entry.install_dir)
            game_pids = [
                pid for pid in under_pids
                if not table.is_launcher_infra(pid)
                and not (getattr(table, "is_protected", None) and table.is_protected(pid) is True)
            ]
            if game_pids:
                pid = game_pids[0]
                pname = table.image_name_of(pid) or "process"
                children = _safe_children(table, pid)
                child_suffix = f" (active child PIDs: {children})" if children else ""
                problems.append(
                    f"'{entry.name}' is running ({pname}, PID {pid} under install folder): "
                    f"matched under install directory{child_suffix}. Close the game first."
                )

    # 4. Launcher child processes (catches game processes spawned by launcher when name/path unknown)
    if entry.launcher and not problems:
        launcher_key = entry.launcher.lower()
        launcher_prefixes = _LAUNCHER_PREFIX_MAP.get(launcher_key, (launcher_key,))
        launcher_pids = []
        for p in procs:
            if p.key.startswith(launcher_prefixes) and table.is_launcher_infra(p.pid):
                launcher_pids.append(p.pid)
        for l_pid in launcher_pids:
            non_infra_children = _safe_children(table, l_pid)
            if non_infra_children:
                c_pid = non_infra_children[0]
                c_name = table.image_name_of(c_pid) or f"PID {c_pid}"
                problems.append(
                    f"'{entry.name}' is running ({c_name}, PID {c_pid}, child of {entry.launcher} launcher PID {l_pid}): "
                    f"matched by launcher child process. Close the game first."
                )
                break

    # 5. Config-rewriting launchers: check ONLY matching launcher prefixes
    if entry.launcher in _CONFIG_REWRITING_LAUNCHERS and not problems:
        from ..processes import LAUNCHER_PROCESSES
        launcher_key = entry.launcher.lower()
        prefixes = _LAUNCHER_PREFIX_MAP.get(launcher_key, (launcher_key,))
        running = [n for n in sorted(LAUNCHER_PROCESSES)
                   if n.startswith(prefixes)
                   and table.pids_by_name(n)]
        if running:
            problems.append(
                f"The {entry.launcher} launcher is running ({running[0]}) and may "
                f"rewrite this file when it closes. Close it first."
            )

    # 6. Read-only configuration file check
    if file_path:
        resolved = os.path.abspath(file_path) if os.path.isabs(file_path) else file_path
        if os.path.exists(resolved):
            is_ro = not os.access(resolved, os.W_OK)
            if not is_ro:
                try:
                    st = os.stat(resolved)
                    if hasattr(st, "st_file_attributes"):
                        import stat
                        ro_attr = getattr(stat, "FILE_ATTRIBUTE_READONLY", 0x1)
                        if st.st_file_attributes & ro_attr:
                            is_ro = True
                except OSError:
                    pass
            if is_ro:
                problems.append(
                    f"Configuration file '{file_path}' is read-only. "
                    "Remove the read-only attribute before applying changes."
                )
    return problems


# --------------------------------------------------------------------------
# dry run
# --------------------------------------------------------------------------

@dataclass
class DryRun:
    """Exactly what a write would do, computed without touching the file."""

    file_path: str
    diff: str
    changes: List[ProposedChange] = field(default_factory=list)
    before_hash: str = ""
    errors: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.changes)


def _apply_to_document(document, change: ProposedChange, holder_schema=None) -> None:
    """Set one value on an in-memory document, translating to the file's format."""
    if holder_schema is not None:
        mapping = holder_schema.mapping_for(change.key)
        if mapping is not None:
            # Handle G3 SchemaMappingRecord (composite or codec-based)
            if hasattr(mapping, "is_composite") and mapping.is_composite:
                from .schemas import split_resolution_pair
                pair = split_resolution_pair(change.recommended)
                if pair is None or len(mapping.underlying_keys) != 2:
                    raise ConfigError(f"Invalid composite value '{change.recommended}' for '{change.key}'.")
                for ukey, uval in zip(mapping.underlying_keys, pair):
                    document.set_value(ukey, uval, change.section or mapping.section or None)
                return
            if hasattr(mapping, "codec"):
                encoded = mapping.codec.encode(change.recommended)
                if encoded is None:
                    raise ConfigError(f"Value '{change.recommended}' is invalid for '{change.key}'.")
                document.set_value(change.config_key or mapping.config_key, encoded, change.section or mapping.section or None)
                return
            # Legacy inspector.KeyMapping
            if not isinstance(document, JsonDocument):
                value = mapping.to_file_value(change.recommended)
                document.set_value(change.config_key, value, change.section or None)
                return

    if isinstance(document, JsonDocument):
        document.set_value(change.config_key or change.key, change.recommended)
        return
    document.set_value(change.config_key, change.recommended, change.section or None)


def dry_run(plan: ChangePlan, file_path: str,
            changes: Optional[Sequence[ProposedChange]] = None) -> DryRun:
    """Compute the diff a write would produce. Performs no writes."""
    from .inspector import schema_for_file

    selected = [c for c in (changes if changes is not None else plan.applicable())
                if c.file_path == file_path]
    result = DryRun(file_path=file_path, diff="", changes=list(selected))
    if not selected:
        result.errors.append("No applicable changes for this file.")
        return result

    verdict = classify_path(file_path, must_exist=True)
    if verdict.safety != SAFE:
        result.errors.append(f"[{verdict.safety}] {verdict.reason}")
        return result

    try:
        document = load_document(file_path)
        before = document.to_text()
        result.before_hash = file_hash(file_path)
    except (ConfigError, OSError) as exc:
        result.errors.append(str(exc))
        return result

    if getattr(document, "parse_ok", True) is False:
        result.errors.append(getattr(document, "parse_note", "File could not be parsed."))
        return result

    schema = None if plan.file_values else schema_for_file(file_path)
    for change in selected:
        if change.safety != SAFE:
            result.errors.append(
                f"{change.key} is {change.safety}, not SAFE; it cannot be applied.")
            continue
        try:
            _apply_to_document(document, change, schema)
        except ConfigError as exc:
            result.errors.append(f"{change.key}: {exc}")

    result.diff = unified_diff(before, document.to_text(), file_path)
    if not result.diff.strip():
        result.errors.append("The proposed changes would not alter the file.")
    return result


# --------------------------------------------------------------------------
# apply
# --------------------------------------------------------------------------

@dataclass
class TransactionRecord:
    """The audit record written after every apply attempt."""

    game_name: str
    file_path: str
    applied: List[str] = field(default_factory=list)
    backup: Optional[dict] = None
    diff: str = ""
    succeeded: bool = False
    restored: bool = False
    restore_attempted: bool = False
    restore_failed: bool = False
    backup_preserved: bool = True
    backup_verified: bool = False
    error: str = ""
    log_error: str = ""
    at: str = field(default_factory=_now)

    def to_dict(self) -> dict:
        return asdict(self)


def record_transaction(record: TransactionRecord, path: Optional[Path] = None) -> None:
    target = Path(path) if path else data_file(TRANSACTION_LOG)
    try:
        existing = json.loads(Path(target).read_text(encoding="utf-8"))
        rows = existing.get("transactions", []) if isinstance(existing, dict) else []
    except (OSError, ValueError):
        rows = []
    rows.append(record.to_dict())
    atomic_write(target, json.dumps({"transactions": rows[-500:]}, indent=2))


def apply_plan(entry: GameEntry, plan: ChangePlan, file_path: str,
               approved: Sequence[ProposedChange],
               *, table: Optional[ProcessTable] = None,
               backup_dir: Optional[Path] = None,
               log_path: Optional[Path] = None,
               target_device: Optional[str] = None) -> TransactionRecord:
    """Apply the approved SAFE changes for one file, or change nothing at all.

    ``approved`` must be changes the user explicitly selected. Anything not
    SAFE is refused here even if it appears in ``approved``, and
    :func:`~travelready.optimiser.safety.assert_writable` re-checks the target
    immediately before the write — including that the profile's evidence
    covers the device (``target_device``, else the device the plan was built
    for, else the device GameReady is running on).
    """
    from .inspector import schema_for_file

    record = TransactionRecord(game_name=entry.name, file_path=file_path)

    selected = [c for c in approved if c.file_path == file_path]
    if not selected:
        record.error = "No approved changes for this file."
        record_transaction(record, log_path)
        raise TransactionError(record.error)

    not_safe = [c for c in selected if c.safety != SAFE]
    if not_safe:
        record.error = ("Refusing to apply non-SAFE changes: "
                        + ", ".join(f"{c.key} [{c.safety}]" for c in not_safe))
        record_transaction(record, log_path)
        raise TransactionError(record.error)

    unapproved = [c for c in selected if not c.approved]
    if unapproved:
        record.error = ("These changes were not approved by the user: "
                        + ", ".join(c.key for c in unapproved))
        record_transaction(record, log_path)
        raise TransactionError(record.error)

    # 0 — never write for a game that has, or may have, anti-cheat. The check is
    # on the entry, so the plan must be that entry's: otherwise a clean game's
    # identity could carry another game's plan through.
    if plan.game_name != entry.name:
        record.error = (f"This plan is for '{plan.game_name}', not '{entry.name}'; "
                        f"nothing was changed.")
    else:
        verdict = anticheat.assess(entry)
        if verdict.protected:
            record.error = (f"{verdict.reason} Change these settings in the game's "
                            f"own menu.")
    if record.error:
        record_transaction(record, log_path)
        raise TransactionError(record.error)

    table = table or default_table()

    # 1 & 2 — nothing that could fight us over the file may be running, and target must be writable
    problems = check_preconditions(entry, table, file_path)
    if problems:
        record.error = " ".join(problems)
        record_transaction(record, log_path)
        raise TransactionError(record.error)

    # 3 & 4 — the file must still be the one that was inspected
    resolved = os.path.abspath(file_path) if os.path.isabs(file_path) else file_path
    if not os.path.isfile(resolved):
        record.error = f"{file_path} no longer exists."
        record_transaction(record, log_path)
        raise TransactionError(record.error)

    preview = dry_run(plan, file_path, selected)
    if not preview.ok:
        record.error = "; ".join(preview.errors) or "Dry run produced no change."
        record_transaction(record, log_path)
        raise TransactionError(record.error)
    if file_hash(resolved) != preview.before_hash:
        record.error = "The file changed while it was being prepared; aborting."
        record_transaction(record, log_path)
        raise TransactionError(record.error)

    # 5 — re-classify every target immediately before writing
    if not target_device:
        from .diff import resolve_target

        target_device = resolve_target(plan.target_device or None)
    device = plan.profile.evidence_devices if plan.profile else [target_device]
    for change in selected:
        try:
            assert_writable(resolved, change.key, change.recommended, device, target_device)
        except PermissionError as exc:
            record.error = str(exc)
            record_transaction(record, log_path)
            raise TransactionError(record.error) from exc

    # 6 — backup, verified
    backup = create_backup(resolved, entry.name, backup_dir)
    _write_backup_record(backup)
    record.backup = backup.to_dict()
    record.diff = preview.diff

    # 7 & 8 — build the new content in memory
    try:
        document = load_document(resolved)
        schema = None if plan.file_values else schema_for_file(resolved)
        for change in selected:
            _apply_to_document(document, change, schema)
        new_bytes = document.to_bytes()
    except (ConfigError, OSError) as exc:
        record.error = f"Could not prepare the edit: {exc}"
        record_transaction(record, log_path)
        raise TransactionError(record.error) from exc

    # 8.5 — re-check preconditions immediately before atomic write to mitigate race conditions
    if hasattr(table, "invalidate"):
        table.invalidate()
    late_problems = check_preconditions(entry, table, file_path)
    if late_problems:
        record.error = "Game started while preparing settings: " + " ".join(late_problems)
        record_transaction(record, log_path)
        raise TransactionError(record.error)

    # 9 — atomic write
    try:
        atomic_write_bytes(resolved, new_bytes)
    except OSError as exc:
        Path(resolved).with_name(Path(resolved).name + ".tmp").unlink(missing_ok=True)
        record.error = f"Write failed: {exc}"
        _rollback(record, backup, log_path)
        raise TransactionError(record.error) from exc

    # 10 — verify by reading the file back
    try:
        written = load_document(resolved)
        failures = _verify_written(written, selected, schema)
    except (ConfigError, OSError) as exc:
        record.error = f"File could not be re-read after writing: {exc}"
        _rollback(record, backup, log_path)
        raise TransactionError(record.error) from exc

    if failures:
        record.error = "Verification failed after writing: " + "; ".join(failures)
        _rollback(record, backup, log_path)
        raise TransactionError(record.error)

    for change in selected:
        change.applied = True
    record.applied = [c.key for c in selected]
    record.succeeded = True
    record_transaction(record, log_path)
    return record


def _verify_written(document, changes: Sequence[ProposedChange], schema) -> List[str]:
    failures: List[str] = []
    if getattr(document, "parse_ok", True) is False:
        failures.append(getattr(document, "parse_note", "Re-parsed document failed validation."))
        return failures
    for change in changes:
        expected = change.recommended
        if schema is not None:
            mapping = schema.mapping_for(change.key)
            if mapping is not None:
                if hasattr(mapping, "is_composite") and mapping.is_composite:
                    from .schemas import split_resolution_pair
                    pair = split_resolution_pair(change.recommended)
                    if pair is None or len(mapping.underlying_keys) != 2:
                        failures.append(f"{change.key} invalid composite value '{change.recommended}'")
                        continue
                    for ukey, uval in zip(mapping.underlying_keys, pair):
                        actual_u = document.get(ukey, change.section or mapping.section or None)
                        if str(actual_u).strip() != str(uval).strip():
                            failures.append(f"{ukey} is '{actual_u}', expected '{uval}'")
                    continue
                if hasattr(mapping, "codec"):
                    expected = mapping.codec.encode(change.recommended) or change.recommended
                elif not isinstance(document, JsonDocument):
                    expected = mapping.to_file_value(change.recommended)
        if isinstance(document, JsonDocument):
            actual = document.get(change.config_key or change.key)
        else:
            actual = document.get(change.config_key, change.section or None)
        if isinstance(expected, str) and isinstance(actual, bool):
            actual_str = "true" if actual else "false"
            if actual_str != expected.strip().lower():
                failures.append(f"{change.key} is '{actual}', expected '{expected}'")
        elif str(actual).strip() != str(expected).strip():
            failures.append(f"{change.key} is '{actual}', expected '{expected}'")
    return failures


def _rollback(record: TransactionRecord, backup: Backup,
              log_path: Optional[Path]) -> None:
    """Restore from backup after a failed write, or escalate loudly."""
    record.restore_attempted = True
    record.backup_preserved = True
    try:
        record.backup_verified = backup.verify()
        restore_backup(backup)
        record.restored = True
        record.restore_failed = False
    except CriticalRestoreError as exc:
        record.restored = False
        record.restore_failed = True
        record.error = f"{record.error} | CRITICAL: {exc}"
        try:
            record_transaction(record, log_path)
        except Exception as log_exc:
            record.log_error = str(log_exc)
            record.error = f"{record.error} | LOG_FAILURE: {log_exc}"
        raise
    except Exception as exc:
        record.restored = False
        record.restore_failed = True
        record.error = f"{record.error} | CRITICAL UNEXPECTED: {exc}"
        try:
            record_transaction(record, log_path)
        except Exception as log_exc:
            record.log_error = str(log_exc)
            record.error = f"{record.error} | LOG_FAILURE: {log_exc}"
        raise CriticalRestoreError(str(exc)) from exc
    try:
        record_transaction(record, log_path)
    except Exception as log_exc:
        record.log_error = str(log_exc)
        record.error = f"{record.error} | LOG_FAILURE: {log_exc}"


def restore_game_settings(backup: Backup, log_path: Optional[Path] = None) -> TransactionRecord:
    """User-initiated restore of a previous backup."""
    record = TransactionRecord(game_name=backup.game_name,
                               file_path=backup.original_path,
                               backup=backup.to_dict())
    record.restore_attempted = True
    record.backup_preserved = True
    try:
        record.backup_verified = backup.verify()
        restore_backup(backup)
        record.restored = True
        record.succeeded = True
        record.restore_failed = False
    except CriticalRestoreError as exc:
        record.restored = False
        record.succeeded = False
        record.restore_failed = True
        record.error = str(exc)
        try:
            record_transaction(record, log_path)
        except Exception as log_exc:
            record.log_error = str(log_exc)
            record.error = f"{record.error} | LOG_FAILURE: {log_exc}"
        raise
    except Exception as exc:
        record.restored = False
        record.succeeded = False
        record.restore_failed = True
        record.error = f"Restore failed: {exc}"
        try:
            record_transaction(record, log_path)
        except Exception as log_exc:
            record.log_error = str(log_exc)
            record.error = f"{record.error} | LOG_FAILURE: {log_exc}"
        raise CriticalRestoreError(str(exc)) from exc
    try:
        record_transaction(record, log_path)
    except Exception as log_exc:
        record.log_error = str(log_exc)
        record.error = f"{record.error} | LOG_FAILURE: {log_exc}"
    return record
