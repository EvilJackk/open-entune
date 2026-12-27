# Custom apps

An app has its own icon and pages, stays on the head unit, and is written in a [small language](app-format.md). A [program](writing-programs.md) is written in C and only runs while the USB is plugged in. This page is about apps.

The head unit can still run apps, but it has had none since Toyota's App Suite ended. This page shows how to add one.

It works in the truck and on the PC.

![The Apps page with a third icon, Hello Tacoma](images/custom_icon.png)

*The Apps page in the emulator on the PC. Weather and Maintenance are factory icons.*

## How the head unit finds an app

| File | Place on the head unit |
|---|---|
| `AppInfo.xml`, the list of apps | `/fs/sd0/p6/entune/UIE/appdl/` |
| `main.ujbc`, the app, and all its pictures | `/fs/sd0/p6/entune/UIE/mainmenueapp/` |

`AppDownloader.exe` reads the list at every start. It asks for no signature, checksum, phone or login. There is one `main.ujbc` for all icons. It is told the number of the icon you tapped, so one file can hold several apps.

`emulator/make_app.py` makes a folder with all of this from a name and the text of an app. These rules for the list came from trying:

| Entry | Rule |
|---|---|
| `Application Id` | Not 0 and not 1. Number 1 belongs to the factory updater, and its icon opens an endless "Downloading 0%". 16 and 17 work |
| `AppNum` | At most 30, and not more than are listed |
| `Category`, `EntryScreen`, `DriveReg`, `AppName`, `StartUp Type` and the three `Existence` entries | All needed. If one is wrong, the head unit refuses the whole list |
| Icon | A 192x156 BMP, 32 bit with transparency, in any colors. The head unit puts it on its own tile and shows only columns 5 to 186 and rows 9 to 147. It never shows the name of an app, so paint it into the picture |

## What an app must do

1. Say "ready" at the start. Until then the icon stays dark.
2. Draw its first page right away when it is opened. Until then nothing opens.
3. Tell the head unit at least every 15 seconds that it is still running, even while it is hidden. After 20 seconds without that, the head unit stops the app.
4. Have a button that closes it. Home, Audio and Apps always work, but there is no Back key.

The [compiler](app-format.md) takes care of all four.

## What an app can do

An app gets the whole 800x480 screen, and touch in the same pixels. Keep the area from x 415 to 530 and y 0 to 50 free, because the menus draw the clock and status signs there. Home, Audio and Apps hide the app. It keeps running and has its values when it is opened again. The head unit's message boxes appear on top and dim it.

| An app can | Tried |
|---|---|
| Draw, react to touch, use timers | In the truck |
| Beep, show a message box, open the on-screen keyboard | On the PC |
| Open the audio source page and the sound page | On the PC |
| Ask whether the truck is moving, and for language, country, date and time | On the PC |
| Ask for position, speed and direction | The call works, but the PC has no position to give. Every request also writes the position into the head unit's log |
| Read files in its own folder | On the PC |
| Write files in its own folder | Only read in the code |
| Use the internet through a phone link | Only read in the code |

An app cannot read the engine, fuel, doors or tires, because the player has no call for that. Claude also found no way for an app to play its own sound.

## Putting an app on the head unit

Toolbox has its own steps in the [README](../README.md#how-to-get-toolbox). This is for any other app, here Hello Tacoma with the USB as `F:`. It needs the programs built as in [Writing programs](writing-programs.md#building).

1. Make the app folder and the start file:

   ```sh
   cd emulator
   python make_app.py "Hello Tacoma" ../app/hello_tacoma/hello.ui
   python ../programs/start_file.py F:/
   ```

2. Copy these to the USB: `programs/out/install`, both files from `programs/usb/install/`, and the folder `emulator/my_app`. Rename that folder to `app` on the USB.
3. Plug the USB into the truck, wait for the question and press Yes. If another app from here is on the head unit, such as Toolbox, it first asks whether to remove that one. The head unit only takes one app folder at a time.
4. When it says it is done, unplug the USB and turn the truck off and on. The app is now on one of the Apps pages.

For an icon, put a picture called `icon.png` next to the `.ui` file. Without one, `make_app.py` draws the name.

To take the app off again, plug the same USB in and press Yes. If the app covers up the question, put an empty file called `remove.txt` on the USB. Then `install` removes the app without asking or showing anything. Give it a minute before you unplug the USB. In the truck, `install` has added an app and swapped it for another one. Taking one off has only been tried on the PC.

Some things to know:

- `install` stops without changing anything if the head unit's four app programs are not from version 0141, if a file on the USB is damaged, or if somebody else's app is on the head unit.
- It copies the list of apps last, so the head unit never sees half an app. In the tests on the PC the power went off after every single step, and the next start always finished or cleaned up.
- The app stays when the truck is turned off and on. "Delete personal data" in the head unit's menu deletes it, and an empty battery probably does too. Then install it again.

If no question comes within three minutes, look on the USB for the newest report (`report1.txt`, `report2.txt` and so on). It says why. If there is no report, delete `started1.txt` to `started3.txt` and try again.

## Toolbox

[Toolbox](../app/toolbox/toolbox.ui) is an app with eight buttons:

| Button | What it does | In the truck |
|---|---|---|
| Full copy | Copies the [whole storage](full-copy.md) to the USB | Not tried from the app |
| Health check | Shows free storage and memory, and whether anything looks unusual | Works |
| Check files | Compares 430 system files with a known-good list | Works |
| Screenshot | Saves a picture of the page you go to in the next 10 seconds | Works |
| Save log | Saves the head unit's own log | Works |
| Record taps | Writes down for two minutes where you tap and which pages open | Works |
| Unit info | Shows the version, storage and running time | Works |
| Remove app | Takes Toolbox off the head unit | Not tried |

![Toolbox open on the head unit in the truck](images/toolbox-photo.png)

*A photo of Toolbox in the truck.*

An app cannot start programs by itself. The program [`toolbox`](../programs/src/toolbox.c) on the USB does the work, and the two [talk to each other](app-format.md#talking-to-another-program). That is why the buttons need the USB. One beep says that it is ready. The results go into the folder `results` on the USB. While you are driving, the app only shows a message.

Screenshot cannot take a picture of Toolbox's own first page yet.

If there is no question and no beep after three minutes, turn the truck off and on with the USB plugged in. If that does not help, look at the USB on a PC:

- `results/start_1.txt` is there: `toolbox` started and failed. The file says why.
- `report1.txt` is there: `install` stopped. The file says why.
- `started1.txt` to `started3.txt` are there: it got interrupted three times, so it stopped trying. Delete the three files and try again.
- Nothing new is there: the USB is probably full or write-protected.

## Other ideas

| Idea | Result |
|---|---|
| Menu of Yes/No boxes, messages with OK | Work in the truck (`menu`, `notify`) |
| Recording taps | Works in the truck. The head unit already records them, `menu` and `toolbox` read that |
| Other backgrounds and button colors | Work in the truck, and stay on when it is turned off and on. They are switched on in the head unit's memory, and no system file is changed. The code is not in this repo yet |
| Hidden color themes | None. The other slots of the color table are empty |
| Text in the gauge cluster | Short text is likely possible. A custom background is not, because the head unit only sends codes and text |
| USB network adapter | Very likely. The driver is on the head unit and only has to be started. Not tried |
| Built-in WiFi | No. The only driver is for a different chip |
| Rear camera at the push of a button, front camera | Possible with a wiring kit. Unlikely by software alone: the "camera start" message opens the camera page but does not switch the picture |
| CarPlay | Being looked into. It needs a USB dongle and a lot of work, and it is not known yet whether the head unit is fast enough. Add-on boxes exist |
| Android Auto | Possible as an experiment with a USB dongle, with a lot of work. Add-on boxes exist |
| Another operating system | Not worth it, because radio, keys and camera would stop working |
| Map updates by USB | No. The map files are tied to the serial number of one card |
| Getting programs on the head unit through the music database update | No. It is only a database |
| Hidden ports on the back | There are none |
