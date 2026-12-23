# TravelReady

**Know which PC games will work offline before you travel.**

Some PC games will not start without the internet unless you opened them
online recently. You usually find out on the plane. TravelReady starts your
installed games one by one, checks that each one opens, closes it again, and
then helps you prove which ones work in airplane mode.

It is made for Windows gaming handhelds such as the ROG Ally family, and works
on other Windows 10 and 11 PCs too.

![The Trip screen: one main button and the offline status of every game](docs/images/trip-prepare.png)

*The pictures on this page show made-up games.*

## Download

**[Download TravelReady.exe (0.6.0 beta 1)](https://github.com/ShahzadaYT/GameReady-Windows/releases/download/v0.6.0-beta.1/TravelReady.exe)**
· [release notes and checksum](https://github.com/ShahzadaYT/GameReady-Windows/releases/tag/v0.6.0-beta.1)

It is one portable program for 64-bit Windows 10 or 11. There is nothing to
install: put it in any folder and open it.

> **This is a beta.** It has not been tested on a handheld or with real games
> yet. The current stable version is
> [0.4.0](https://github.com/ShahzadaYT/GameReady-Windows/releases/tag/v0.4.0),
> which has the older screens and
> [its own guide](https://github.com/ShahzadaYT/GameReady-Windows/blob/v0.4.0/README.md).

**"Windows protected your PC".** TravelReady is not code-signed yet, so Windows
may show this the first time. Choose **More info**, then **Run anyway**. Only
download it from this page or this project's
[Releases](https://github.com/ShahzadaYT/GameReady-Windows/releases). To check
the file, compare its SHA-256 with the one in the release notes:

```powershell
Get-FileHash .\TravelReady.exe -Algorithm SHA256
```

## What it does

- **Finds your games** from Steam, Xbox / Game Pass, EA, Epic, Ubisoft, GOG and
  Battle.net, and from folders you add
- **Prepares them in one run:** starts each game through its store where it
  can, checks that it opened, and closes it before starting the next one. You
  can continue a run that was interrupted.
- **Shows an offline status for each game**, with the reason and what to do
- **Tests games in airplane mode**, so you know which ones really start without
  the internet
- **Suggests graphics settings** with three presets: Battery (30 fps),
  Balanced (40 fps, or 30) and Performance (60 fps)
- **Works with a controller:** D-pad or left stick, A, B, X, LB and RB

## Before a trip

1. Connect the charger and the internet. Open each store app once and check
   that you are signed in.
2. In the Xbox app, turn on **Settings > App > Offline permissions**.
3. Open TravelReady. On **Trip**, press **Scan for games**.
4. Press **Prepare games**, set the day you are back, check the list and
   choose **Start**. Leave the device alone until it finishes. A large library
   can take hours, so overnight is a good time.
5. Look at any game marked **Needs you** and follow what it says.
6. Choose **Rehearse offline** and turn on airplane mode when asked. Games that
   start are marked **Proven offline**.

![Preparing: the current game, how many are done and the time left](docs/images/progress.png)

### What each status means

| Status | Meaning |
|---|---|
| **Proven offline** | It started with the internet off |
| **Launched online** | It started online. It has not been tried offline yet |
| **Not prepared yet**, **Launch again** | **Prepare** takes care of it |
| **Needs you** | You have to do something, such as sign in |
| **Expires before you're back** | The store's offline time runs out during your trip |
| **Won't work offline** | It failed offline, or is marked as not playable offline |

EA and Game Pass games have to go online every 30 days, and Xbox games you own
once a year. The other stores publish no number, so TravelReady does not show
one.

"Started" means the game opened a window that stayed up. It does not mean the
game reached its menu.

## Graphics settings

![A game's page: offline status on the left, suggested settings on the right](docs/images/game.png)

Pick a preset and TravelReady suggests settings for your device. For now they
are advice to set in the game's own menu: TravelReady **cannot change any
game's settings by itself yet**. Most values are estimates and are labelled as
such. It does not change your device's power mode.

## Safety and anti-cheat

- It never edits the settings of a game that has, or may have, anti-cheat, and
  never force-closes one.
- It adds nothing to any game, and does not bypass DRM, store sign-in or
  anti-cheat.
- It leaves store apps and anti-cheat programs running and untouched.

More detail:
[docs/SAFETY.md](https://github.com/ShahzadaYT/GameReady-Windows/blob/v0.6.0-beta.1/docs/SAFETY.md).

## If something goes wrong

- **A game is missing:** open **Games > Add or manage**. You can add a folder,
  or look in **Hidden games and other programs**.
- **Something does not work:** open **Settings > Trip tools and diagnostics >
  Diagnostics**.
- **Report a problem:** open an
  [issue](https://github.com/ShahzadaYT/GameReady-Windows/issues) and attach
  `launch.log` from the folder below. Your Windows account name is removed from
  it, but it lists your games and folders, so read it first.

Everything TravelReady saves is in `%LOCALAPPDATA%\TravelReady`. To remove the
app, delete `TravelReady.exe` and that folder.

**Want to help test the beta?** Follow the
[test steps](https://github.com/ShahzadaYT/GameReady-Windows/blob/v0.6.0-beta.1/docs/DEVICE_TEST.md).

## For developers

The new version is not on the `main` branch yet; `main` still holds 0.4.0. To
run 0.6.0 from source you need Python 3.11 or later:

```
git clone --branch v0.6.0-beta.1 https://github.com/ShahzadaYT/GameReady-Windows
cd GameReady-Windows
python run.py              # the window
python run.py --help       # the command line
```

Run the tests, then build the program:

```
pip install -e ".[dev]" pyinstaller
python -m pytest
pyinstaller travelready.spec
```

See [docs/ARCHITECTURE.md](https://github.com/ShahzadaYT/GameReady-Windows/blob/v0.6.0-beta.1/docs/ARCHITECTURE.md)
for how the code is laid out. Released under the [MIT licence](LICENSE).
