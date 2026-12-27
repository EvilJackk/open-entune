# Trips and results

I did all of these in my own truck in December 2026. Claude got the USB ready, I ran the test in the truck, and then Claude read the results from the USB.

| Trip | What I wanted to know | What happened |
|---|---|---|
| 1 | Does the head unit run a script from my USB? | Yes |
| 2 | What can the script do, and what's on the head unit? | It has full access. It copied 205 system files, and an edited program ran from the USB. The head unit also restarted twice, most likely because of the script |
| 3 | Do programs built from scratch run? | Yes, all three. All 430 system files matched firmware 0141. A 4 KB test file was saved on the head unit, read back and deleted |
| 4 | Can a program talk to the head unit's own programs? | Yes. It beeped and showed a message on the first try |
| 5 | Can it tell which button I pressed? | It got all 4 presses right |
| 6 | Does a menu work, and can I copy everything? | Both worked on the first try. The full copy took 20 minutes with no errors. One number in the menu was wrong |
| 7 | Does my own app run? | Yes. It installed in under 10 seconds, and the icon was still there after I turned the truck off and on. The buttons, the counter and both pages worked |
| 8 | Does Toolbox work? | Yes. It replaced the first app, and all six buttons I tried worked: file check, health check, unit info, log, screenshot and tap recorder. I skipped the full copy and didn't try the button that removes the app |
| 9 | Does the red wave background work, and does it stay? | It works, with glass buttons on the Apps page too. It was still on after I turned the truck off and on, and Toolbox still worked. No system file was changed for it |

The head unit hasn't restarted on its own since trip 2.

## What it left on the head unit

After trip 6, Claude went through the head unit's own logs in the full copy. There were no new errors since trip 3. It only had a few extra lines in there, one for each message I answered and one for each time I plugged in the USB.

## On the PC

| What | Result |
|---|---|
| Tests of the ten programs with the head unit's real libraries | 591 cases, all pass |
| The head unit's screen in a window | Works, with touch |
| The Apps page compared with the picture from the truck | They match exactly once the clock and the phone sign are the same. See [the emulator](emulator.md#comparison-with-the-truck) |
| The head unit's own kernel in QEMU | Starts up part of the way, to step 7 of 27 |
| The app format | 60 instructions and 14 functions were run and did what was expected |
| Custom app, opened from its own icon | Works, and later it worked in the truck too |

## How Claude and I did this

I came up with the ideas, did the tests in the truck and decided what to do next. Claude read the head unit's software, wrote the programs and the emulator, and got each test ready.

I also had other Claude agents check the work. They turned down the first versions of the menu and the full copy because of problems the tests had missed.

Claude gets things wrong too. Early on, 49 claims about the head unit were checked against its files: 13 were right, 10 partly right, 17 wrong, and 9 couldn't be proven either way. Since then, every claim has to say whether it was seen in the truck, run on the PC, read in the code or guessed.

## What I don't know yet

- How long does the red wave background stay on? A crash or a dead battery should bring the normal one back.
- Does an app stay on there for weeks, and what does a dead battery do to it?
- Can programs run without the USB?
- Can a program draw its own window?
- Does a USB network adapter work?
- What's in the 4 MB start-up chip?
- What about other software versions and other Toyotas?
