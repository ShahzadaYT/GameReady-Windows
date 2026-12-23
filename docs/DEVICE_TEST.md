# Test on the handheld

Two parts. Part 1 takes about 15 minutes and you watch it. Part 2 runs overnight.

## Part 1: one game from each store

### Put the app on the handheld

1. Copy `TravelReady.exe` to the handheld (USB stick or your own cloud drive).
2. Put it in a folder such as `Documents\TravelReady`, then double-click it.
3. If Windows says "Windows protected your PC", choose **More info**, then
   **Run anyway**. The app is not code-signed yet.

### Before you start

- Connect the charger and the internet.
- Open each store app (Xbox, Steam, Epic, EA, Ubisoft, Battle.net, GOG) once
  and make sure you are signed in.
- In the Xbox app turn on **Settings > App > Offline permissions**.
- Close any game that is already running.
- In TravelReady press **Re-scan** and wait for it to finish.

### Run it

1. Open the **Travel** page and press **Try 1 per store**.
2. The list shows one game for each store. Press **Yes**.
3. Watch, and do not touch the games. Each one should open, stay up for about
   90 seconds, close, and only then should the next one start.
4. If TravelReady says a game is **still open**, close that game yourself. The
   run carries on by itself. Write down which game it was.

### What to write down, per game

- Did it open?
- Did it close by itself?
- Did the next game ever start while this one was still open?
- Did TravelReady say it passed when the game showed only a sign-in, update or
  error window?

### What to send back

- Your notes above, and a photo of the finished queue window.
- The log file. Press **Windows + R**, type `%LOCALAPPDATA%\TravelReady` and
  press Enter. Send `launch.log`. It lists game names, program names and
  folders; your Windows account name is replaced by `<user>`. Read it before
  you send it if you like.

## Part 2: a full overnight run

Do this only after Part 1 looks right.

1. Connect the charger and the internet. Restart the handheld if Windows asks.
2. Open TravelReady. In **Library**, choose the **All** filter and press
   **None** so that no single game is selected.
3. In **Settings** tick **Re-verify games that are already READY**, so that
   every game is checked.
4. Open the **Travel** page and press **Prepare Unready**.
5. Check that the number of games in the list is what you expect, then answer
   the questions and leave it. Do not press the power button. The app keeps
   Windows awake. Plan on roughly 4 to 5 hours for 100 games (an estimate).

### In the morning

- The report lists what needs you, grouped by the reason.
- Send back a photo of that report and `launch.log`.
- Look at the screen and Task Manager: is any game still running?
- If the handheld restarted or the app closed, open TravelReady again. It should
  offer to continue. Say whether it did.

"Started" means the game opened a window that stayed up and responding. It does
not mean the game reached its menu, and it does not prove the game will work
offline.
