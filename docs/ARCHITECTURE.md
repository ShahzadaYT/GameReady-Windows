# Architecture

```
run.py                      entry point (the window by default, the CLI with arguments)
src/travelready/
  textnorm.py               shared text/path primitives and the atomic write
  apppaths.py               where TravelReady keeps its own data
  environment.py            what this machine can actually check
  device.py                 which device this is: read-only probe + classification
  preferences.py            device choice, trip dates, presets
  library.py                GameEntry, versioned persistence, migration, merging
  classification.py         GAME / APPLICATION / LAUNCHER / UTILITY / SYSTEM
  identity.py               GameIdentity owning Installations
  launchers.py              one adapter per launcher, with explicit capabilities
  processes.py              read-only process inspection + guarded termination
  discovery.py              read-only discovery from every launcher
  launch_tester.py          launch + multi-signal verification state machine
  anticheat.py              protected / clear / unknown, with a reason
  offline.py                the trip, each store's rules and the offline status
  preparation.py            per-game checks, states and readiness verdicts
  prepare_run.py            Prepare and Rehearse as persisted, resumable runs
  readiness.py              tabs and staleness
  appstate.py               owns the library and everything derived from it
  tasks.py                  background work: succeeded, cancelled or failed
  doctor.py                 diagnostics, and safe repair of local state only
  history.py                test-result history
  cli.py                    command-line interface
  gui_app.py                starts the window
  ui/                       the three screens (Trip, Games, Settings) and controller input
    handheld.py             builds the screens and moves focus
    tiles.py                the game tile grid and the game page's banner
    art.py                  Steam's cover pictures, decoded by Windows on a worker thread
    model.py                what the screens are given, and the Trip numbers
  optimiser/
    catalog.py              one JSON file per game, three presets, one choice of source
    deckverified.py         fetch and read Deck Verified reports
    configio.py             edit config files without disturbing anything else
    safety.py               what may be written, and what is refused
    evidence.py             does a recommendation's evidence cover this device?
    transaction.py          the only module that writes a game's file
    data/games/             the per-game files
```

## Checks and the problem report

`checks.py` answers what can be told without starting a store or reading a
password, token or cookie: whether a store is installed, whether Steam is signed
in, and which Steam games have an update waiting (`appmanifest_*.acf`). It never
keeps an account name. `report.py` builds the problem report: redacted text
only, shown before it is saved, and never sent.

## Pictures and Play

`ui/art.py` reads cover pictures from Steam's own
`appcache/librarycache/<appid>/` folder, directly or one folder down. Tk cannot
read JPEG, so GDI+ (through `ctypes`, no extra package) decodes and scales them.
One worker thread does the file and decoding work, only for tiles on or near the
screen; the cache of finished pictures is bounded. A file over 10 MB or 24
million pixels, or one that does not decode, gives the coloured tile instead.

**Play** (`launch_tester.start_for_player`) uses the same launch route and
target checks as preparing, and nothing else: nothing is watched, closed or
recorded, so it can never make a game prepared or proven.

The time estimate on Trip is the sum of how long each game's last recorded run
took (`history.json`); a game with none counts as the middle one, and with no
history there is no estimate.

## Device identity and evidence

A recommendation is evidence about specific hardware, so decisions are made
for the device TravelReady is running on, never for a fixed model.

* `device.py` reads the model code, CPU, GPU, memory, display mode and power
  source through documented, read-only interfaces (one PowerShell CIM query,
  the display adapter's registry entry, `GetSystemPowerStatus`). The model
  code names the product; the CPU decides between the two chips sold under one
  code (RC71L: Z1 or Z1 Extreme; RC73: Z2 A or Z2 Extreme). A CPU name alone
  never identifies a device.
* `resolve_device()` is the one place the device class is decided:
  `TRAVELREADY_DEVICE`, then the user's saved choice, then detection, then
  `unknown`. Library functions that take `target_device=None` use it, so there
  is no silent default model.
* `optimiser/evidence.py` matches a profile's `evidenced_on` devices to the
  target in four tiers. Only `same_device` can be SAFE; a same-APU sibling is
  CAUTION (shown, never applied); anything further is MANUAL.

## Seven rules shape the layout

### 1. "Cannot determine" is not "no"

`environment.py` gives every check a requirement (`PURE_LOGIC`,
`WINDOWS_REQUIRED`, `ROG_ALLY_REQUIRED`, `LIVE_NETWORK_REQUIRED`,
`LIVE_GAME_REQUIRED`, `LAUNCHER_REQUIRED`). A check whose requirement this
machine cannot satisfy returns `UNKNOWN` with the reason — never `FAIL`.

This is not fastidiousness. A 90-second EA timeout once reported `TIMEOUT` when
the truth was "there was never anything to look for".

### 2. Launch capability is not verification capability

An Xbox game is launched through `shell:AppsFolder\<AppID>` and verified by its
executable. Collapsing the two is what made Xbox look unlaunchable. So
`Installation` exposes `launch_target` and `verification_targets` as separate
properties, `launchers.py` reports `launch` and `verify_game` as separate
capabilities, and `preparation.py` checks them as separate questions. A game
TravelReady can start but not verify is still preparable — it just needs the
user to confirm.

### 3. Capabilities are levels, not booleans

`FULL` / `PARTIAL` / `NONE` / `UNKNOWN`, and a `PARTIAL` must say what it
depends on. Steam names the game's executable in its manifest; EA hands the
request to EA App and exits. Treating those as the same is the assumption the
EA regression rested on.

### 4. The game is not the installation

`identity.py` groups the flat `GameEntry` list into `GameIdentity` objects
owning `Installation`s. It is a **view** — the stored form is unchanged and
nothing migrates. A game installed from Steam and Xbox is one row, not two.

### 5. Platform access sits behind a seam

`ProcessTable` and `run_test` take their platform dependencies as parameters,
and `catalog` takes its fetcher, so the detection state machine, the presets and the
preparation orchestrator are unit-tested off Windows. `textnorm.as_path` parses
Windows paths on any host, so the tests exercise the logic the device runs.

### 6. Derived state owns its own invalidation

The window renders games (`identities`), which are derived from stored entries
(`entries`). For a while, three code paths mutated the entries and each was
expected to rebuild the derived data by hand. Two did. The third — the scan
handler — did not, so scanned games appeared only after a restart.

The fix is not the missing call. `AppState` owns the library and everything
derived from it, and the only way to change the library is `set_entries`,
which drops the derived caches and publishes an event. A handler cannot forget
to invalidate, because handlers do not invalidate.

Views subscribe to `LibraryChanged`, `ScanCompleted`, `ReadinessChanged`, `GameSelectionChanged`, `FilterChanged` and
`StatusChanged`. None of them keeps a copy of anything. Readiness is still
computed once per game and cached — a repaint that re-assessed 149 games on
the UI thread is what made tab switching slow — but the cache belongs to the
model that knows when it is stale.

`AppState` imports no tkinter, so the whole model, including filtering,
sorting and bulk selection, is tested without a display.

### 7. Long work is cancellable and bounded, and says which of three things happened

Every background operation runs through one `TaskRunner`: scanning, launch
testing and preparation. Each ends as exactly one of `SUCCEEDED`,
`CANCELLED` or `FAILED`, and those are never collapsed. A worker that returns
normally after a cancel is reported cancelled, not complete — reporting
success would claim a full run over partial data.

Exceptions are caught at the thread boundary and delivered to a callback with
their traceback. Nothing logs-and-continues, because an exception escaping a
worker thread vanishes into stderr and leaves the window spinning.

## The preparation model

```
Check   one question · a requirement · PASS/FAIL/WARN/UNKNOWN/NOT_APPLICABLE
        · a reason · evidence · how to fix it
State   NOT_INSTALLED · DISCOVERED · LAUNCHER_MISSING · AUTH_REQUIRED
        · READY_TO_LAUNCH · LAUNCHING · RUNNING · VERIFIED · PREPARED
        · OFFLINE_READY · ACTION_REQUIRED · UNSUPPORTED · FAILED
Verdict READY · READY_WITH_WARNINGS · ACTION_REQUIRED · NOT_READY
        · UNSUPPORTED · UNKNOWN
```

Checks: installed, launcher present, launch target valid, verification signal,
launcher sign-in, first successful online launch and offline support.

No check reads credentials, tokens or licence state. Where a launcher exposes
no supported read-only way to tell whether it is signed in, the answer is
`UNKNOWN` and the user is asked. Offline preparation is described as
instructions; TravelReady does not perform it, because signing a launcher in is
the user's account activity.

## Prepare-for-Travel

A run is a persisted object. Each game's outcome is written as it completes, so
`travelready prepare --resume` continues from where it stopped. A run from an
incompatible version is discarded rather than misinterpreted, and one game
raising an error does not end the run.

Settings are deliberately not applied by a run. Changing a game's configuration
is a separate, explicitly approved transaction; burying it in a 149-game batch
would be the silent modification the settings code exists to prevent. A test
asserts this on the syntax tree.

## Graphics settings

`optimiser/catalog.py` chooses, for one game and one preset, in this order: a
preset in the game's own file tested on this chip class, a Deck Verified report
from the same or a slower chip, then an estimate, labelled as one. Only keys
listed in the game's file under `optimiser/data/games/` can be written, and only
through `transaction.py`. Two shipped files list keys (ACE COMBAT 7 and
Stronghold Crusader 2), and only on/off switches: what the numbers in those
files mean is not known, so quality levels and the frame cap stay advice for the
game's menu. Adding a proven key is a change to the game's file only, if its
setting name already exists in `optimiser/vocab.py`. `travelready catalog check`
validates the files.

A game file's path starts with `%LOCALAPPDATA%`, `%APPDATA%`, `%USERPROFILE%`
or `%DOCUMENTS%`. Documents is asked of Windows (it may be redirected to
OneDrive); if Windows gives no answer, the file counts as not found. A link
below any of these roots is not followed.

The transaction log records what each apply wrote and the file's hash, which is
how the game page tells that a game has since rewritten its file.

`tests/test_readonly.py` proves that looking at a game's settings writes
nothing, by byte-level snapshot and by a guard that fails any write-mode
`open()`.
