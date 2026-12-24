# What is verified, and what still needs the device

## Verified by the automated tests

Discovery parsers, the library and its migrations, launch and close detection
with fake processes, the offline statuses, anti-cheat refusals, backup, apply,
verify, rollback and undo on sample config files, the preset choice, and the
screens driven by controller events. GitHub builds the program and scans it with
Defender.

## Not verified

Nothing has been confirmed with real games or on a handheld:

| What | Why it needs a real machine |
|---|---|
| Starting and closing a game from each store | Needs the stores, signed in, and owned games |
| A game starting in airplane mode | Needs the real licence checks |
| `shell:AppsFolder\<AppID>` and Xbox package manifests | Needs installed Xbox titles |
| Controller, touch and readability on the panel | Needs the handheld |
| An overnight run with sleep and power events | Needs the hardware |
| A game keeping the values TravelReady wrote | Needs the real game to be played; tested only on copies of its file |

The steps for a person with a handheld are in [DEVICE_TEST.md](DEVICE_TEST.md).
`pytest -m hardware` collects the checks that only a real machine can run.

## Device detection

On a development PC (GMKtec NucBox K8 Plus, Ryzen 7 8845HS with Radeon 780M) on
2026-10-26 the probe ran in about 1.8 s, read every field, and classified the
machine as unrecognised, which is correct: it is not a handheld. Which model
strings real handhelds report is still to be confirmed. Record them here.
