# Writing a program for the head unit

Ten small C programs have run in the truck. They are all in `programs/src`.

| Program | What it does | In the truck | Tests on the PC |
|---|---|---|---|
| `entcheck` | Compares 430 system files with a list of SHA-256 values | Trip 3: all 430 the same, 66 s | 13 |
| `writetest` | Writes one 4 KB file, reads it back, deletes it | Trip 3: passed | 27 |
| `bootcopy` | Copies `/proc/boot` to the USB and checks each copy | Trip 3: 55 of 55 files | 15 |
| `notify` | One beep, one message box | Trip 4: worked | 37 |
| `guide` | Leads you through a test, reads the buttons, watches what the head unit does in reverse | Trip 5: read 4 of 4 presses, missed reverse. Fixed since | 49 |
| `menu` | Health check, tap recorder, log copy | Trip 6: worked, one wrong figure. Fixed since | 102 |
| `dump` | Read-only copy of the whole head unit | Trip 6: complete, 0 errors | 33 |
| `install` | [Puts an app on the head unit](custom-apps.md#putting-an-app-on-the-head-unit) and removes it | Trip 7: installed an app. Trip 8: swapped it for another one | 153 |
| `screenshot` | Saves what is on the screen as a picture | Trip 8: worked | 33 |
| `toolbox` | Does the work for the app [Toolbox](custom-apps.md#toolbox) | Trip 8: six of eight buttons used, all worked | 129 |

The fixes in `guide` and `menu` were tested on the PC and have not been in the truck. The steps of `install` and `toolbox` also ran under the head unit's own kernel.

## Building

You need the unpacked firmware from your map card, see [setup.md](setup.md).

```sh
cd programs
python build.py
```

- The compiler is Zig 0.17.1, used only as a C compiler for `arm-freestanding-eabi`, Cortex-A15, with soft float calls.
- `src/start.S` calls `_init_libc`, `main` and `exit`, and carries the QNX stack note.
- `build.py` links against empty stand-in libraries that hold only function names. It first checks that every name exists in the real library from your `firmware` folder, and stops if one does not. The head unit already has the real libraries.
- The programs use the loader `/usr/lib/ldqnx.so.2` and the header flags `0x5000002`, like the head unit's own.

`notify` comes out at 7 KB and `dump` at 42 KB.

## Testing without a truck

`emu.py` runs the finished ARM program with the head unit's real C library in [Unicorn](https://www.unicorn-engine.org/) and answers its kernel calls. `emu_lib.py` adds the head unit's real `libacua.so`, shared memory, locks and the message server. `emu_truck.py` plays the driver and the camera, and `emu_storage.py` the storage chip and the memory.

The tests then do what a truck does to a program at the worst moment:

- the USB is pulled, slow or full
- a file cannot be read, or the storage changes during the copy
- the head unit is not ready, the message slots run out, or nobody presses a button
- the truck is put in reverse between two lines of code
- the program crashes, or hangs while it holds a lock
- the power goes off after each single change to the head unit's storage

```sh
python test_entcheck.py
python test_writetest.py
python test_bootcopy.py
python test_notify.py
python test_guide.py
python test_menu.py
python test_dump.py
python test_install.py
python test_screenshot.py
python test_toolbox.py
```

They take between 3 seconds and a minute each. `python test_menu.py camera` runs only the cases with "camera" in their name. One check of `test_dump.py` needs `unit_files` and is left out without it.

After that comes the [emulator](emulator.md), where the head unit's real screen program answers, and then the truck.

## Rules for every program

1. Lower your own priority to 5 first. Stop if that fails.
2. Set a time limit.
3. Exit quietly after a crash, so that the head unit's crash dumper is not started.
4. Stop when the USB is pulled.
5. Let the start script run only a fixed number of times, so that a restart can never become a loop. See `programs/usb/*/start.sh`.
6. Open the head unit's files for reading only. There are two exceptions. `writetest` can only create a new file, never overwrite one. `install` writes only into the head unit's folders for apps, and asks first.
7. Follow the [message rules](message-system.md#rules): one message at a time, and none while the camera is on.

## A known fault in dump

`read_part` in `dump.c` does not check whether its seek worked, neither the first one nor the one after a read error. If a seek failed there, the wrong part of the storage would be copied. The second read at the end of the copy would probably show it as a changed part. It did not happen on trip 6, where every file could be read on the PC afterwards. It is still in there because this exact file is the one that was proven in the truck. Fix it before you change anything else in `dump`.

## Starting it on the head unit

The head unit can run a script from a USB by itself. It was probably put in for service.

1. You plug in a USB. If there is no update on it, the head unit looks for a file called `HfoSnnk.ti`. The name is a scrambled `GenTool.sh`.
2. Its program `decode` flips every bit of that file (XOR 0xFF) and saves the result as `/tmp/GenTool.sh`.
3. The head unit runs that file with `sh` as root. It does not ask, and nothing shows on the screen.

`start_file.py` makes the file. With the USB as `F:`:

```sh
cd programs
python start_file.py F:/
```

All it does is run `start.sh` from the USB, so everything else can be normal scripts and programs. `make_drive.py` already adds it for Toolbox. The USB has to be FAT32.

For one of the other programs, copy these to the USB:

| Program | Files |
|---|---|
| `notify`, `guide` | The program from `out/` and the files from its folder in `usb/` |
| `menu` | The same and `out/files.txt` |
| `dump` | The same as `notify`, and two empty folders `copy` and `facts` |
| `install` | See [Custom apps](custom-apps.md#putting-an-app-on-the-head-unit) |
| `entcheck`, `writetest`, `bootcopy` | `start.sh` from `usb/check/`. Everything else goes into a folder `check`: `run.sh`, `boot.txt`, `out/files.txt`, the three programs, and two empty folders `boot1` and `boot2` |

If you write your own `start.sh`:

- The script runs at priority 100 or 150, and the head unit's watchdog only at 55. A command that loops or waits for a key can make the head unit restart. So start your program in the background with `< /dev/null`, end the script right away, and let the program lower its own priority first.
- If the USB is still plugged in after a restart, the script can run again. Count the starts, as every `start.sh` here does. Then a bad program cannot restart the head unit over and over.

The start file used in the truck was longer, because at first nobody knew how the file is scrambled and it held the same command in several forms. The short one has only run on the PC so far, with the head unit's own `decode`, shell and kernel. Toolbox was installed that way there.

During start-up the head unit also looks for a second file, `HfofshbSnnk.ti`. Nothing here uses it.

## A different software version

The program `entcheck` shows how different a head unit is from the one described here. It only reads.

1. Build the programs and make the USB for `entcheck` from the table above, with two changes.
2. Instead of `out/files.txt`, use `usb/files_0141.txt` and name it `files.txt` on the USB. That is the list of the files in version 0141.
3. In `check/run.sh` on the USB, delete everything below the line that starts `entcheck`. The other lines start two more programs, and one of them writes a test file to the head unit.
4. Run `python start_file.py F:/` and plug the USB into the truck for about three minutes. The result is in `check/report1.txt`.
