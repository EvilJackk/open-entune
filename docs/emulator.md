# The head unit on the PC

There are two ways to run the head unit's software on a PC. Both use the head unit's own, unchanged programs from your own files. [setup.md](setup.md) explains what you need and where it comes from.

| | `emulator/` | `kernel/` |
|---|---|---|
| Runs | About 40 of the head unit's programs | The head unit's own QNX kernel and 33 of its programs |
| Written for it | The answers of the kernel, in Python | A start-up program for a machine that QEMU knows |
| Shows the head unit's screen | Yes, with touch | No, `kingdom.exe` waits at boot step 7 |
| Good for | Apps, messages, the look | Finding out whether a new program behaves on the real kernel |

![The emulator window with the Apps page](images/window.png)

*The Apps page in the window. The head unit's own `kingdom.exe` draws it with the pictures from its own archive.*

## Using it

In the folder `emulator`:

```bat
.\start_unit.bat
```

Home appears after about 15 seconds. `start_unit.bat test` clicks through some pages by itself and saves pictures.

To see a custom app on page 2 of the Apps page:

```bat
python make_app.py "Hello Tacoma" ../app/hello_tacoma/hello.ui
.\start_with_app.bat
```

The Apps page first shows the head unit's hint about phones. Click OK, then the right arrow.

| Input | What it does |
|---|---|
| Mouse | The touch screen. Hold and drag to swipe |
| H, A, P, I, U, T | Home, Audio, Apps, Info, Setup, Phone |
| N | Runs the program `notify` on the head unit |
| R | Switches the reverse signal on and off. There is no camera picture |
| S, Esc | Save a picture, end |

With a [full copy](full-copy.md) of your head unit, `start_with_copy.bat` starts the emulator with its files, settings and memory. The copy is only read. The window then shows real names, numbers and places, so all output goes into the folder `private`, which git ignores.

For tests there are runs without a window, controlled by a step file:

```sh
python run_unit.py -app my_app -all -no io-pkt -n 5 -u 34 -x steps/demo_app.py
```

A step file is a Python file with a function `run(unit)`. The class `Screen` in `steps/helpers.py` has what it needs: `go(seconds)`, `tap(x, y)`, `press(button)`, `snap(name)`. `steps/demo_app.py` and `steps/demo_menu.py` made most of the pictures in this repo. `steps/install.py` installs an app with the program `install`, restarts the head unit, uses the app and removes it. It needs a full copy.

## How it works

![Left: in the truck, a C program sends a message to the head unit's screen program and reads the answer. Right: on the PC, the head unit's programs run in Unicorn, and Python answers their kernel calls and draws their pictures](images/how-it-works.svg)

1. `qnx.py` loads a program with the head unit's own loader and runs its ARM code in [Unicorn](https://www.unicorn-engine.org/).
2. When the code calls the kernel, Python answers. The parts are in the files `qnx_*.py`: threads and priorities, messages, locks, timers, memory, files, starting programs. The head unit's own boot sequence begins with `mq` and `taskmgr.exe`, which starts the other programs.
3. `gfx.py` catches the drawing calls (EGL and OpenGL ES 1; the programs use 54 functions). `replay.py` plays them on the PC's graphics card.
4. `live.py` puts the menus in front of the app and turns the mouse into the messages that the touch chip would cause.

The head unit's clock counts instructions here, so two runs without a window give the same result. That makes faults easy to find. In the window it follows the real clock.

One thing took long to find: the sheet with all button images is never sent with a drawing call. The program asks for its memory address and writes the pixels itself. An emulator that does not watch that memory shows pages without backgrounds and buttons.

## Comparison with the truck

The full copy of the head unit in the truck contains its framebuffer with the Apps page. Claude started the emulator with the settings from that copy and compared the two pictures. At first 2,200 of the 384,000 pixels were different: the clock and the "no phone" sign, which come from chips that are missing here. After setting the time and the phone sign to match that moment, no pixel differs. The same is true for all four pictures of the Apps page in the copy.

The head unit's log agrees too: in both, the caution page at the start has 2,328 corner points and an area of 1,091,388.

Home and the other pages look right, but there is no picture from the truck to compare them with.

## What is missing or made up

There is no radio, map, sound, Bluetooth, USB, network or camera picture. `RadioApp` and `navicore.exe` start, crash without their chips and are held still.

Some hardware has to answer before the boot sequence goes on. These answers are made up, so they say nothing about the real parts:

| Who asks | For what | Who answers in the truck |
|---|---|---|
| `taskmgr.exe` | The start question "UPCHK" | System controller |
| `DomainControl.exe` | "Update media checked", and one late start condition | USB and card drivers |
| `kingdom.exe` | "Who is there" | Other devices on the truck's data bus |
| `kingdom.exe` | Touch and keys | Touch chip |
| `kingdom.exe` | The end of the fade between pages. The fade is switched off here | Not found |

The PC gives every program the time it needs, so the emulator says nothing about speed on the head unit. An endless loop, the most dangerous mistake on a real head unit, only makes the emulator slow.

## The kernel in QEMU

In the folder `kernel`:

```sh
python demo.py
```

This takes about three minutes. It boots the head unit's kernel with two processors, copies a program into the running head unit and starts it, uses the message library, runs `entcheck` over all 430 files, runs the boot sequence up to step 7 with 33 programs, and shows a test picture with mouse and keyboard.

- The machine is QEMU's `vexpress-a15`. Its memory starts at 0x80000000, the same address as in the head unit. The head unit's library uses fixed addresses, so that matters.
- `src/startup.c`, `start.S` and `callouts.S` were written for this. The layouts come from the QNX manual, from the Apache-licensed QNX startup library and from what the kernel reads.
- The kernel file was copied from a running head unit, so its data had already changed. `fixdata.py` puts the start values back.
- `patch_taskmgr.py` and `patch_peripheral.py` write patched copies of two programs to `guest/patched/`, because QEMU lacks the chips they wait for. **The patched files must never go on a head unit.**
- `entcheck` is the one program whose speed can be compared. It took 63 to 94 seconds here and 66 in the truck.

This route showed that a new program was 70 times slower on the real kernel than in the Python emulator, because the kernel repairs every badly aligned memory read. See number 21 in [mistakes.md](mistakes.md).

## Next steps

- Something that answers for the system controller, so that the kernel gets past step 7.
- A `libEGL` and `libGLESv1_CM` for the kernel route that hand the drawing calls to `replay.py`.
- Linux and macOS.

Some smaller faults are known in the `qnx_*.py` files. No program of the head unit seems to run into them:

- After `fork`, the new process has no connections to message queues.
- The priority of an event that is sent as a pulse is ignored.
- A program that is ended by a signal is always reported as ended by signal 11.
- A repeating timer whose start time lies in the past fires once for every period it missed.
