# Open Entune

**I'm not responsible for anything that happens to your truck or your head unit. If you use this, that's on you.**

I've got a 2017 Tacoma with the Entune head unit in it. Toyota ended the apps for it, so I wanted to see if I could put my own stuff on there. So far it's working.

Right now it only works on a head unit with the exact same software version as mine. [Check yours](#check-yours-first) before you download anything.

I'm not a coding expert. I know the basics of how this works, but Claude, which is an AI, wrote the code. I have CVP access for it, which is Anthropic's Cyber Verification Program (Defense tier). The ideas are mine, and I test everything in my own truck.

![Toolbox open on the head unit in the truck](docs/images/toolbox-photo.png)

*Toolbox, the app I added, in my truck. I took this with my phone.*

![The Apps page with a red wave background and glass buttons](docs/images/red-wave-in-truck.png)

*The Apps page with my red wave background. This is a screenshot from the head unit itself, taken with Toolbox.*

![The Apps page with the normal black background](docs/images/toolbox-in-truck.png)

*The same page with the normal background, also a screenshot from my truck.*

## What works so far

In my truck:

- Toolbox, my own app with its own icon. It can check the head unit's files, take screenshots, save the log and a few other things. It stays on there when I turn the truck off and on.
- The red wave background. It also stays on, but I don't know for how long yet. The code for it isn't in here yet, because one of its files has pieces of Toyota's software in it.
- Beeps, messages and Yes/No questions on the screen.
- A separate program that copies the head unit's whole storage to a USB. It's 3.75 GB and took about 20 minutes.

On my PC:

- The head unit's own software in a window that I can click around in. There's no radio, map, sound, Bluetooth or camera in it.
- A small tool that turns a text file into an app.

![The Apps page with a custom icon, the app behind it with a counter and four buttons, and its second page](docs/images/app.gif)

*This one is on the PC. It's the first app I put in my truck, and the circle is my mouse.*

[Trips and results](docs/trips-and-results.md) has every test I did in the truck, including what went wrong.

## CarPlay

I'm looking into whether CarPlay can be added. It would need a USB dongle, and I don't know yet if the head unit is fast enough. I'm not sure where this will go.

## How to get Toolbox

### Check yours first

Toolbox only works with the version I have, because that's the only head unit I can test on. Check these two things before you install anything on your PC:

1. In the truck, press Apps, Setup, General, Software Update (scroll down for it), then Update. That only opens a page with the version numbers, it doesn't update anything. It needs to say Hard No. 86100-04171 and Audio 01018D.
2. Take the map card out of your head unit and put it in your PC. In the folder `PANA`, there needs to be a file called `13TDANNA-DA11_0141.kwi`. That's the head unit's own software, and the programs get built from it. I can't put it on here because it's Toyota's.

If one of those doesn't match, Toolbox won't work on yours yet, so you can skip the rest.

### Make the USB

These are the same programs I ran in my truck. The only new part is the small file that starts them, and I've only tested that on the PC so far.

1. Click the green Code button up top, then Download ZIP. Unzip it.
2. Install [Python](https://www.python.org/downloads/).
3. Copy `13TDANNA-DA11_0141.kwi` from the map card into the folder you just unzipped.
4. Right-click in the unzipped folder, pick Open in Terminal, and run these one after the other:

   ```sh
   pip install -r requirements.txt
   python unpack/unpack_kwi.py 13TDANNA-DA11_0141.kwi ../entune-data/firmware
   cp entune.example.ini entune.ini
   cd programs
   python build.py
   python make_drive.py ../my_drive
   ```

5. You now have a folder called `my_drive`. Copy everything in it to an empty USB (FAT32).

### Put it on your head unit

1. Put the map card back in, turn the truck on and plug in the USB.
2. In a minute or two it asks if you want to install Toolbox. Press Yes.
3. When it says it's done, unplug the USB and turn the truck off and on. Toolbox is now on your Apps page.

Toolbox stays on your head unit, so you can open it any time. To actually run something in it, you need the USB plugged in, because the programs are on there. Plug it in, wait for the beep, and you're good.

If you don't want it anymore, press Remove app in Toolbox. I haven't tried that one in the truck yet, only on the PC. If something doesn't work, [this list](docs/custom-apps.md#toolbox) may help.

This works because the head unit looks for a file called `HfoSnnk.ti` on every USB you plug in, and runs it. If you want to run your own stuff that way, [here's how it works](docs/writing-programs.md#starting-it-on-the-head-unit).

## Make your own app

An app is just a text file. This is one button from [`hello.ui`](app/hello_tacoma/hello.ui):

```
button 40, 210, 340, 100, "Count up"
  count = count + 1
  last = "button"
end
```

[The app format](docs/app-format.md) shows what you can write in there, and [Custom apps](docs/custom-apps.md) shows how to get your app on the head unit.

## More info

Claude wrote these, and they go into a lot more detail than I could. If you ask me something technical, I'll probably have to look it up first.

- [How the head unit is built](docs/how-the-unit-is-built.md)
- [Custom apps](docs/custom-apps.md): how to add one, what it can do, and other ideas
- [The app format](docs/app-format.md): how to write an app
- [Writing programs](docs/writing-programs.md): the programs on the USB, and how the head unit starts them
- [The message system](docs/message-system.md): how the messages and Yes/No questions work
- [The emulator](docs/emulator.md): the head unit's software on a PC
- [A full copy](docs/full-copy.md): what's in it and how to unpack it
- [Setup](docs/setup.md): what you need on your PC for the rest
- [Mistakes](docs/mistakes.md): 33 things that cost us time

If you want to help, or you have a different head unit, see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Anyone's free to use this however they want. It has the [MIT license](LICENSE). You just have to keep my name and the license text in your copy. If you post something you made with it, a link back here would be nice.

## Credits

[Claude](https://www.anthropic.com/claude) wrote the code and most of the text. Anthropic isn't part of this project and doesn't endorse it.

It also uses [Unicorn](https://www.unicorn-engine.org/), [QEMU](https://www.qemu.org/), [Zig](https://ziglang.org/), [PyOpenGL](https://pyopengl.sourceforge.net/), [pyGLFW](https://github.com/FlorianRhiem/pyGLFW), [Pillow](https://python-pillow.org/) and [NumPy](https://numpy.org/). Claude read the head unit's software with [Ghidra](https://ghidra-sre.org/) and [Capstone](https://www.capstone-engine.org/). The start-up code for QEMU uses the data layouts from the QNX startup library, which has the Apache license.

This isn't connected to Toyota, Panasonic, QNX/BlackBerry, Texas Instruments or UIEvolution. The screens in the pictures are mostly their design, so the license doesn't cover those.
