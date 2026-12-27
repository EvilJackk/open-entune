# The app format and the compiler

The head unit has a program that plays apps: `UIEPExec.exe`, made for Toyota's Entune App Suite. An app is one file, `main.ujbc`. Claude found no public description of the format, no compiler and no sample file on the head unit. So it read in the player's code what happens with a file, and wrote a compiler: [`app/ujbc.py`](../app/ujbc.py).

Everything on this page was tried in the head unit's own player in the emulator, unless it says "only read". Hello Tacoma also ran in the truck. It does not use `read`, `send` and `press`, so these three were not seen there.

![The app Hello Tacoma with a counter and four buttons](images/custom_app.png)

*[`hello.ui`](../app/hello_tacoma/hello.ui), 50 lines of text, compiled to 1,895 bytes.*

## Using the compiler

It needs only Python.

```sh
cd app
python ujbc.py build hello_tacoma/hello.ui hello_tacoma/main.ujbc
python ujbc.py check hello_tacoma/main.ujbc
python ujbc.py dump hello_tacoma/main.ujbc
```

`build` compiles an app and then checks the result. `check` examines any file strictly. `dump` lists everything in a file, including the instructions.

The compiler refuses everything that was not seen to work in the real player. The player does not protect itself against bad files, and a truck is a bad place to find that out.

## The language

```
app "Example"
var n int = 0

page main
  box 0, 0, 800, 480 fill #101820
  text 40, 40, "Count: " + n size large
  button 40, 120, 300, 100, "Count up"
    n = n + 1
  end
  button 40, 300, 300, 100, "Close" fill #802020
    close
  end
end
```

At the top level:

| Words | Meaning |
|---|---|
| `app "name"` | The first line |
| `var NAME int = 0` | A variable. The types are `int`, `string` and `bool` |
| `sub NAME(p int, ...) ... end` | A subroutine |
| `page NAME ... end` | A page. The first one is shown at the start |
| `on open ... end` | Runs when the app is opened by its icon |
| `on event ... end` | Runs on events from the head unit |

On a page:

| Words | Meaning |
|---|---|
| `box x, y, w, h [fill C] [line C] [clip]` | A rectangle |
| `text x, y, VALUE [size small/normal/large] [color C] [back C]` | One line of text |
| `para x, y, w, h, VALUE [...]` | Text with several lines |
| `image x, y, w, h, "name.png" [, left, top]` | A part of a PNG, not scaled |
| `button x, y, w, h, VALUE [fill C] [color C] [size S] [press C] ... end` | A button, and what it does. `press` is its color under the finger |
| `touch x, y, w, h ... end` | An area without a picture that reacts to a tap |
| `enter ... end` | Runs when the page is shown |
| `every MS ... end`, `after MS ... end` | Timers, 100 ms or more |

Actions are `x = VALUE`, `go page`, `if / else / end`, `call sub(...)`, `random x, low, high`, `beep 1` to `beep 5`, `message "text"`, `log VALUE`, `read x, "name.txt"`, `send VALUE`, `refresh` and `close`. Values can use `+ - * / %`, `== != < > <= >=`, `and or not` and the functions `str() len() time() number() part() min() max() driving()`.

`driving()` reads the word at `0x10` of the shared memory `UIEPMNG_STATE_SHARED`. `UIEPMng.exe` sets it when `kingdom.exe` says whether the truck is driving. In the copy from the parked truck it was 0, which means no. What it does on the road was not tried.

Colors are `#rrggbb` or `#aarrggbb`. Comments start with `# ` or `//`. A page is drawn again by itself when a value on it may have changed. [`tests/all.ui`](../app/tests/all.ui) uses every word once.

## Talking to another program

An app cannot start a program, but it can work together with one that was started from the USB. [`toolbox.ui`](../app/toolbox/toolbox.ui) and [`toolbox.c`](../programs/src/toolbox.c) do this.

| Way | How |
|---|---|
| To the app | `read x, "name.txt"` puts the text of a file in the app's folder into a string variable. If there is no such file, the variable gets `""`. The file can be a link to a file in memory |
| From the app | `send VALUE` asks the player for the file `/open_entune/VALUE`. The player does not open it, because it is outside the app's folder. It writes `invalid path /open_entune/VALUE` into the head unit's log, and the other program looks for that line |

`log` is no way to talk to a program: the player keeps those lines to itself. `read` looks at the file twice, first at its size, so the file should always have the same size and be replaced in one step. Each `send` leaves two small blocks of the player's memory in use, so it belongs to a tap, not to a timer that runs every second.

## Rules of the head unit

The head unit stops an app that does not follow its [rules](custom-apps.md#what-an-app-must-do), so the compiler adds what is needed:

| Rule | What the compiler writes |
|---|---|
| Say "ready" at the start | `toy_NavSystem` function 3 with (0, 0, 0, "") |
| Finish a picture each time the app is opened | The page is drawn again |
| Reset the watchdog | Function 11 every 5 seconds, also while hidden |
| Offer a way out | It refuses an app without a button that leads to `close` |

It also refuses loops, a subroutine that calls itself, `go` inside `enter`, two timers that start each other without a pause, a division by something that could be 0, values of the wrong type, and pictures that are not 8 bit RGB or RGBA PNG.

## The file

Numbers are written in groups of 7 bits, highest group first. The high bit means that more groups follow. Texts are a 2 byte length and UTF-8.

A file starts with `ujbc`, 4 version bytes (the first must be 3) and a fixed text of 26 letters. Then comes `01` with the sections of the app, `00` at their end, and another `00` at the end of the file. There is no signature and no checksum.

The fixed text is a copyright line of UIEvolution. The player refuses a file without it, so the compiler has to write it, like the letters `ujbc`. It does not mean that UIEvolution made your app.

| Section | Content |
|---|---|
| `0a` | Texts, count first |
| `10` | Code, length first |
| `04`, `05` | State variables, normal variables |
| `06` | Functions: result, parameters, own variables, place of the code |
| `09` | Transitions: variable, value, what happens then |
| `08` | Place of the start code |
| `07`, `0b`, `0d` | Templates, parts loaded later, interfaces. Only read, not used by the compiler |

Pages are built from transitions. The program does not draw a page. It gives a state variable a value, and the file says what belongs to that value: elements to show, code to run at once or later, code for events. The look is worked out once, when the value changes. That is why the compiler gives every page two equal values and switches between them to draw it again.

## Elements

| Number | Element | Attributes in order |
|---|---|---|
| 0 | Text line | text, x, y, color, background, letter size |
| 1 | Picture | name, source x, source y, x, y, width, height |
| 2 | Box | x, y, width, height, line, fill, clip |
| 9 | Text with several lines | text, x, y, width, height, color, background, letter size |

Letter sizes are 0 normal, 1 small, 2 large. A box with round corners shows nothing. PNG works, also with transparency; BMP and GIF do not. Ovals, lines, menus, polygons and input fields exist too, but were only read.

| Event | Meaning |
|---|---|
| 0 | Tapped |
| 14 | Finger: 0 down, 1 up, 2 back on the element, 3 left it |
| 12, 13 | Key down, key up. On this head unit only the talk key gets through |

## Instructions

The player is a stack machine. Its interpreter is at 0x15f444 in `UIEPExec.exe` of firmware 0141.

| Number | Does |
|---|---|
| `00` | End |
| `01`, `02` | Push a 4 byte or 1 byte number |
| `03`, `04`, `05` | Push yes, no, "no object" |
| `10` to `16` | Add, subtract, multiply, divide, remainder, smaller, bigger |
| `20` to `26` | Equal, less, greater, and, or, not, "is no object" |
| `60`, `61`, `62` | Push text number n, jump, jump if no |
| `70`, `71`, `72` | The same with the number from the stack |
| `08`+t, `18`+t | Drop, convert to text |
| `48`+t, `58`+t | Store, short and long form |
| `68`+t, `78`+t | Load, short and long form |
| `88`+t, `a8`+t, `e8`+t | Call a function of the app, a built-in function, a function of the head unit |

t is the type: 0 number, 1 text, 2 yes/no, 4 object, 7 nothing. 60 instruction numbers and 14 built-in functions were run with a known result by `app/test_opcodes.py`. About 25 more were only read.

## Tests

| Test | Result |
|---|---|
| `test_ujbc.py`: the compiler and checker alone, with 20,000 damaged files and a cut at every byte | All 1,958 checks pass. Runs in CI |
| `test_opcodes.py`: every instruction and function in the real player | 84 of 84 results as expected |
| `player.py tests/all.ujbc`: every word of the language in the real player | No error |
| `test_long_run.py`: Hello Tacoma with random touches, page changes, hiding and showing | 40 minutes on the head unit's clock without an error, memory use steady |

## What broken files do

`app/test_broken_files.py` gives the player files that the checker would refuse:

| File | Effect in the emulator |
|---|---|
| Missing or empty | One failed start, then nothing |
| Junk, cut off, wrong fixed text, unknown instruction | The player restarts about once a second without end. The menus go on normally |
| Wrong types, empty stack | An error in the log. The app goes on with wrong values |
| No "ready" | The icon stays dark |
| Endless loop | The player's thread never gives up the processor. What that does to the menus of a real head unit is not known |

An endless loop is the most dangerous of these. That is why the language has no loops and the checker refuses every jump backwards.

So only put a file on a head unit that `ujbc.py check` accepts.
