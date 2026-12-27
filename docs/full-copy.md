# A full copy of the head unit

`programs/src/dump.c` copies everything it can safely read from the head unit to a USB. `unpack/unpack_dump.py` checks and unpacks the copy on the PC.

The copy is private. It has the phone book, the call list, saved places, paired phones and serial numbers in it, and possibly keys and passwords. Don't post any part of it.

## The run in the truck

The copy was made on trip 6, in one visit.

| | Planned | Result |
|---|---|---|
| Time | 10 to 18 minutes | 20.1 minutes |
| Size on the USB | 1.4 to 2.2 GB | 1,984 MB in 257 files |
| Reading the storage | 20 to 30 MB/s | 16.9 MB/s |
| Writing to the USB | 3 to 10 MB/s | 4.2 MB/s |
| Parts that were unreadable, bad or skipped | | 0 |
| Free message slots before and after | | 1,024 and 1,024 |

All 3.75 GB of the internal storage are there, and on the PC every file in the six mounted partitions could be read.

## What it contains

| In the copy | Not in the copy, and why |
|---|---|
| The whole internal storage, including free space | The 4 MB start-up chip: reading it takes a lock that saving settings also needs |
| Three memory disks | Hidden start-up areas of the storage chip: the driver does not show them |
| 188 shared memory areas | 14 small areas of the Bluetooth programs: the list had a wrong path |
| Log, recorder, message history | Working memory of single programs |
| The framebuffer, twice, as PNG | Device registers: reading some of them changes the device |
| Lists of programs, memory and devices | Open files of each program: the tool for that sends messages to the head unit |

## Why it is safe for the head unit

- It opens everything on the head unit for reading only. The tests stop at any other kind of opening.
- It runs at priority 5, far below sound and screen, and rests after every megabyte.
- It reads memory by address only within the memory chips. A test checks that every page in the list was in use by one of the head unit's own programs.
- At the end it reads the storage a second time and copies the parts that changed in the meantime again. On trip 6 these were 2 of 235.
- You can pull the USB at any time. Every 16 MB part is its own file with checksums, so a half-written one is recognized, and the next start continues where the last one stopped. It starts at most six times.

`dump.c` has one [known fault](writing-programs.md#a-known-fault-in-dump) that did not show on the truck.

## Using it

The Full copy button in [Toolbox](custom-apps.md#toolbox) runs the same program. To run it without Toolbox:

1. Build it with `python programs/build.py`.
2. Put `programs/out/dump` and everything from `programs/usb/dump/` on an empty FAT32 USB with 5 GB free. Create two empty folders on it, `copy` and `facts`.
3. Write the [start file](writing-programs.md#starting-it-on-the-head-unit) onto the USB: `python programs/start_file.py F:/`
4. Plug the USB into the truck and leave the engine running. It takes about 20 minutes, and the head unit shows a message when it is done.
5. Unpack the copy. With the USB as `F:` and a new folder `unit_copy`:

```sh
python unpack/unpack_dump.py F:/copy unit_copy
```

This checks every part, joins the images, extracts the files of every partition and saves the framebuffer as PNG. If the file `copy/all_done` is missing, the copy did not reach its end.

`programs/usb/dump/list.txt` says what is copied and in which order. Small and valuable things come first, so that a short visit already gives you something.
