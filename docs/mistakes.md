# Mistakes

Each of these cost time, and two of them most likely restarted the head unit. The ideas that turned out to be impossible are in [custom-apps.md](custom-apps.md#other-ideas).

## Reading firmware

1. Taking search hits for facts. "Compressed data", "encrypted regions" and "an SSH password" turned out to be ordinary program code and a dummy value built into OpenSSH.
2. Mixing up platforms. Many ideas on the web are about European Harman head units and do not apply to a Panasonic head unit.
3. Studying the wrong version. Look up the version in the service menu before you read any code. Claude started with a newer file than the one in the truck, while the right one was on the truck's own map card.
4. Believing that the update file is the whole system. Of the first 205 files copied from the head unit, 88 are in no update file.
5. Keeping two versions in one folder. Sixteen code listings had the wrong label. Compare a listing with its source file before you trust an address.
6. Reading a switch backwards. `ChangeRecording(1)` turns recording off. Look at both ends of a switch.
7. Taking an example as proof too early. A factory program looked unregistered but still sent messages. It turned out that another program registers it. Try to disprove a good find before you write it down.

## Testing in the truck

8. Running a test that cannot report back. The first script tried to change something and wrote nothing. When nothing appeared, nobody could say which step had failed. A first script should write one file to the USB and do nothing else.
9. Adding an untested extra. A screenshot was added to trip 2 as a bonus. It is the most likely cause of the two restarts.
10. Using a tool that waits for a key. That was the head unit's screenshot tool. It got empty input, never checked for the end of it, and looped at full speed.
11. Not checking the priority. The script ran at priority 150, and everything it started inherited that. The watchdog looks after a thread at 55. Always lower the priority first.
12. Changing the USB after calling it ready.
13. Using the light on the USB as a sign that the program is done. Every pause in a script makes that useless. Let the program show a message instead.
14. Going out without a written question. The result then answers nothing.

## Writing programs for the head unit

15. Copying leftover private text. Message slots are reused, and the space behind a short message still holds an older one. This was found by hiding a marker text in the fake head unit and searching every report for it.
16. Using one flag for two signs. The camera page and the camera picture are reported in separate log lines, and a line about one cleared the other. Keep them apart, and say "off" only when both are off.
17. Checking, then doing slow work, then acting. The program checked the camera, wrote a file and then showed a message. In that gap the driver can shift into reverse. Do the slow work first and check right before acting.
18. Taking a shared lock at low priority. A busy program can push yours aside while you hold the lock, and then the whole head unit waits for you.
19. Forgetting that a recording of taps contains the digits you typed. The place and the button number are enough to work out a phone number. Say so on the screen, and look through a recording before you share it.
20. Printing 0 for "unknown". The free space of `/` came back as an error, because three file systems share that place, and the menu said the storage was full. Print "not readable".
21. Missing a hidden slowdown. The compiler reads memory at odd addresses, and the head unit's kernel repairs each such read as a small fault. Packing 16 MB took 22 seconds instead of 0.3. Compile with `+strict_align`, and try long jobs on the real kernel.
22. Reading shared memory differently than the head unit does. Some areas are used uncached. Reading them cached can return old values.
23. Giving an estimate before measuring. The screen promised about 13 minutes, and the copy took 20. Measure the slowest part first.
24. Believing "not there" from one source. Fourteen memory areas were almost written down as missing, because the list had a wrong path. Check a second source.

## Building the emulator

25. Using thread numbers with the top bit set. The C library reserves that bit, so every unlock failed.
26. Assuming separate buffers for old and new settings. `signal()` passes the same address twice, and clearing it first wiped the new value.
27. Leaving the clock rate out of the system page. The library divides by it.
28. Forgetting that Git Bash rewrites paths such as `/list.txt` into Windows paths. Start tests from Python, or set `MSYS_NO_PATHCONV=1`.
29. Making the fake head unit too polite. It always answered nicely, so 102 tests passed while fault 20 was still inside. Copy what the real head unit answers, including its errors.
30. Running without a memory limit. One run took 90 GB. `emulator/memory_limit.py` now stops long runs before that.
31. Mixing up two named counters. Opening an existing counter returned the wrong number, and it took hours to find out why the app player did not start.
32. Giving the PC's graphics driver a buffer that was too short. It read past the end and crashed the window.

## Building apps

33. Using `Application Id="1"`. That number belongs to the factory updater. The icon opened an endless "Downloading 0%", and Claude first blamed the missing app file.
