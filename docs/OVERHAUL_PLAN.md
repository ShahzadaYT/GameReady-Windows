# TravelReady overhaul: audit, redesign and build plan

Written 2026-12-23 against `origin/feature/gaming-gui-redesign` (`9204dd9`, v0.6.0).
Part 1 is the audit, Part 2 the review, Part 3 the improved design, Part 4 the
work orders for Sonnet that produce the final product.

**The product in one sentence:** before a trip, make every chosen game start
offline; for each game, show (and where safe, apply) the best-looking settings
that hold a steady frame rate on a handheld iGPU; never touch a game that has
anti-cheat.

---

## Part 1. Audit: where things stand

### Where the work stopped

| Line of work | State |
|---|---|
| `main` | v0.4.0, the latest public release |
| `claude/travelready-development-9nebka` | main + PRs #6 (DPI) and #7 (game classification) |
| `fix/process-identity` | **Uncommitted** fix in the `GameReady-Windows` folder: stops the app closing an unrelated program that reused a game's PID |
| `feat/device-identity` | Committed locally at `0a5a41b`, **never pushed**: exact device detection, ROG Ally Life opt-in |
| `feature/gaming-gui-redesign` | Pushed, never merged: new 5-page GUI, 6 online sources, recommender, benchmarks |

The redesign forked before the 0.4.0 fixes. A trial merge conflicts in 12 files
with the `fix/process-identity` line and 13 with `feat/device-identity`.

Its test suite is green (1108 passed, 5 skipped). The defects below exist anyway:
the tests check the parts, not whether a game ends up with better settings.

### Defects

"Ran" = reproduced by running the code. "Read" = established from the source.

**Goal 1, offline readiness**

| ID | Defect | Evidence |
|---|---|---|
| A1 | The app never checks the internet is up when it launches games, then reports "Launched successfully while online". An offline or captive-portal run is recorded as ready. | Read: `prepare_run.py` and `launch_tester.py` contain no network check; `preparation.py::_first_launch_check` |
| A2 | A first launch is closed after 10 seconds. New games show sign-in, EULA, activation or shader steps then, so the licence may never be saved. | Read: `SMOKE_DEFAULT_DURATION = 10` |
| A3 | Xbox's real rules are missing (see Part 2). A game launched *before* offline permission was enabled does not count, yet the app marks it ready. | Read: `launchers.py::XboxAdapter`; Xbox support page |
| A4 | Three expiry rules disagree: 7 days in the GUI, 30 in a prepare run, 30 in the check. None is per launcher or compared with the trip's end date. | Read: `readiness.py`, `prepare_run.py`, `preparation.py` |
| A5 | "Internet" means "is rogallylife.com reachable". | Read: `environment.py::probe_network` |
| A6 | Home always shows the same generic reason: it reads `check.status`, but the field is `outcome`. | Ran: `Check` fields; `gui_app.py` ~2948 |

**Goals 2 and 3, best settings**

| ID | Defect | Evidence |
|---|---|---|
| B1 | **The new optimiser cannot change a setting in any game.** Its catalogue has 2 games (Cyberpunk 2077, Hades), both with 0 writable settings. The only writable format (Unreal) is assigned to no game. | Ran |
| B2 | On a real ROG Ally X every change would still be refused: detection says `asus_rog_ally_x`, the safety gate expects `rog_ally_x`. | Ran |
| B3 | The best source returns nothing. Deck Verified's live Cyberpunk report lists about 40 settings as `- **VSYNC:** Off`; the parser extracts **0**, and the UI still says "found". | Ran, on a live response |
| B4 | Online results are display-only. `to_evidence_records()` is called only by a test. | Read |
| B5 | The new page always shows "—" for current values: it reads `current_values`, the field is `values`. | Ran |
| B6 | All 5 bundled "ROG Ally Life" profiles cite pages that now redirect to that site's homepage. The numbers cannot be verified and must not ship. | Ran |
| B7 | Unreal settings are looked up under the game's *title*. The folder is really a project name (`FortniteGame`) or publisher path; Ace Combat 7 on this PC uses `BANDAI NAMCO Entertainment\ACE COMBAT 7\Config`. | Ran |
| B8 | A PCGamingWiki mention of FSR becomes a recommendation of "FSR Quality". That is a feature list, not a tested setting. | Read: `PCGamingWikiAdapter` |

**Goal 4, anti-cheat**

| ID | Defect | Evidence |
|---|---|---|
| C1 | Anti-cheat *files* are well protected, but the app never asks whether the *game* uses anti-cheat. Fortnite's config is classed `SAFE` to edit. B1 is all that prevents it. | Ran |
| C2 | Launch tests escalate to a forced close, including for anti-cheat games. | Read: `terminate_tree(..., FORCE_WAIT)` |

**Goal 5, usability**

| ID | Defect | Evidence |
|---|---|---|
| D1 | A controller can switch pages and pick a library card, nothing else. Prepare, Apply, Undo and every dialog need touch or a mouse. | Read: `_handle_gamepad_buttons` |
| D2 | Text is mostly 8–10 pt, small for a 7-inch 1080p screen. | Read: `ui/views/*.py` |
| D3 | Counts disagree on screen: 90 games on Home, 88 in Library; the same 37 games count as both Ready and Warnings. | Ran |
| D4 | About 4,200 lines of benchmark code have no working FPS, GPU, power or temperature reader on Windows. "Run 15s Benchmark" cannot answer whether the game got faster. | Read: `benchmark/`, DEF-005 to DEF-007 |
| D5 | `gui_app.py` is 3,432 lines, with the old and new GUIs both inside it. | Read |

### Keep

Launcher discovery, launch verification, resumable prepare runs, the
line-preserving config editors, and the backup → write → verify → roll back
transaction. They are careful, tested code. The problem is what feeds them.

---

## Part 2. Review: what the sources say

### Offline rules (official pages, read 2026-12-23)

| Launcher | Rule the app must encode |
|---|---|
| [Xbox / Game Pass](https://support.xbox.com/en-US/help/games-apps/game-setup-and-play/play-games-offline-on-windows-10-using-offline-mode) | 1. Turn on Xbox app → Settings → App → **Offline permissions enabled** (one device at a time, up to three switches a year). 2. **Then** launch each game online once, *even if launched before*. 3. Launch after Windows updates finish, or some games may fail. 4. Offline licences last **30 days** for Game Pass and **1 year** for owned games. A handheld that was never set up gets up to 14 days. |
| [Ubisoft](https://www.ubisoft.com/en-us/help/connectivity-and-performance/article/offline-experience-in-ubisoft-games-on-pc/000063188) | Launch each game online once, on the same store you will use offline. Via Steam, Epic or Xbox, turn on that store's offline mode too. No number of days published. Not every game supports it. |
| [EA](https://help.ea.com/en/articles/platforms/play-games-offline-ea-app/) | Sign in with **Keep me signed in**; go online and log in at least every **30 days**. EA says a first online launch is *not* needed; some players on its forum report otherwise, so do it anyway. |
| Steam, Epic, GOG, Battle.net | Keep the current guidance; show "no published limit" and never invent a number. |

So the 30-day rule is right for EA and Game Pass, and Ubisoft and Xbox need a
launch per game. DRM such as Denuvo can add its own limits, and no reliable
published figure was found. **Only an offline rehearsal proves a game works.**

### Settings sources

| Source | Finding | Decision |
|---|---|---|
| [Deck Verified](https://deckverified.games/) | Works, structured, names the device. Mostly Steam Deck and Legion Go; about 39 of 555 reports mention ROG Ally. Data repo is GPL-3.0. | **Main source.** Fetch at runtime, cache, credit, link. Do not bundle: this repo is MIT. |
| [PCGamingWiki](https://www.pcgamingwiki.com/) | Works. Gives config file location and supported upscalers. | Use for *where* settings live, never *what* to set. Confirm licence terms before bundling text. |
| Steam Deck HQ | API works. | Second source, link and credit. |
| [ROG Ally Life](https://rogallylife.com/) | API returns 403; robots.txt blocks AI crawlers and signals `ai-input=no`. | **Link only.** "Open guide" in the browser. No scraping, no workaround, and Sonnet must not read it to write presets. Ask the owner for permission if you want the data. |
| Lossless Scaling | No anti-cheat vendor has cleared it; its [store page](https://store.steampowered.com/app/993090/Lossless_Scaling) says safety "cannot be guaranteed". | Advice only, and only for games without anti-cheat. |
| [AreWeAntiCheatYet](https://github.com/AreWeAntiCheatYet/AreWeAntiCheatYet) | MIT, 1,167 games, has Steam and Epic IDs. Linux-focused, so incomplete. | Bundle a snapshot with its licence; combine with a local scan. |
| [Xbox default game profiles](https://news.xbox.com/en-us/2025/11/25/rog-xbox-ally-updates-improvements-november-2025/) | On ROG Xbox Ally, sets TDP and FPS cap per game on battery (40 games at launch). | Don't compete. Show TDP as advice; mention this feature. |

Coverage is honest but partial. Of 44 Steam games in the sample library, 12 had
Deck Verified reports, 9 had graphics settings, and 9 lookups returned no usable
data. Most games therefore need a clearly labelled **starting point**, not a
claim of "best settings".

---

## Part 3. Improved design

### Three screens instead of five

1. **Trip.** Pick games and a return date. One list, one status each, one big
   button that does the next thing: *Prepare 6 games*, then *Rehearse offline*,
   then *Ready until 14 Feb*.
2. **Games.** Library. Opening a game shows two cards: **Offline** (what is
   proven, when it expires) and **Settings** (current → recommended).
3. **Settings.** Device, launchers, sources, backups.

Statuses, worst first: `Won't work offline`, `Needs you`, `Expires before you're
back`, `Launched online`, `Proven offline`. A game has exactly one, so counts add up.

Handheld rules: everything reachable with D-pad + A/B; visible focus ring; body
text at least 12 pt; targets at least 44 px at 100% scaling; usable at 1280×720
logical pixels; button hints on screen.

### Offline engine

Stored per installation: `online_launch_at`, `online_confirmed_by`
(`user`|`auto`), `offline_verified_at`, `windows_build`.

- **Prepare** refuses to start without real internet. Test
  `http://www.msftconnecttest.com/connecttest.txt` for the exact body
  `Microsoft Connect Test` (catches captive portals), before *and* after each launch.
- **First launch is user-paced.** The game stays open until the user picks "I
  reached the main menu" or "It didn't work". The timed auto-close is only for
  games already confirmed once.
- **Xbox gate.** Ask once to enable Offline permissions, record the date, and
  treat earlier launches as not counting. A changed Windows build → "launch again".
- **Expiry** = launch date + launcher window, compared with the return date.
  Unknown Xbox ownership uses 30 days.
- **Offline rehearsal.** The user turns on airplane mode (the app opens
  `ms-settings:network-airplanemode`; it never changes the adapter). The app
  confirms there is no internet, launches each game, and records `Proven offline`.

### Settings engine

One JSON file per game replaces the knowledge base, schemas and recommender:

```json
{
  "id": "example-game",
  "title": "Example Game",
  "store_ids": {"steam": "000000"},
  "config": {
    "path": "%LOCALAPPDATA%\\ExampleStudio\\settings.ini",
    "format": "ini",
    "keys": {"vsync": {"key": "VSync", "values": {"on": "true", "off": "false"}}}
  },
  "presets": {
    "z1e": {
      "balanced": {
        "settings": {"vsync": "off"},
        "target_fps": 40,
        "tested_on": "ROG Ally X",
        "source_url": "https://…",
        "verified": "2026-12-23"
      }
    }
  }
}
```

The example shows the *shape* only. Every path, key and value must come from a
real file on a real PC. `config` is optional: without it the game is advice-only.

**Choosing a recommendation, first match wins**
1. A bundled preset for this chip.
2. A Deck Verified report from the same chip class, then a weaker one. A weaker
   device's settings are a safe floor; a stronger one's are not.
3. The starting point below, labelled "Starting point, not tested on this game".

Chip classes: `z1e` (Z1 Extreme, 7840U/8840U), `z2e` (Z2 Extreme), `low` (Z1,
Z2 A, Steam Deck). Unrecognised → starting point only.

**Starting point: best picture for the least GPU.** Our own guidance, not
measured data.

| Order | Setting | Why |
|---|---|---|
| Keep high | Textures (if 6 GB+ is assigned to the GPU), anisotropic filtering | Large visual gain, small GPU cost |
| Drop first | Ray tracing off; volumetrics, reflections, shadows, ambient occlusion to low/medium | Usually the most GPU time for the least visible loss on a 7-inch screen |
| Then | Upscaler: XeSS or FSR 3/4 at Quality, 1080p output | Prefer over lowering resolution |
| Last | 900p or 720p output | Only if the target is still missed |
| Always | Motion blur, film grain, chromatic aberration off; frame cap at target | Steady frame times |

Targets: Battery 30–40 fps, Balanced 40–60, Performance 60+.

**Lossless Scaling advice** (only without anti-cheat, and base fps of about 40+):
cap the game first, then LSFG 3 at 2×, flow scale 75%, borderless window. Say
that it adds input delay. Prefer the game's own FSR/XeSS frame generation. These
are community starting values.

### Anti-cheat policy

This minimises risk. It is not a guarantee, and the app must not claim one.

A game is **protected** if it is on the bundled list, **or** its folder contains
a known anti-cheat file or folder, **or** the scan could not finish.

| For a protected game | |
|---|---|
| Config files | Never written. Settings shown as "change these in the game's menu". |
| Lossless Scaling | Not suggested. |
| Closing | Asked to close normally; never forced. If it stays open, the user closes it. |

For every game: no injection, no DLL swaps, no memory reading, no launch-argument
changes, no elevation, no edits while the game runs. The check lives inside
`apply_plan`, so no screen can bypass it.

### Remove

`benchmark/`; `optimiser/kb.py`, `recommender.py`, `schemas.py` and the KB data;
the five uncited profiles; ROG Ally Life scraping (keep the link); the GitHub and
Steam Community adapters (one duplicates Deck Verified, the other returns no
settings); the old GUI inside `gui_app.py`; the `G6_*` and `P1_3_*` reports.
Git history keeps them all.

**Not doing:** changing TDP, fan or VRAM; a cloud service; accounts; AI-made
settings; measured FPS.

---

## Part 4. Work orders for Sonnet

### Rules for every phase

1. One phase per session, one branch, one PR into `overhaul/main`. Stop at the gate.
2. Read this file and `docs/SAFETY.md` first. If code contradicts this plan, say
   so in the PR instead of guessing.
3. For each defect, write a failing test first, then fix it.
4. **Never invent data.** No setting, config key, path, URL or date without a real
   file or page you opened. If you can't verify it, leave it out.
5. Never weaken `safety.py` or the transaction steps, and never add a force option.
6. No runtime dependencies. Never launch a real game or edit a real config in tests.
   GUI tests open real windows: tell the user before running them.
7. Run `python -m pytest -q -m "not hardware"` before each PR and paste the
   result. Report anything skipped or unverified.

### Phase 0. One codebase
- With the user's OK, commit the uncommitted work in the `GameReady-Windows`
  folder to `fix/process-identity`. Do not include `graft/`. Push it and `feat/device-identity`.
- Create `overhaul/main` from `origin/feature/gaming-gui-redesign`. Merge
  `fix/process-identity`, then `feat/device-identity`.
- Conflicts: keep the redesign's *look*, the other lines' *behaviour* (game
  classification, DPI, "cannot determine" Xbox result, PID identity, exact device).
- One device detector: `device.py` identifies the model; `hardware.py` keeps
  RAM/GPU/battery. One set of IDs, `rog_ally_x` style. Fixes B2.

**Gate:** all three lines' tests pass; a test feeds an RC72LA through detection and gets a device the safety gate accepts.

### Phase 1. Safety first
- Add `anticheat.py`: bundled list + folder scan → `protected`, `clear` or
  `unknown` (treated as protected), with a reason. Match by store ID, then exact title.
- Enforce in `apply_plan`; no forced close for protected games. Fixes C1, C2.
- Add the policy to `docs/SAFETY.md`.

**Gate:** tests prove a Fortnite-style config is refused through `apply_plan` directly, a game with an `EasyAntiCheat` folder but no list entry is refused, and an unreadable folder is refused.

### Phase 2. Offline engine
- Build "Offline engine" above. One rules table per launcher, each with its source URL.
- Delete the three old expiry rules. Fixes A1–A6.
- Existing passes migrate as "launched, not confirmed online". Never upgrade them.

**Gate:** tests cover no internet, captive portal, connection lost mid-launch, Xbox launch before permission, Windows build change, expiry before return date, and rehearsal refused while online.

### Phase 3. Settings engine
- Replace KB, schemas and recommender with per-game JSON and the three-step choice. Keep `configio.py` and `transaction.py`.
- Fix the Deck Verified parser using a saved real response as the fixture (B3). Fix B4, B5, B8. Remove the uncited profiles (B6).
- Add `travelready catalog check`: validates every game file.
- Ship **10 games**. Choose from the user's library: no anti-cheat, real reports, a
  config file present on this PC (B7). For each, change one setting in the game's
  own menu, compare the file before and after, and record the key. The user does
  the in-game part.

**Gate:** on this PC, one real game goes preview → apply → the game's menu shows the new values → undo → file is byte-identical. A game without a file shows advice only.

### Phase 4. Interface
- Build the three screens on the existing `ui/` theme, D-pad navigation included. Delete the old GUI; aim for `gui_app.py` under 800 lines.
- Before coding, show the user a mock-up of Trip and Game detail and get a yes.
- Fixes D1–D3, D5.

**Gate:** screenshots of each screen at 1280×720 and 1920×1080 at 150%; a test completes prepare, apply and undo using controller events only.

### Phase 5. Release
- Remove everything listed under "Remove" that is left (D4). Rewrite the README around the two promises, with limits stated.
- Test on a real ROG Ally X: hardware tests, one Xbox, one EA and one Ubisoft game through prepare **and** rehearsal, one settings apply and undo.
- Build the `.exe` in CI, publish a SHA-256, and explain the unsigned-app SmartScreen warning. Release as a beta.

**Gate:** the user has completed one real offline session. Only then merge to `main`.

### Prompt to paste into a Sonnet session

> Read `docs/OVERHAUL_PLAN.md` and `docs/SAFETY.md` in full. Do **Phase N only**,
> following "Rules for every phase". First list the files you will touch and
> anything in the code that contradicts the plan. Then write the failing tests,
> make them pass, run the full suite, and open a PR into `overhaul/main`. Finish
> with the gate checklist: each item marked proven (with the command output) or
> not proven (with the reason). Do not start the next phase.

After each phase, have a stronger model review the PR against its gate before merging.
