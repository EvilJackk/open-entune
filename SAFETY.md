# Safety

You're doing this at your own risk. Here's what I'd want to know before I start.

- Do it parked. If it takes longer than a few minutes, leave the engine running so the battery doesn't die.
- I've only tried this on a Panasonic 86100-04171 with software 01018D. Toolbox won't install on a different version, but the other programs don't all check that.
- If the head unit acts strange, pull the USB and restart the truck. After that it only runs its own software, plus the app if you installed one.
- The worst that has happened to mine is that it restarted twice by itself. That was most likely a bad script on my USB, and the head unit was fine after that.
- The head unit also shows the backup camera. Mine works like normal with my app open. If you put an app on yours, check it once.

## Things that can mess up your head unit

If you only use Toolbox, you won't do any of these. They're for people who want to change things themselves.

- Writing to the head unit's memory, firmware or start-up chip. My red wave background does change the memory, and I took that risk on my own truck.
- Writing to address `0x146262C` in `kingdom.exe`, or to the picture it points to. That's the see-through part of the menus, and the map, videos and camera show through it.
- Running the head unit's WiFi scripts. They're for a different chip and write to the wrong addresses.
- Starting the head unit's own `screenshot` tool from a script. It waits for a key and never stops. The one in Toolbox is a different program and works fine.
- Putting the patched files from `kernel/` on a head unit. Those are only for the PC.
- Putting an app on it that `app/ujbc.py check` doesn't accept.
- Stopping `UIEPMng.exe`, `UIEPExec.exe` or other programs of the head unit by hand.

## Your data

A full copy or a log can have your phone book, calls, places and serial numbers in it. Don't post those anywhere. The `report.txt` files shouldn't have anything private in them, but look through them before you share one.

The head unit runs what's on a USB without asking, so only plug in USBs you trust.
