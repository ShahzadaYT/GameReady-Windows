# TravelReady

**Know which PC games will work offline before you travel.**

Some PC games will not start without the internet unless you opened them
online recently. You usually find out on the plane. TravelReady starts your
installed games one by one, checks that each one opens, closes it again, and
then helps you prove which ones work in airplane mode.

It is made for Windows gaming handhelds such as the ROG Ally family, and works
on other Windows 10 and 11 PCs too.

![The Trip screen: how many games are ready, four steps before leaving, and a tile for every game](docs/images/trip-prepare.png)

*The pictures on this page show made-up games.*

## Download

**[Download the latest TravelReady (zip)](https://github.com/ShahzadaYT/GameReady-Windows/releases/latest/download/TravelReady-windows-x64.zip)**
· [release notes and checksum](https://github.com/ShahzadaYT/GameReady-Windows/releases/latest)

It is a portable program for 64-bit Windows 10 or 11. There is nothing to
install: right-click the zip, choose **Extract All**, then open
`TravelReady.exe` in the extracted folder. Keep the `_internal` folder next to
it.

> **0.7.0 is new.** It has not been tested on a handheld or with real games
> yet. If you try it, please
> [tell us how it went](https://github.com/ShahzadaYT/GameReady-Windows/issues).

**"Windows protected your PC".** TravelReady is not code-signed yet, so Windows
may show this the first time. Choose **More info**, then **Run anyway**. Only
download it from this page or this project's
[Releases](https://github.com/ShahzadaYT/GameReady-Windows/releases). To check
the file, compare its SHA-256 with the one in the release notes:

```powershell
Get-FileHash .\TravelReady-windows-x64.zip -Algorithm SHA256
```

## What it does

- **Finds your games** from Steam, Xbox / Game Pass, EA, Epic, Ubisoft, GOG and
  Battle.net, and from folders you add
- **Prepares them in one run:** starts each game through its store where it
  can, checks that it opened, and closes it before starting the next one. You
  can continue a run that was interrupted.
- **Shows an offline status for each game**, with the reason and what to do
- **Shows your games as cover tiles**, using the pictures Steam already saved
  on your PC. Other games get a plain coloured tile. Each tile has the game's name, store and status under it. Nothing is
  downloaded.
- **Checks before you start:** which stores look signed in, which Steam games
  have an update waiting, battery and free disk space. A step it cannot check
  says so.
- **Finds a game in a long list:** search, jump to the next letter, sort, and
  filter by store or status
- **Saves a problem report** as one zip file, with names and folders removed.
  You see what goes in first, and nothing is sent.
- **Starts a game** with **Play** on its page. TravelReady does not close or
  record that start.
- **Tests games in airplane mode**, so you know which ones really start without
  the internet
- **Suggests graphics settings** with three presets: Battery (30 fps),
  Balanced (40 fps, or 30) and Performance (60 fps)
- **Works with a controller:** D-pad or left stick, A, B, X, Y, LB and RB

## Before a trip

1. Connect the charger and the internet. Open each store app once and check
   that you are signed in.
2. In the Xbox app, turn on **Settings > App > Offline permissions**.
3. Open TravelReady. On **Trip**, press **Scan for games**. Open the step
   cards to see what still needs you.
4. Press **Get ready**, set the day you are back, check the list and
   choose **Start**. Leave the device alone until it finishes. A large library
   can take hours, so overnight is a good time.
5. Look at any game marked **Needs you** and follow what it says.
6. Choose **Rehearse offline** and turn on airplane mode when asked. Games that
   start are marked **Proven offline**.

![Preparing: the current game, how many are done and the time left](docs/images/progress.png)

### What each status means

**Trip** counts a game as ready once it has started, online or offline. A step
marked **Check this yourself** is one TravelReady cannot check. Only Steam
tells whether you are signed in; for the other stores, open them and look.

| On a tile | Meaning |
|---|---|
| **Works offline** | It started with the internet off (**Proven offline**) |
| **Launched online** | It started online. It has not been tried offline yet |
| **To prepare** | Not started yet, or needs starting again. **Get ready** takes care of it |
| **Needs you** | You have to do something, such as sign in |
| **Expires too soon** | The store's offline time runs out during your trip |
| **Won't work offline** | It failed offline, or is marked as not playable offline |

EA and Game Pass games have to go online every 30 days, and Xbox games you own
once a year. The other stores publish no number, so TravelReady does not show
one.

"Started" means the game opened a window that stayed up. It does not mean the
game reached its menu.

## Graphics settings

![A game's page: a wide picture, Play, offline status and suggested settings](docs/images/game.png)

Pick a preset and TravelReady suggests settings for your device. Most values
are estimates and are labelled as such. Most of them you set in the game's own
menu. It does not change your device's power mode.

For two Steam games it can also change a few on/off switches in the settings
file itself:

| Game | Switches |
|---|---|
| ACE COMBAT 7 | VSync, bloom, motion blur, screen space reflections |
| Stronghold Crusader 2 | VSync, depth of field |

The page shows each setting as it is now and as it would be. **Apply** backs up
the file first, **Undo** puts it back, and both are refused while the game is
running. Nothing is applied on a device TravelReady does not recognise; you can
say which handheld you have under **Settings > Tools and diagnostics >
Choose this device**. Whether each game keeps a changed value after it has been
played has not been tested yet.

## Safety and anti-cheat

- It never edits the settings of a game that has, or may have, anti-cheat, and
  never force-closes one.
- It adds nothing to any game, and does not bypass DRM, store sign-in or
  anti-cheat.
- It leaves store apps and anti-cheat programs running and untouched.

More detail:
[docs/SAFETY.md](docs/SAFETY.md).

## If something goes wrong

- **A game is hard to find:** on **Games**, press **Search**, or **Y** to jump
  to the next letter.
- **A game is missing:** open **Games > Add or manage**. You can add a folder,
  or look in **Hidden games and other programs**.
- **Something does not work:** open **Settings > Tools and diagnostics >
  Diagnostics**.
- **Report a problem:** open **Settings > Save a problem report**, then attach
  the zip to an
  [issue](https://github.com/ShahzadaYT/GameReady-Windows/issues). Account,
  computer and folder names are removed, but it lists your games, so read it
  first.

Everything TravelReady saves is in `%LOCALAPPDATA%\TravelReady`. To remove the
app, delete that folder and the one you extracted.

**Want to help test it?** Follow the
[test steps](docs/DEVICE_TEST.md).

## For developers

To run from source you need Python 3.11 or later:

```
git clone https://github.com/ShahzadaYT/GameReady-Windows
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

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
for how the code is laid out. Released under the [MIT licence](LICENSE).
