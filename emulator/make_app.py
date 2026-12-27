"""Makes the folder of one custom app for the Apps page: the app, its icon and two lists.

    python make_app.py "Hello Tacoma" ../app/hello_tacoma/hello.ui [FOLDER]

The folder is my_app if none is given. The emulator takes it with -app, and programs/src/install.c
puts it on the unit. The format is described in docs/custom-apps.md.

The icon is only the name of the app. For your own icon put a picture icon.png beside the .ui file:
- A square picture, or one that is smaller than 182 x 139, is the symbol above the name of the app.
- Any other picture fills the whole icon, 182 x 139, and needs to have the name in it.
It is made smaller or larger as needed, and what is transparent stays transparent. The unit itself
never writes the name on the icon."""

import hashlib
import os
import shutil
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path[:0] = [REPO, REPO + '/app']
import entune_config  # noqa: F401  (adds the folders "pylibs" of entune.ini to sys.path)
from ui_compiler import compile_app
from ujbc_format import AppError

from PIL import Image, ImageDraw, ImageFont

LONGEST_NAME = 20  # characters. More do not fit into the questions of install.
# The programs of the unit that show an app. install stops if one of them is another version.
UNIT_FILES = (
    '/fs/sd0/AppDownloader.exe',
    '/fs/sd0/UIEPExec.exe',
    '/fs/sd0/UIEPMng.exe',
    '/fs/sd0/kingdom.exe',
)

WIDTH, HEIGHT = 192, 156
# The unit shows only this part of the picture. Around it is the frame that all icons have.
VISIBLE = (5, 9, 187, 148)
VISIBLE_SIZE = (182, 139)
# As on the unit's own icons: the size and top of the symbol, and the middle of the name
SYMBOL_SIZE, SYMBOL_TOP, NAME_MIDDLE = 62, 10, 107
WHITE = (255, 255, 255, 255)
SHADOW = (0, 0, 0, 170)
FONTS = ('seguisb.ttf', 'arialbd.ttf', 'DejaVuSans-Bold.ttf')
# Normal, selected, and "toned down": what the unit shows as long as no app program runs
ICONS = ('icon_n.BMP', 'icon_s.BMP', 'icon_t.BMP')
LANGUAGES = ('English', 'French', 'Spanish', 'AustralianEnglish')

APP_INFO = """<?xml version="1.0" encoding="UTF-8"?>
<AppInfo>
<Header><AppVer>1.0.0</AppVer><AppNum>1</AppNum></Header>
<Applications>
<Application Id="16">
<Category>Other</Category><EntryScreen>Apps</EntryScreen><DriveReg>Off</DriveReg>
<AppName>{names}</AppName>
<StartingType><StartUp Type="User"><URL Url="own"/><StartingOnOff>On</StartingOnOff></StartUp>\
</StartingType>
<Icon>{icons}</Icon>
<DestIcon>{icons}</DestIcon>
<VoiceRecognition Existence="False"/><HomeInfo Existence="False"/><SettingInfo Existence="False"/>
</Application>
</Applications>
</AppInfo>
"""


def draw_icon(name, path):
    """The icon with the picture at path, or only the name if there is none."""
    icon = Image.new('RGBA', (WIDTH, HEIGHT), (0, 0, 0, 0))
    if not os.path.exists(path):
        write_name(icon, name, sum(VISIBLE[1::2]) // 2)
        return icon
    picture = Image.open(path).convert('RGBA')
    is_small = picture.width < VISIBLE_SIZE[0] and picture.height < VISIBLE_SIZE[1]
    if picture.width != picture.height and not is_small:
        paste_centered(icon, resized(picture, *VISIBLE_SIZE), sum(VISIBLE[1::2]) // 2)
        return icon
    symbol = resized(picture, SYMBOL_SIZE, SYMBOL_SIZE)
    paste_centered(icon, symbol, SYMBOL_TOP + SYMBOL_SIZE // 2)
    write_name(icon, name, NAME_MIDDLE)
    return icon


def write_name(icon, name, middle):
    draw = ImageDraw.Draw(icon)
    font = largest_font(name)
    center = sum(VISIBLE[::2]) // 2
    draw.text((center + 1, middle + 1), name, font=font, fill=SHADOW, anchor='mm')
    draw.text((center, middle), name, font=font, fill=WHITE, anchor='mm')


def resized(picture, width, height):
    """As large as fits, with the same shape."""
    scale = min(width / picture.width, height / picture.height)
    size = max(1, round(picture.width * scale)), max(1, round(picture.height * scale))
    return picture.resize(size, Image.LANCZOS)


def paste_centered(icon, picture, middle):
    left = sum(VISIBLE[::2]) // 2 - picture.width // 2
    icon.alpha_composite(picture, (left, middle - picture.height // 2))


def largest_font(name):
    for size in range(33, 9, -1):
        font = find_font(size)
        if font.getlength(name) <= VISIBLE_SIZE[0] - 12:
            return font
    sys.exit('The name is too long for the icon.')


def find_font(size):
    for name in FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    sys.exit('None of these fonts was found: ' + ', '.join(FONTS))


def to_bmp(picture):
    """A BMP file with 32 bits per pixel, alpha included."""
    pixels = picture.transpose(Image.FLIP_TOP_BOTTOM).tobytes('raw', 'BGRA')
    file_header = b'BM' + struct.pack('<IHHI', 54 + len(pixels), 0, 0, 54)
    size = (picture.width, picture.height)
    picture_header = struct.pack('<IiiHHIIiiII', 40, *size, 1, 32, 0, len(pixels), 2835, 2835, 0, 0)
    return file_header + picture_header + pixels


def app_info(name):
    names = icons = ''
    for language in LANGUAGES:
        names += '<App%s>%s</App%s>' % (language, name, language)
        icons += (
            '<Icon%s><IconNormal>icon_n.BMP</IconNormal><IconSelect>icon_s.BMP</IconSelect>'
            '<IconTonedown>icon_t.BMP</IconTonedown></Icon%s>' % (language, language)
        )
    return APP_INFO.format(names=names, icons=icons)


def app_list(name, folder, files):
    """The list for install: the name, then SHA-256, size and name of each file."""
    with open(REPO + '/programs/usb/files_0141.txt', encoding='utf-8') as file:
        lines = [line for line in file if line.split()[2] in UNIT_FILES]
    for file_name in files:
        with open(os.path.join(folder, file_name), 'rb') as file:
            content = file.read()
        digest = hashlib.sha256(content).hexdigest()
        lines.append('%s %d %s\n' % (digest, len(content), file_name))
    return name + '\n' + ''.join(lines)


def main():
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    name, source = sys.argv[1:3]
    folder = sys.argv[3] if len(sys.argv) > 3 else HERE + '/my_app'
    if len(name) > LONGEST_NAME or not name.isascii() or not name.isprintable():
        sys.exit('The name can have %d letters, digits and signs, no accents.' % LONGEST_NAME)
    with open(source, encoding='utf-8') as file:
        text = file.read()
    try:
        app, pictures = compile_app(text, source, os.path.dirname(source))
    except AppError as error:
        sys.exit('refused: %s' % error)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, 'main.ujbc'), 'wb') as file:
        file.write(app)
    for picture in pictures:
        shutil.copy(os.path.join(os.path.dirname(source), picture), folder)
    icon = draw_icon(name, os.path.join(os.path.dirname(source), 'icon.png'))
    for file_name in ICONS:
        with open(os.path.join(folder, file_name), 'wb') as file:
            file.write(to_bmp(icon))
    files = ['AppInfo.xml', 'main.ujbc', *ICONS, *pictures]
    with open(os.path.join(folder, 'AppInfo.xml'), 'w', encoding='utf-8', newline='\n') as file:
        file.write(app_info(name))
    with open(os.path.join(folder, 'app.txt'), 'w', encoding='utf-8', newline='\n') as file:
        file.write(app_list(name, folder, files))
    print('%s has the app %s, %d files and app.txt' % (folder, name, len(files)))


if __name__ == '__main__':
    main()
