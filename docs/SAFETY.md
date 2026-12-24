# TravelReady safety model

## The absolute rule

TravelReady never modifies, disables, patches, bypasses, stops, replaces,
renames, deletes, injects into or hooks:

anti-cheat · DRM · anti-tamper · game executables · game DLLs · signed game
components · anti-cheat services · anti-cheat drivers · DRM services · launcher
authentication components · protected processes · kernel drivers · BIOS ·
firmware · Secure Boot · TPM · Windows security · Memory Integrity · any
game-integrity system.

This includes Easy Anti-Cheat, BattlEye, Vanguard, RICOCHET and every other
anti-cheat system.

The design goal is that targeting such a component is **difficult or
impossible**, not merely discouraged. The rules below are enforced in code and
pinned by `tests/test_safety.py`.

## Anti-cheat games

This policy **lowers the risk. It is not a guarantee**, and the app must not
claim one. A game can use anti-cheat that neither the list nor the file check
knows about.

`anticheat.py` answers `protected`, `clear` or `unknown`, always with a reason.
`unknown` is treated as protected everywhere.

* **The list** is a snapshot of
  [AreWeAntiCheatYet](https://github.com/AreWeAntiCheatYet/AreWeAntiCheatYet)
  (MIT; licence, commit and date are in `src/travelready/data/anticheat/`),
  matched by Steam ID or Epic namespace, then by exact title. It only lists
  games that *have* anti-cheat, so absence from it proves nothing.
* **The file check** reads names in the game's install folder and opens nothing.
  `clear` needs that check to finish. A missing, empty or unreadable folder, a
  linked folder, too many files, a Battle.net game (Blizzard's Warden leaves no
  file to find), or an install folder that was only guessed from
  a shortcut or folder scan gives `unknown`.

| For a protected or unknown game | |
|---|---|
| Config files | Never written. `apply_plan` refuses, so no screen can bypass it. Change settings in the game's own menu. |
| Undo | Still restores a backup of your original file. |
| Lossless Scaling | Not suggested. |
| Helper programs | Anti-cheat programs seen running (by the same names the file check uses, and BattlEye's `<game>_BE.exe`) are never asked to close, never forced and never waited for. |
| Closing | Asked to close normally, several times, never forced. If it stays open the run names it, starts nothing else, and carries on by itself once you close it. |

Store apps the game starts (EA, Ubisoft and the others) are left alone, with
everything they start themselves.

For every game: no injection, no DLL swaps, no memory reading, no launch-argument
changes and no elevation.

## How it is enforced

### Whitelist first

`optimiser/safety.py` only permits editing files whose extension is in
`ALLOWED_CONFIG_SUFFIXES`: `.ini .cfg .conf .json .xml .yaml .yml`. Every
executable, library, driver, archive, signature, certificate, licence, save and
binary format is absent, and an extension that is merely *unrecognised* is
refused too. There is no path by which a `.exe`, `.dll` or `.sys` becomes
editable.

### Where the file may be

A game file names its path from `%LOCALAPPDATA%`, `%APPDATA%`, `%USERPROFILE%`
or `%DOCUMENTS%` (the folder Windows reports, never a guess). A link or junction
below that root is not followed. A file outside the usual user folders
(`AppData`, `Documents`, `Saved Games`, `My Games`) is CAUTION and never
written, so a Documents folder redirected to a folder with another name is left
alone.

### Unconditional blacklist on top

A path is BLOCKED if it contains an anti-cheat / DRM / anti-tamper marker, or
sits in a protected directory. Matching is deliberate about precision:

* distinctive markers (`easyanticheat`, `battleye`, `denuvo`, `vmprotect`, …)
  match anywhere in the path;
* short or ambiguous ones (`eac`, `vgk`, `drm`, `token`, `license`) match only
  as whole words, so a game called *Peaceful Nights* or *Breach* is not caught;
* protected directories match whole path components, so `C:\Windows` is blocked
  while Unreal Engine's `…\Config\WindowsNoEditor\` — the real home of
  `GameUserSettings.ini` — is not.

### Content check

`classify_file_content` reads the first bytes and refuses anything that is not
plain text. An executable renamed to `.ini` gets no further.

### Known settings only

A setting key must appear in `KNOWN_GAME_SETTINGS`. An unknown key is
RESEARCH_REQUIRED, never SAFE. "It's an .ini file" never by itself makes
anything safe: the key must also be listed in the game's own file under
`optimiser/data/games/`, which names the config file it lives in.

### Device-wide settings are manual

TDP, power mode, fan profile, VRAM allocation, Armoury Crate, AMD Adrenalin and
Windows power plans are classified MANUAL. TravelReady shows them so you can
apply them yourself; it does not change them.

### Only evidence for this exact device is applicable

A recommendation's device check compares the devices its evidence covers with
the device TravelReady is running on (detected, or chosen by the user). Only an
exact match can be SAFE. A sibling with the same APU (Z1 Extreme Ally and Ally
X) is CAUTION, shown and never applied; a different chip or an unrecognised
device is MANUAL. There is no fixed default device: code that is not told which
device to plan for uses the detected one, and an unrecognised device never
receives a SAFE change. The check runs again inside the transaction immediately
before writing.

### Nothing is scraped

The app fetches Deck Verified reports and, to find a game's Steam ID, the Steam
store search (it sends only the title). It does not fetch rogallylife.com: the
guide link opens in your browser. Device detection reads hardware information
only, through documented interfaces, and writes nothing.

### Process safety

`processes.py` refuses to terminate any PID in `PROTECTED_PROCESSES` — anti-cheat,
DRM, launcher authentication and OS components — and the refusal lives inside
`ProcessTable.terminate`, so no caller can route around it. There is no
force parameter. A forced close happens only when the game is `clear` and no
protected process is in its tree. Cleanup only ever touches the tree TravelReady started or
positively identified as the game, and it never kills a process to make a
settings write possible: if the game or launcher is running, you close it.

A process is identified by its PID, image name and start time, never by its
PID alone: Windows reuses PIDs, so after a game exits an unrelated program can
take its number. A child counts only if it started after its parent. Every
target's identity is checked again immediately before it is closed, and a PID
that now belongs to another program is reported and left alone.

## The offline rehearsal

TravelReady never turns the network off. It opens Windows' airplane mode page
(`ms-settings:network-airplanemode`) and refuses to start while anything still
answers. The rehearsal uses the same launch and close cycle as Prepare, with the
same anti-cheat, protected-process and store-app rules.

## Launch targets are data, not commands

A launch target (`steam://…`, `link2ea://…`, `shell:AppsFolder\<AppID>`, a
`.lnk` path) is opened with `os.startfile`, which calls `ShellExecuteW`
directly. It is never routed through `cmd.exe`.

This matters because a library is importable: `travelready import` and the
GUI's **Import games…** accept a JSON or CSV library from anywhere, and copy
`launch_target` verbatim. Handing such a string to `cmd /c start` would be a
command injection — passing a list to `subprocess.Popen` avoids `shell=True`
but not `cmd.exe`'s own parsing, and `list2cmdline` only quotes arguments
containing whitespace, so `steam://x&payload.exe` would reach `cmd` unquoted
and run a second command. `ShellExecuteW` has no command-line parser, so the
target is one opaque string.

`validate_launch_target` additionally requires a target to be structurally a
URI, a `shell:` route or a `.lnk` path, and rejects control characters. It
deliberately does **not** ban `&`: that character is only dangerous to a
command-line parser, and Epic's own launch URI
(`…?action=launch&silent=true`) contains one. The safety comes from removing
the parser, not from banning characters a real launcher needs.

Importing a library still means trusting it to name executables — that is
inherent to a game launcher — but it can no longer smuggle a command.

## Classification

Every proposed change gets exactly one of:

| Class | Meaning |
|---|---|
| `SAFE` | Understood, user-level, reversible. May be applied after approval. |
| `CAUTION` | Plausible but outside the usual locations. Needs review. |
| `MANUAL` | Real, but TravelReady will not do it (device settings, other device's profile). |
| `RESEARCH_REQUIRED` | Not understood well enough. Default for anything unrecognised. |
| `BLOCKED` | Protected target. Refused, permanently. |

There are **no percentages**, no "95% safe", no "probably safe", no risk scores.
Classifications compose by failing closed: the least permissive verdict wins,
and `worst()` with no input returns RESEARCH_REQUIRED.

Only `SAFE` is ever auto-applicable. **There is no force-apply.** A test parses
the syntax tree of every safety-relevant module and fails if any function
exposes a parameter such as `force`, `ignore_safety` or `allow_blocked`.

## Read-only by construction

These operations perform **zero writes** to a game: discovery, configuration
parsing, current-value reading, the preset preview, safety classification, diff
generation and dry-run.

`optimiser/transaction.py` is the only module permitted to write.
`tests/test_readonly.py` proves the separation two ways at once: a byte-level
snapshot of the whole sandbox before and after, and a guard that raises if
anything opens a file in a write mode or calls `os.replace`.

## Writing, when it happens

0. verify the game is `clear` of anti-cheat (above);
1. verify the game is not running;
2. verify a config-rewriting launcher is not running;
   (before all of these, the file must be byte for byte the one the preview read)
3. re-resolve the target path;
4. verify it is the same file that was inspected (hash);
5. re-classify the target — a stale plan cannot write somewhere new;
6. create a backup and verify it by hash;
7. build the edit in memory;
8. produce the dry-run diff;
9. require explicit per-change approval;
10. write atomically;
11. re-read and verify;
12. record the transaction;
13. on any failure, restore from backup.

If restoration itself fails, a `CriticalRestoreError` is raised and the backup
is deliberately preserved. Your original configuration is never silently
destroyed.

## Configuration preservation

Config files are edited line-by-line: only the value portion of the one line
holding the key is replaced. Preserved byte-for-byte: comments, inline
comments, blank lines, ordering, indentation, separator spacing, duplicate-key
behaviour, unknown keys and sections, encoding, BOM presence, and newline style.
Keys are never created — a setting the game does not already write is one whose
placement and semantics TravelReady cannot be sure of.

If a file cannot be parsed with confidence, no edit is offered at all.

## Cover pictures and Play

Cover pictures are read, never written, copied or downloaded. The file is read
into memory and closed, so Steam can replace it at any time.

**Play** starts a game only when you press it, through the checks above on what
may be opened. TravelReady does not watch, close or record that start.
