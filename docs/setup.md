# Setting up the PC

If you only want Toolbox, follow the steps in the [README](../README.md#how-to-get-toolbox) instead. This page is for everything else.

What you need depends on what you want to run:

| To run | You need |
|---|---|
| The [app compiler](app-format.md) | Python 3.9 or newer |
| Building and testing the [C programs](writing-programs.md) | The Python packages and `firmware` |
| The [emulator](emulator.md) | The Python packages, `firmware`, `unit_files` and `unit_boot` |
| The [kernel in QEMU](emulator.md#the-kernel-in-qemu) | All of that and QEMU 11.2 or newer with `qemu-system-arm` |

`unit_files` and `unit_boot` have to be copied from a running head unit with [a program or script on a USB](writing-programs.md#starting-it-on-the-head-unit). To put an app on the head unit you need neither of them.

All of this was done on Windows 11 with Python 3.11. Nobody has tried the emulator on Linux or macOS. `emulator/memory_limit.py`, `emulator/live.py` and `kernel/guestmem.py` use Windows functions.

## Python packages

```sh
pip install -r requirements.txt
```

This includes [Zig](https://ziglang.org/), which is used as the C compiler.

## Files of the head unit

You make these folders from your own head unit and your own map card, and you keep them to yourself.

| Setting | Content | Where it comes from |
|---|---|---|
| `firmware` | The 430 files of firmware 0141 | The `.kwi` file in the folder `PANA` on the map card. For a 2017 Tacoma it is called `13TDANNA-DA11_0141.kwi` |
| `unit_files` | Files of the main disk that are in no update file, and lists from the running head unit | See below |
| `unit_boot` | `/proc/boot` of the running head unit: 55 more files, such as the shell, the kernel and the C library | `programs/src/bootcopy.c` |
| `unit_map` | A copy of the map card, optional | Copy the card on a PC with its write protection on |
| `unit_copy` | A [full copy](full-copy.md), optional | `programs/src/dump.c`, then `unpack/unpack_dump.py` |

To unpack the firmware into the folder that `entune.example.ini` uses, copy the `.kwi` file into the folder of this repo and run:

```sh
python unpack/unpack_kwi.py 13TDANNA-DA11_0141.kwi ../entune-data/firmware
```

`unit_files` has these parts:

| Name | Content |
|---|---|
| `files/` | `/bin`, `/sbin`, `/lib`, `/usr/bin`, `/usr/sbin`, `/usr/lib`, `/etc` and `/fs/sd0/cmd` of the head unit, about 160 files in the same folders |
| `tree/` | More files of the main disk in the same layout, only for the kernel in QEMU |
| `file_lists.txt` | Output of `ls -lR` for the head unit's folders. The emulator uses it to know what exists |
| `dev_list.txt` | Output of `ls -l /dev` |
| `mem.txt` | Output of `pidin mem`, used by one test of `dump` |

There is no finished script for `unit_files` yet. A [full copy](full-copy.md) has most of it:

- Some of the files are in `files/t177/`. Most of the others are in the system image `files/t177/prog2/secondary.ifs`, which `unpack/unpack_kwi.py` can unpack, too.
- About 20 files are in neither and have to be copied from the running head unit. Among them are `/bin/screen`, `/usr/lib/ldqnx.so.2`, `/usr/lib/libscreen.so.1` and `/usr/lib/libWFD.so.1`.
- `dev_list.txt` is `facts/dev.txt` from the USB of the full copy, and `mem.txt` is `facts/pidin_mem.txt`.

## Settings

Copy `entune.example.ini` to `entune.ini` and fill in your folders. git ignores `entune.ini`. Then check it:

```sh
python entune_config.py
```

It lists what it finds. Each value can also come from an environment variable, for example `ENTUNE_FIRMWARE`.

## A first test

```sh
python app/test_ujbc.py
cd programs
python build.py
python test_entcheck.py
```

`build.py` builds the ten programs, three small ones for the tests, and the list of 430 files. If you also have `unit_files` and `unit_boot`, start the emulator from the folder `emulator`:

```bat
.\start_unit.bat test
```

This opens the window, clicks through some pages by itself and ends after about 35 seconds.
