# How the head unit is built

This describes one head unit: a Panasonic 86100-04171 in a 2017 Tacoma, sold as Toyota Entune Premium Audio with navigation. It has software 01018D, which is firmware file 0141. Other versions may differ. Most of it was read from the program files; where something was seen on the truck or run on the PC, the text says so.

## Hardware

| Part | Details |
|---|---|
| Main chip | TI DRA74x with two Cortex-A15 cores and PowerVR SGX544 graphics. The truck reported the general-purpose type, which does not itself demand signed software |
| Memory | 1 GB |
| Storage | 3.75 GB of flash, plus a separate 4 MB start-up flash chip that has not been read |
| Screen | 800x480, with a touch chip on I2C |
| Other processors | A system controller for power, clock and buses, and helper cores for radio and sound |
| Ports | One USB port. There is no hidden USB, network or serial port on the back |

## Software

The operating system is [QNX](https://en.wikipedia.org/wiki/QNX) 6.5: a small kernel, with everything else running as normal programs. That makes it possible to study the head unit one program at a time.

| Program | Job |
|---|---|
| `taskmgr.exe` | Starts everything in 27 steps. The next step begins when every program of the last one has reported |
| `ArtMsg_Server.exe`, `libacua.so` | The [message system](message-system.md) that all programs use |
| `kingdom.exe` | The main screen program, 17.6 MB. It draws every page. The 444 page layouts are code, not files |
| `UIEPMng.exe`, `UIEPExec.exe` | The app player for Toyota's Entune apps. It always runs and has nothing to do. See [custom-apps.md](custom-apps.md) |
| `AppDownloader.exe` | Reads the list of installed apps at every start |
| `graphics.exe` | Manages the layers: menus, app, video, map |
| `vehicle.exe` | Touch, buttons and vehicle signals |
| `navicore.exe` | Navigation |
| `ResourceManager.exe` | The watchdog. It restarts the head unit when certain threads do not get to run |

## Storage

| Place | Size | Content |
|---|---|---|
| `/` | 612 MB | Two identical system images of 168 MB each, and tools |
| `/fs/sd0` | in memory, from the image | The head unit's programs |
| p3 | 21 MB | Settings, trouble memory |
| p4 | 1,762 MB | Music database, phone data |
| p5 | 549 MB | Speech and voice control |
| p6 | 256 MB | Empty, except for four folders for apps that were never installed |
| p7 | 575 MB | Spoken guidance sounds, error logs |
| never mounted | 159 MB | The head unit's own recorder. It is written all the time and may hold old taps |

An update file (`.kwi`) contains one plain QNX image file system with 430 files. That is not the whole system. Of the first 205 files copied from the head unit, 88 are in no update file, among them the shell and the screen library.

## How a picture is made

`kingdom.exe` calls OpenGL ES 1 through EGL, the PowerVR driver draws, and the program `screen` mixes the layers. The menus and the app player use no shaders. A page is a list of rectangles cut out of one 1024x2048 sheet of images and one 2048x512 sheet of letters. In the emulator, the Apps page takes 7 drawing calls. There are so few calls, and such old ones, that any PC graphics card can play them.

From front to back:

| Layer | Drawn by | Notes |
|---|---|---|
| Menus | `kingdom.exe` | Have a see-through hole for map and video |
| App | `UIEPExec.exe` | The menu page over an open app is completely see-through |
| Video and map | several | |

All layers leave the main chip as one mixed picture. The camera picture is not one of them. In reverse the menus only open a see-through page, and the camera seems to be switched in outside the main chip. In the truck it replaces the whole picture, so nothing of an app or the map shows in it.

## What happens when you tap

1. The touch chip reports to `vehicle.exe`.
2. `vehicle.exe` sends message `0x210` to `kingdom.exe`: down, held or up, with x and y in screen pixels.
3. `kingdom.exe` finds the button. If an app is open, it passes the finger on to the app player.
4. The head unit's own recorder notes the place, the time and the button number. The programs read these back in the truck.

Buttons arrive as message `0x211`, with one bit per button. The emulator uses the same two messages for the mouse and the keyboard.

## The watchdog

If certain threads do not get to run for a while, the head unit restarts itself. A program that loops at a high priority can cause that, and a script on the USB most likely did on trip 2 (see [mistakes.md](mistakes.md)). Since then every program here first lowers itself to priority 5.
