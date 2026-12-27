# The message system

The head unit is made of about 70 programs that send each other messages. A program that can send the same messages can let the head unit do the work: show a box, play a beep, read the touch.

This works in the truck: a beep, message boxes, and reading which button was pressed.

![A message box with an OK button](images/message_box.png)

*The head unit's own box with text from `programs/src/notify.c`. This picture is from the emulator. The same program did the same in the truck on trip 4.*

## Sending

1. Link against `libacua.so`, like the head unit's own programs. List the libraries in the head unit's order: `libacua.so`, `libmq.so.1`, `libcpp.so.4`, `libc.so.3`. The start script must add `/:/fs/sd0` to `LD_LIBRARY_PATH`.
2. Call `_sys_SetupMM21API(0)` once. On a running head unit this opens shared memory and connects to the message server.
3. Fill in the message and call `_sys_SndMsg(destination, size, message, 0)`.

The library asks `ArtMsg_Server.exe` for the destination, puts the message into one of 1,024 shared slots and signals the receiver. Claude found no check for a registered sender in the code, and the truck accepted these unregistered programs.

| Number | Meaning |
|---|---|
| `0x1F0` | Address of the screen program `kingdom.exe` |
| `0x732` | Address of the app manager `UIEPMng.exe`. The answers to these boxes go there |
| `0x882A` | Beep |
| `0x8818` | Show a message box. In the other direction: the answer |
| `0x210`, `0x211` | Touch, buttons |

The text does not travel in the message. It is written to the shared memory `ENT_SHDATA_MISC`, under the lock `ENT_MISC_LOCK`: type, length, then up to 640 letters as UTF-32. Type 1 shows an OK button, type 3 shows Yes and No.

The answer is 4 bytes: 0 OK, 1 Back, 2 Yes, 3 No, 4 could not be shown.

## Reading the answer

The answer is sent to `UIEPMng.exe` and not to the program that asked. `programs/src/screen.h` reads it in two independent ways, without changing anything:

| Source | Where |
|---|---|
| The receiver's own copy | The stack of its thread, through `/proc/<pid>/as` |
| The message slot | Shared memory `ARTMSG_MSGAREA`, slot n at `n * 0x82C`. Receiver at +0x34, sender at +0x38, size at +0x3C, message at +0x40 |

On trip 5 both gave the right button for 4 of 4 presses, on trip 6 for all five. The head unit's own tap recorder confirms them. It notes button number 0x1608 for Yes, 0x1626 for No and 0x1644 for OK, and the emulator shows the same numbers.

## Rules

- **Send one message, then wait.** If all 1,024 slots fill up, the library forces a restart. The programs here stop when fewer than 512 are free. After every trip the count was back at 1,024.
- **Never register an address to receive messages and then exit.** Messages to a dead receiver keep their slots.
- **Don't hold a lock at low priority.** The programs work at priority 5 and rise to 50 only for the moment of sending.
- Use only the library functions. The server does not check hand-made requests.
- Copy no more than the message's own length. Slots are reused, and the space behind a short message still holds an older one, which can be private.
- **No message while the backup camera is on.** The programs watch the head unit's log for the camera page `BM001_FRM` and for the display request, and wait until both have been off for 2 seconds.

## A menu

`programs/src/menu.c` is a chain of Yes/No boxes: check the head unit's health, record taps for two minutes, copy the log. It worked in the truck on trip 6, on the first try.

![A Yes/No box that asks whether to copy the log](images/menu_question.png)

*The third question, from the emulator. It says what the log can contain before it copies anything.*
