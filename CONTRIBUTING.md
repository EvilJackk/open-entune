# Helping out

I only have one truck and one head unit, so what helps most is hearing from people with a different one.

- Results from other versions and models. The program [`entcheck`](docs/writing-programs.md#a-different-software-version) compares your head unit's files with mine. Even "169 of 430 files are the same" helps.
- Your own apps. Send me the `.ui` file.
- Corrections, if your head unit does something different from what it says here.
- Getting the emulator to run on Linux or a Mac. [Setup](docs/setup.md) lists the files that only work on Windows.
- Filling in what the emulator is missing, such as sound and USB. [The emulator page](docs/emulator.md#next-steps) says how far it gets.

If you send something:

- No files from Toyota or Panasonic, like firmware, fonts or icons. Names, addresses and checksums are fine.
- Nothing private, like logs or copies from a real head unit.
- Say if you saw it on a head unit, ran it on a PC, read it in the code, or if you're guessing.
- If it's a program for the head unit, have a look at [these rules](docs/writing-programs.md#rules-for-every-program). They keep it from crashing the head unit.

If you changed code, run these before you send it. They only need Python:

```sh
python app/test_ujbc.py
python tools/check_links.py
python tools/check_private.py
```

If you have the files from a head unit, also run the tests for the part you changed, for example `python test_menu.py` in the folder `programs`.
