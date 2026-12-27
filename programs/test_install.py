"""Tests install, which puts a custom app on the unit and takes it away again.

Whatever goes wrong: the unit gets the whole app or does not see it at all, and afterwards the
program can always clean up.

    python test_install.py [part of a case name]

The environment variable INSTALL can name another program than out/install.
"""

import os
import struct
import sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))
from emu import (
    CREATE,
    DELETE,
    EEXIST,
    EIO,
    ENOENT,
    ENOSPC,
    STATVFS,
    Failure,
    parse_open,
    statvfs_reply,
)
from emu_truck import (
    BEEP,
    ONE_BUTTON,
    SHOW,
    SLOTS,
    TWO_BUTTONS,
    TruckWithCamera,
    after_shown,
    few_free_slots,
    run_in_truck,
    signal_while_locked,
    traces_left,
    without,
)
from testing import find_cases, list_line, missing_texts, run_cases, wrong_exit

PROGRAM = os.environ.get('INSTALL', 'out/install')
DRIVE = '/u/'
REPORT, MARKER = DRIVE + 'report1.txt', DRIVE + 'started1.txt'
ARGUMENTS = [REPORT, DRIVE + 'app', MARKER]

UNIT_FOLDER = '/fs/sd0/p6/entune/UIE'
APP_FOLDER = UNIT_FOLDER + '/mainmenueapp'
APP_LIST = UNIT_FOLDER + '/appdl/AppInfo.xml'
OUR_LIST = UNIT_FOLDER + '/appdl/open_entune.txt'
UNIT_FOLDERS = {'/fs/sd0/p6', '/fs/sd0/p6/entune'}
UNIT_FOLDERS |= {UNIT_FOLDER, UNIT_FOLDER + '/appdl', UNIT_FOLDER + '/download'}
SOFTWARE = {'/fs/sd0/kingdom.exe': b'menus' * 40000, '/fs/sd0/UIEPExec.exe': b'player'}

STATUS_LINK, STATUS_FILE = APP_FOLDER + '/status.txt', b'/tmp/open_entune/status.txt'

# Subtypes of an open request, besides DELETE
RENAME, MAKE_FOLDER, READ_LINK, MAKE_LINK = 4, 5, 6, 7
EINVAL, ENOTEMPTY = 22, 93
CHANGES = DELETE, RENAME, MAKE_FOLDER, MAKE_LINK

QUESTION = 'Install %s? It gets an icon on the Apps page.'
INSTALLED = 'Installed. Unplug the USB drive, then turn the truck off and on.'
IS_INSTALLED = '%s is installed. Remove it?'
IS_INCOMPLETE = '%s is incomplete. Remove it?'
REMOVED = 'Removed. Unplug the USB drive, then turn the truck off and on.'
NOTHING_CHANGED = 'Nothing was changed. You can unplug the USB drive.'
NOT_INSTALLED = 'That did not work. Nothing was installed. See the report.'
NOT_CLEAN = 'That did not work. Plug the drive in again to clean up.'
NOT_REMOVED = 'Not everything could be removed. See the report.'
DAMAGED = 'The app on the USB drive is damaged. Nothing was changed.'
TOO_LATE = 'Too late, nothing was changed. Press OK, then No.'
TOO_LATE_REMOVED = 'Too late, the old app was removed. Press OK, then No.'
OTHER_APP = 'Another app is on the unit already. Nothing was changed.'
LONGEST_TEXT = 71  # characters


def app(name, **contents):
    """The files of an app on the drive, without the folder: name -> content."""
    files = {
        'AppInfo.xml': b'<AppInfo>%s</AppInfo>' % name.encode(),
        'main.ujbc': name.encode() * 9000,  # more than one block
        'icon_n.BMP': b'BM' + bytes(300),
    }
    files.update(contents)
    lines = [list_line(path, content) for path, content in {**SOFTWARE, **files}.items()]
    return {**files, 'app.txt': (name + '\n' + ''.join(lines)).encode()}


HELLO, OTHER = app('Hello Tacoma'), app('Toolbox')


def with_list(change):
    """Hello Tacoma with a changed list. change gets the text of the list and returns the new."""
    return {**HELLO, 'app.txt': change(HELLO['app.txt'].decode()).encode()}


def on_the_unit(files):
    """The files of an installed app: path on the unit -> content."""
    places = {'AppInfo.xml': APP_LIST, 'app.txt': OUR_LIST}
    return {places.get(name, APP_FOLDER + '/' + name): files[name] for name in files}


class InstallTruck(TruckWithCamera):
    drive = DRIVE
    folders = frozenset(UNIT_FOLDERS)
    size, free = 249824 * 1024, 234417 * 1024  # bytes of the partition
    links = frozenset({STATUS_LINK})  # these files are links, their content is where they lead
    log_lines = ()  # lines in the unit's log before the start

    # Faults. The number counts from 1, None = never.
    unplugged_at = None  # request to a file on the drive after the first message
    power_off_after = None  # change to the unit's storage
    failing_change = None  # change to the unit's storage that is refused
    error = ENOSPC
    flipped_file = None  # this file on the unit is read back with one wrong bit
    step_time = 0  # ms for saving to the unit's storage, and for each block read from a file

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.folders = set(self.folders)
        self.links = set(self.links)
        self.changes = self.drive_requests = 0
        for line in self.log_lines:
            self.write_log(15, line)

    def app_files(self):
        """What is in the unit's app folders."""
        return {p: self.files[p] for p in self.files if p.startswith('/fs/sd0/p6/')}

    def change_storage(self, path):
        """Counts a change to the unit's storage. Returns the Failure if it is refused."""
        assert path.startswith((APP_FOLDER, UNIT_FOLDER + '/appdl')), 'changes ' + path
        self.changes += 1
        if self.changes == self.failing_change:
            return Failure(self.error)
        return None

    def storage_changed(self):
        if self.changes == self.power_off_after:
            self.stop('power off')

    def count_drive_request(self):
        if self.shown:
            self.drive_requests += 1
            if self.drive_requests == self.unplugged_at:
                self.unplug()

    def answer_open(self, connection, message):
        request = parse_open(message)
        path = request.path.rstrip('/')
        if self.on_drive(path):
            self.count_drive_request()
            return super().answer_open(connection, message)
        in_storage = path.startswith('/fs/sd0/p6')
        changing = request.subtype in CHANGES or request.flags & CREATE
        if not in_storage:
            assert not changing or request.file_type or '/SHM/' in path, 'changes ' + path
            return super().answer_open(connection, message)
        if request.subtype == READ_LINK:
            return self.read_link(path)
        if not changing:
            if path in self.folders:
                self.connections[connection] = {'directory': path}
                return 0, b''
            return super().answer_open(connection, message)

        there = path in self.files or path in self.folders
        if request.subtype == DELETE and not there:
            return Failure(ENOENT)
        if request.subtype in (MAKE_FOLDER, MAKE_LINK) and there:
            return Failure(EEXIST)
        failure = self.change_storage(path) or self.change(request, path, connection, message)
        if failure:
            return failure
        self.storage_changed()
        return 0, b''

    def read_link(self, path):
        if path not in self.files:
            return Failure(ENOENT)
        if path not in self.links:
            return Failure(EINVAL)
        return 0, bytes(18) + struct.pack('<H', len(self.files[path])) + self.files[path]

    def change(self, request, path, connection, message):
        """Creates, deletes or renames. Returns a Failure, or None."""
        if path.rsplit('/', 1)[0] not in self.folders:
            return Failure(ENOENT)
        length = struct.unpack_from('<H', message, 0x22)[0]
        other_path = message[0x28 + (length + 7 & ~7) :].split(b'\0')[0]
        if request.subtype == MAKE_FOLDER:
            self.folders.add(path)
        elif request.subtype == MAKE_LINK:
            self.files[path] = other_path
            self.links.add(path)
        elif request.subtype == RENAME:
            old = other_path.decode()
            if old not in self.files:
                return Failure(ENOENT)
            self.files[path] = self.files.pop(old)
        elif path in self.folders:
            if any(name.startswith(path + '/') for name in self.files):
                return Failure(ENOTEMPTY)
            self.folders.remove(path)
        else:
            super().answer_open(connection, message)
        return None

    def answer_devctl(self, connection, message):
        if 'directory' not in self.connections.get(connection, {}):
            return super().answer_devctl(connection, message)
        assert struct.unpack_from('<I', message, 4)[0] == STATVFS
        return statvfs_reply(self.size, self.free)

    def answer_sync(self, connection, message):
        self.takes(self.step_time)
        return super().answer_sync(connection, message)

    def answer_sync_all(self, connection, message):
        self.takes(self.step_time)
        return super().answer_sync_all(connection, message)

    def answer_read(self, connection, message):
        path = self.path_of(connection)
        if self.on_drive(path):
            self.count_drive_request()
        answer = super().answer_read(connection, message)
        if path and '.so' not in path and answer[0]:
            self.takes(self.step_time)
        if path == self.flipped_file and path and answer[0]:
            return answer[0], bytes([answer[1][0] ^ 1]) + answer[1][1:]
        return answer

    def answer_write(self, connection, message):
        path = self.path_of(connection)
        if self.on_drive(path) and self.unplugged:
            return Failure(EIO)
        if not path or self.on_drive(path):
            return super().answer_write(connection, message)
        failure = self.change_storage(path)
        if failure:
            return failure
        answer = super().answer_write(connection, message)
        self.storage_changed()
        return answer


def run(owner='', drive=HELLO, unit=None, folders=None, arguments=ARGUMENTS, **options):
    """Runs install. unit: the files in the unit's app folders, or None.

    folders: the unit's folders, if they are not the ones that belong to these files."""
    files = {DRIVE + 'app/' + name: content for name, content in drive.items()}
    files.update(options.pop('software', SOFTWARE))
    files.update(unit or {})
    files[MARKER] = b'started\n'
    if folders is None:
        folders = UNIT_FOLDERS | ({APP_FOLDER} if unit else set())
    truck = options.pop('truck', InstallTruck)
    options.setdefault('sleep_factor', 40)
    return run_in_truck(
        truck,
        PROGRAM,
        arguments,
        files=files,
        owner=owner,
        folders=frozenset(folders),
        **options,
    )


def restarted(truck, owner, **options):
    """The next start, with the storage as this truck left it."""
    return run(owner, unit=truck.app_files(), folders=truck.folders, **options)


def report_of(truck):
    return truck.files.get(REPORT, b'').decode('latin1')


def is_gone(truck):
    return not truck.app_files() and truck.folders == UNIT_FOLDERS


def is_installed(truck, files=HELLO):
    folders = UNIT_FOLDERS | {APP_FOLDER}
    return truck.app_files() == on_the_unit(files) and truck.folders == folders


def check(truck, code, shown, has=(), free_slots=SLOTS):
    """What must be true after every run that ends by itself."""
    problems = wrong_exit(truck, code) + truck.mistakes + missing_texts(report_of(truck), has)
    texts = [message.text for message in truck.shown]
    if texts != shown:
        problems.append('messages shown: %s' % texts)
    if any(len(text) > LONGEST_TEXT for text in texts):
        problems.append('text too long')
    for message in truck.shown:
        expected = TWO_BUTTONS if message.text.endswith(('it?', 'page.')) else ONE_BUTTON
        if message.buttons != expected:
            problems.append('wrong buttons %d for: %s' % (message.buttons, message.text))
    if set(message.number for message in truck.received) - {SHOW, BEEP}:
        problems.append('unexpected message number')
    if 'SECRET' in report_of(truck) + truck.output.decode('latin1'):
        problems.append('private text in the report')
    if shown and not texts[-1].endswith(('it?', 'page.')):
        if any(ms >= truck.shown[-1].ms for ms, _ in truck.writes):
            problems.append('wrote after the last message')
        if MARKER in truck.files and not truck.unplugged:
            problems.append('the start marker is still there')
    if max(truck.priorities, default=0) > 50 or truck.priority != 5:
        problems.append('priorities %s, at the end %d' % (set(truck.priorities), truck.priority))
    if truck.created:
        problems.append('created shared memory or locks: %s' % truck.created)
    return problems + traces_left(truck, free_slots)


def expect(condition, problem):
    return [] if condition else [problem]


# Installing and removing


def test_install():
    truck = run('Yes OK')
    shown = [QUESTION % 'Hello Tacoma', INSTALLED]
    texts = ['INSTALLED', 'RESULT: DONE (0)', 'main.ujbc: 108000 bytes, checked']
    return check(truck, 0, shown, texts) + expect(is_installed(truck), 'not installed'), truck


def test_do_not_install():
    truck = run('No OK')
    problems = check(truck, 0, [QUESTION % 'Hello Tacoma', NOTHING_CHANGED])
    return problems + expect(is_gone(truck) and not truck.changes, 'changed something'), truck


def test_remove():
    truck = run('Yes OK', unit=on_the_unit(HELLO))
    problems = check(truck, 0, [IS_INSTALLED % 'Hello Tacoma', REMOVED], ['the app is gone'])
    first = next(r.path for r in truck.opened if r.subtype == DELETE)
    return problems + expect(is_gone(truck) and first == APP_LIST, 'not removed'), truck


def test_keep_it():
    truck = run('No OK', unit=on_the_unit(HELLO))
    problems = check(truck, 0, [IS_INSTALLED % 'Hello Tacoma', NOTHING_CHANGED])
    return problems + expect(is_installed(truck) and not truck.changes, 'changed something'), truck


def test_replace_by_another_app():
    truck = run('Yes Yes OK', drive=OTHER, unit=on_the_unit(HELLO))
    shown = [IS_INSTALLED % 'Hello Tacoma', QUESTION % 'Toolbox', INSTALLED]
    return check(truck, 0, shown) + expect(is_installed(truck, OTHER), 'not installed'), truck


def test_remove_and_install_no_other():
    truck = run('Yes No OK', drive=OTHER, unit=on_the_unit(HELLO))
    shown = [IS_INSTALLED % 'Hello Tacoma', QUESTION % 'Toolbox', REMOVED]
    return check(truck, 0, shown) + expect(is_gone(truck), 'not removed'), truck


def test_new_version_with_other_files():
    old = app('Hello Tacoma', **{'old_picture.BMP': b'BM'})
    truck = run('Yes Yes OK', unit=on_the_unit(old))
    shown = [IS_INSTALLED % 'Hello Tacoma', QUESTION % 'Hello Tacoma', INSTALLED]
    return check(truck, 0, shown) + expect(is_installed(truck), 'not installed'), truck


def test_remove_without_messages():
    # Also when the unit is not ready and the app on the drive is damaged
    truck = run(
        drive=with_list(lambda text: 'rubbish'),
        unit=on_the_unit(HELLO),
        arguments=ARGUMENTS + ['remove'],
        change=without('/tmp/SHM/TTBL'),
    )
    problems = wrong_exit(truck, 0) + missing_texts(report_of(truck), ['the app is gone'])
    problems += expect(not truck.received and MARKER not in truck.files, 'sent a message')
    return problems + expect(is_gone(truck), 'not removed'), truck


def test_remove_without_messages_leaves_other_apps():
    unit = {APP_LIST: b'another app', APP_FOLDER + '/main.ujbc': b'another app'}
    truck = run(unit=unit, arguments=ARGUMENTS + ['remove'])
    problems = wrong_exit(truck, 33)
    return problems + expect(truck.app_files() == unit and not truck.changes, 'changed'), truck


def lost_list(*arguments):
    unit = on_the_unit(HELLO)
    del unit[OUR_LIST]
    return run('Yes Yes OK', unit=unit, arguments=ARGUMENTS + list(arguments))


def test_our_list_is_lost():
    truck = lost_list()
    shown = [IS_INSTALLED % 'Hello Tacoma', QUESTION % 'Hello Tacoma', INSTALLED]
    return check(truck, 0, shown) + expect(is_installed(truck), 'not installed'), truck


def test_our_list_is_lost_remove_without_messages():
    truck = lost_list('remove')
    return wrong_exit(truck, 0) + expect(is_gone(truck), 'not removed'), truck


def damaged_list(content):
    truck = run('Yes No OK', unit={**on_the_unit(HELLO), OUR_LIST: content})
    problems = expect(len(truck.shown) == 3, 'messages shown: %s' % truck.shown)
    return problems + wrong_exit(truck, 0) + expect(is_gone(truck), 'not removed'), truck


# Reasons not to install


def refuses(code, shown=(), owner='', state=is_gone, free_slots=SLOTS, **options):
    truck = run(owner, **options)
    return check(truck, code, list(shown), free_slots=free_slots) + expect(
        state(truck), 'changed something'
    ), truck


def test_other_software():
    return refuses(31, software={**SOFTWARE, '/fs/sd0/kingdom.exe': b'other'})


def test_software_file_missing():
    return refuses(31, software={'/fs/sd0/kingdom.exe': SOFTWARE['/fs/sd0/kingdom.exe']})


def bad_list(change):
    return refuses(30, drive=with_list(change))


def test_list_missing():
    return refuses(30, drive={name: HELLO[name] for name in HELLO if name != 'app.txt'})


def test_list_empty():
    return bad_list(lambda text: '')


def test_list_cut_off():
    return bad_list(lambda text: text[:-30])


def test_list_without_app():
    return bad_list(lambda text: '\n'.join(l for l in text.split('\n') if 'main' not in l))


def test_list_without_app_list():
    return bad_list(lambda text: '\n'.join(l for l in text.split('\n') if 'AppInfo' not in l))


def test_list_with_name_out_of_folder():
    return bad_list(lambda text: text.replace('icon_n.BMP', '../../x'))


def test_list_with_hidden_name():
    return bad_list(lambda text: text.replace('icon_n.BMP', '..'))


def test_list_with_long_name():
    return bad_list(lambda text: text.replace('icon_n.BMP', 'x' * 64))


def test_list_with_too_many_files():
    return bad_list(lambda text: text + ''.join(list_line('f%d' % i, b'') for i in range(40)))


def test_name_of_app_too_long():
    return bad_list(lambda text: 'x' * 21 + text)


def test_list_with_windows_line_ends():
    truck = run('Yes OK', drive=with_list(lambda text: text.replace('\n', '\r\n')))
    problems = check(truck, 0, [QUESTION % 'Hello Tacoma', INSTALLED])
    return problems + expect(APP_LIST in truck.files, 'not installed'), truck


def test_list_without_unit_files():
    return bad_list(lambda text: '\n'.join(l for l in text.split('\n') if '/fs/' not in l))


def test_damaged_new_version():
    # The installed app can still be removed, but the damaged one is not offered
    truck = run('Yes OK', drive={**OTHER, 'main.ujbc': b''}, unit=on_the_unit(HELLO))
    problems = check(truck, 32, [IS_INSTALLED % 'Hello Tacoma', REMOVED])
    return problems + expect(is_gone(truck), 'not removed'), truck


def test_app_file_damaged():
    drive = {**HELLO, 'main.ujbc': HELLO['main.ujbc'][:-1] + b'?'}
    return refuses(32, [DAMAGED], 'OK', drive=drive)


def test_app_file_missing():
    drive = {name: HELLO[name] for name in HELLO if name != 'icon_n.BMP'}
    return refuses(32, [DAMAGED], 'OK', drive=drive)


def test_other_app_is_there():
    unit = {APP_LIST: b'another app', APP_FOLDER + '/main.ujbc': b'another app'}
    return refuses(33, [OTHER_APP], 'OK', lambda t: t.app_files() == unit, unit=unit)


def test_install_after_a_cold_start():
    folders = {'/fs/sd0/p6', '/fs/sd0/p6/entune', UNIT_FOLDER}  # it deletes the others
    truck = run('Yes OK', folders=folders)
    problems = check(truck, 0, [QUESTION % 'Hello Tacoma', INSTALLED])
    return problems + expect(truck.app_files() == on_the_unit(HELLO), 'not installed'), truck


def test_folder_without_app_list():
    # The unit deleted its list of apps but not the files, or somebody else left them there
    files = on_the_unit(HELLO)
    unit = {path: files[path] for path in files if path.startswith(APP_FOLDER)}
    truck = run('Yes OK', unit={**unit, APP_FOLDER + '/main.ujbc': b'old'})
    problems = check(truck, 0, [QUESTION % 'Hello Tacoma', INSTALLED])
    return problems + expect(is_installed(truck), 'not installed'), truck


def test_remove_leaves_files_of_others():
    note = APP_FOLDER + '/note.txt'
    truck = run('Yes OK', unit={**on_the_unit(HELLO), note: b'not from us'})
    problems = check(truck, 0, [IS_INSTALLED % 'Hello Tacoma', REMOVED], ['they stay'])
    return problems + expect(list(truck.app_files()) == [note], 'not removed'), truck


def test_no_app_folder():
    shown = ['The unit has no folder for apps. Nothing was changed.']
    folders = {'/fs/sd0/p6'}
    return refuses(34, shown, 'OK', lambda t: t.folders == folders, folders=folders)


def test_no_space():
    shown = ['The unit has too little free storage. Nothing was changed.']
    return refuses(35, shown, 'OK', free=1024 * 1024)


def test_unit_not_ready():
    return refuses(10, change=without('/tmp/SHM/MM21_EVENT_TABLE'))


def test_few_message_slots():
    return refuses(11, change=few_free_slots(300), free_slots=300)


def test_wrong_arguments():
    truck = run(arguments=ARGUMENTS[:2])
    return wrong_exit(truck, 2) + expect(is_gone(truck), 'changed'), truck


def test_report_cannot_be_written():
    truck = run(arguments=['/nowhere/x'] + ARGUMENTS[1:], truck=NoReport)
    return wrong_exit(truck, 4) + expect(is_gone(truck), 'changed'), truck


class NoReport(InstallTruck):
    def answer_open(self, connection, message):
        if parse_open(message).path == '/nowhere/x':
            return Failure(ENOENT)
        return super().answer_open(connection, message)


# The owner and the camera


def test_nobody_answers():
    return refuses(23, [QUESTION % 'Hello Tacoma', TOO_LATE], 'nobody OK')


def test_nobody_answers_the_second_question():
    truck = run('Yes nobody OK', drive=OTHER, unit=on_the_unit(HELLO))
    problems = check(
        truck, 23, [IS_INSTALLED % 'Hello Tacoma', QUESTION % 'Toolbox', TOO_LATE_REMOVED]
    )
    return problems + expect(is_gone(truck), 'not removed'), truck


def test_unit_cannot_show_the_question():
    shown = [QUESTION % 'Hello Tacoma'] * 3 + [NOTHING_CHANGED]
    return refuses(27, shown, 'refused refused refused OK')


def test_question_cannot_be_sent():
    return refuses(25, failing_signal=2, free_slots=SLOTS - 1)


def test_last_beep_cannot_be_sent():
    truck = run('Yes OK', failing_signal=3)
    problems = check(truck, 19, [QUESTION % 'Hello Tacoma'], free_slots=SLOTS - 1)
    return problems + expect(is_installed(truck), 'not installed'), truck


def test_button_not_seen():
    blind = dict(slot_keeps_answer=False, receiver_shows='not listed', recorder_on=False)
    return refuses(24, [QUESTION % 'Hello Tacoma', NOTHING_CHANGED], 'Yes OK', **blind)


def test_camera_stays_on():
    return refuses(21, camera_before=['on'])


def test_camera_stays_on_after_the_question():
    truck = run('Yes OK', camera=[after_shown(0, 1210, 'on')])
    problems = check(truck, 26, [QUESTION % 'Hello Tacoma'])
    return problems + expect(is_installed(truck), 'not installed'), truck


def test_slow_storage():
    # Each step stays below the time limit of a minute, all together take much longer
    truck = run('Yes Yes OK', drive=OTHER, unit=on_the_unit(HELLO), step_time=18000)
    shown = [IS_INSTALLED % 'Hello Tacoma', QUESTION % 'Toolbox', INSTALLED]
    return check(truck, 0, shown) + expect(is_installed(truck, OTHER), 'not installed'), truck


def test_beep_cannot_be_sent():
    return refuses(14, failing_signal=1, free_slots=SLOTS - 1)


def test_camera_on_at_the_start():
    truck = run('Yes OK', camera_before=['on'], camera_after_start=[(20000, 'off')])
    problems = check(truck, 0, [QUESTION % 'Hello Tacoma', INSTALLED])
    return problems + expect(truck.shown[0].ms > 82000, 'did not wait'), truck


def test_camera_during_the_question():
    camera = [after_shown(0, 500, 'on'), after_shown(0, 6000, 'off')]
    truck = run('Yes OK', camera=camera, press_delay=9000)
    problems = check(truck, 0, [QUESTION % 'Hello Tacoma', INSTALLED])
    return problems + expect(is_installed(truck), 'not installed'), truck


def test_camera_while_copying():
    camera = [after_shown(0, 1210, 'on'), after_shown(0, 30000, 'off')]
    truck = run('Yes OK', camera=camera)
    problems = check(truck, 0, [QUESTION % 'Hello Tacoma', INSTALLED])
    return problems + expect(truck.shown[1].ms - truck.shown[0].ms > 32000, 'no wait'), truck


def test_player_lines_in_the_report():
    lines = [
        'REL    8000 UIEPExec.exe[src/a.cpp][#10]open of main.ujbc failed',
        'REL    8000 [src/AppDownloader_main.cpp][#1401]failed to open file',
        'REL    8000 UIEPExec.exe[src/a.cpp][#11]request(1) latitude=SECRET',
        'REL    8000 UIEPExec.exe[src/a.cpp][#12]param(SECRET)',
        'REL    8000 other.exe SECRET',
    ]
    truck = run('No OK', log_lines=lines)
    problems = check(
        truck,
        0,
        [QUESTION % 'Hello Tacoma', NOTHING_CHANGED],
        ['PLAYER ' + line for line in lines[:2]],
    )
    return problems, truck


# Faults at every step


def cleans_up(truck, owner_then):
    """After a fault: the unit never sees half an app, and the next starts install and remove."""
    problems = []
    files = truck.app_files()
    if APP_LIST in files and not is_installed(truck):
        problems.append('the unit sees half an app: %s' % sorted(files))
    again = restarted(truck, owner_then)
    problems += expect(is_installed(again), 'the next start did not install')
    problems += wrong_exit(again, 0)
    silent = restarted(truck, '', arguments=ARGUMENTS + ['remove'])
    problems += expect(is_gone(silent), 'the silent removal left something')
    return problems


def next_answers(truck):
    """What the owner presses at the next start to get the app installed."""
    if OUR_LIST not in truck.files:
        return 'Yes OK'
    return 'No OK' if APP_LIST in truck.files else 'Yes Yes OK'


def power_off_while_installing(step):
    truck = run('Yes OK', power_off_after=step)
    problems = expect(truck.exit == 'power off', 'fewer steps than expected')
    return problems + cleans_up(truck, next_answers(truck)), truck


def power_off_while_removing(step):
    truck = run('Yes OK', unit=on_the_unit(HELLO), power_off_after=step)
    problems = expect(truck.exit == 'power off', 'fewer steps than expected')
    problems += expect(APP_LIST not in truck.files, 'the unit still sees the app')
    return problems + cleans_up(truck, next_answers(truck)), truck


def refused_while_installing(step, error):
    truck = run('Yes OK', failing_change=step, error=error)
    problems = check(truck, 36, [QUESTION % 'Hello Tacoma', NOT_INSTALLED])
    return problems + expect(is_gone(truck), 'something is left'), truck


def refused_while_removing(step):
    truck = run('Yes OK', unit=on_the_unit(HELLO), failing_change=step, error=EIO)
    problems = check(truck, 37, [IS_INSTALLED % 'Hello Tacoma', NOT_REMOVED])
    if APP_LIST in truck.files and step != 1:
        problems.append('the unit still sees the app')
    silent = restarted(truck, '', arguments=ARGUMENTS + ['remove'])
    return problems + expect(is_gone(silent), 'the silent removal left something'), truck


def unplugged(request):
    """The drive is pulled while it is in use. The last message says what is true."""
    truck = run('Yes OK', unplugged_at=request)
    problems = check(truck, 5, [QUESTION % 'Hello Tacoma', NOT_INSTALLED])
    return problems + expect(is_gone(truck), 'something is left'), truck


def test_unplugged_after_the_last_copy():
    truck = run('Yes OK', truck=UnpluggedAtTheEnd)
    problems = check(truck, 5, [QUESTION % 'Hello Tacoma', INSTALLED])
    return problems + expect(is_installed(truck), 'not installed'), truck


class UnpluggedAtTheEnd(InstallTruck):
    def storage_changed(self):
        super().storage_changed()
        if APP_LIST in self.files:
            self.unplug()


def test_file_cannot_be_saved():
    truck = run('Yes OK', truck=NeverSaves)
    problems = check(truck, 36, [QUESTION % 'Hello Tacoma', NOT_INSTALLED])
    return problems + expect(is_gone(truck), 'something is left'), truck


class NeverSaves(InstallTruck):
    def answer_sync(self, connection, message):
        return Failure(EIO)


def wrong_bit(path):
    truck = run('Yes OK', flipped_file=path)
    problems = check(truck, 36, [QUESTION % 'Hello Tacoma', NOT_INSTALLED])
    return problems + expect(is_gone(truck), 'something is left'), truck


def test_cannot_clean_up():
    truck = run('Yes OK', truck=RefusesFromTheFourthOn)
    problems = check(truck, 37, [QUESTION % 'Hello Tacoma', NOT_CLEAN])
    return problems + cleans_up(truck, 'Yes Yes OK'), truck


class RefusesFromTheFourthOn(InstallTruck):
    def change_storage(self, path):
        failure = super().change_storage(path)
        return Failure(EIO) if self.changes >= 4 else failure


def signal(number, messages_before):
    truck = run('Yes OK', truck=signal_while_locked(InstallTruck, number, messages_before))
    code = 90 if number == 11 else 91
    problems = wrong_exit(truck, code) + traces_left(truck)
    return problems + cleans_up(truck, next_answers(truck)), truck


# With "toolbox": the app Toolbox, which has a link to its status


FOR_TOOLBOX = ARGUMENTS + ['toolbox']
TOOLBOX_ON_UNIT = {**on_the_unit(OTHER), STATUS_LINK: STATUS_FILE}


def run_for_toolbox(owner='', **options):
    return run(owner, drive=OTHER, arguments=FOR_TOOLBOX, **options)


def has_toolbox(truck):
    return truck.app_files() == TOOLBOX_ON_UNIT and STATUS_LINK in truck.links


def installs_toolbox(shown, owner='Yes Yes OK', **options):
    truck = run_for_toolbox(owner, **options)
    problems = check(truck, 0, [*shown, QUESTION % 'Toolbox', INSTALLED], ['INSTALLED'])
    return problems + expect(has_toolbox(truck), 'not installed'), truck


def stays_quiet(truck):
    problems = wrong_exit(truck, 38) + missing_texts(report_of(truck), ['UP TO DATE'])
    problems += expect(not truck.received and not truck.changes, 'a message or a change')
    return problems + expect(MARKER in truck.files, 'the start marker is gone')


def test_install_toolbox():
    return installs_toolbox([], 'Yes OK')


def test_toolbox_is_there():
    truck = run_for_toolbox(unit=TOOLBOX_ON_UNIT)
    return stays_quiet(truck) + expect(has_toolbox(truck), 'changed something'), truck


def test_toolbox_replaces_another_app():
    return installs_toolbox([IS_INSTALLED % 'Hello Tacoma'], unit=on_the_unit(HELLO))


def test_toolbox_replaces_an_older_version():
    old = {**on_the_unit(app('Toolbox', **{'old_picture.BMP': b'BM'})), STATUS_LINK: STATUS_FILE}
    return installs_toolbox([IS_INSTALLED % 'Toolbox'], unit=old)


def toolbox_is_damaged(path, content, links=(STATUS_LINK,)):
    """content: what is in this file on the unit, None = it is missing."""
    unit = {**TOOLBOX_ON_UNIT, path: content}
    if content is None:
        del unit[path]
    return installs_toolbox([IS_INCOMPLETE % 'Toolbox'], unit=unit, links=frozenset(links))


def test_toolbox_is_damaged_and_stays():
    unit = {**TOOLBOX_ON_UNIT, APP_FOLDER + '/main.ujbc': b'x'}
    truck = run_for_toolbox('Yes No OK', unit=unit)
    problems = check(truck, 0, [IS_INCOMPLETE % 'Toolbox', QUESTION % 'Toolbox', REMOVED])
    return problems + expect(is_gone(truck), 'not removed'), truck


def test_other_software_and_toolbox_is_there():
    software = {**SOFTWARE, '/fs/sd0/kingdom.exe': b'other'}
    truck = run_for_toolbox(unit=TOOLBOX_ON_UNIT, software=software)
    return check(truck, 31, []) + expect(has_toolbox(truck), 'changed something'), truck


def test_remove_toolbox_without_messages():
    truck = run(drive=OTHER, unit=TOOLBOX_ON_UNIT, arguments=ARGUMENTS + ['remove'])
    problems = wrong_exit(truck, 0) + expect(not truck.received, 'sent a message')
    return problems + expect(is_gone(truck), 'not removed'), truck


def works_again(truck):
    """After a fault the next start with the same drive is quiet, or ends with the whole app."""
    if has_toolbox(truck):
        return stays_quiet(restarted(truck, '', drive=OTHER, arguments=FOR_TOOLBOX))
    owner = 'Yes Yes OK' if OUR_LIST in truck.files else 'Yes OK'
    again = restarted(truck, owner, drive=OTHER, arguments=FOR_TOOLBOX)
    problems = wrong_exit(again, 0) + expect(has_toolbox(again), 'the next start did not install')
    if APP_LIST in truck.files:
        problems.append('the unit sees half an app')
    return problems


def power_off_while_installing_toolbox(step):
    truck = run_for_toolbox('Yes OK', power_off_after=step)
    problems = expect(truck.exit == 'power off', 'fewer steps than expected')
    return problems + works_again(truck), truck


def refused_while_installing_toolbox(step):
    truck = run_for_toolbox('Yes OK', failing_change=step)
    problems = check(truck, 36, [QUESTION % 'Toolbox', NOT_INSTALLED])
    return problems + expect(is_gone(truck), 'something is left'), truck


def power_off_while_removing_toolbox(step):
    arguments = ARGUMENTS + ['remove']
    truck = run(drive=OTHER, unit=TOOLBOX_ON_UNIT, arguments=arguments, power_off_after=step)
    problems = expect(truck.exit == 'power off', 'fewer steps than expected')
    problems += expect(APP_LIST not in truck.files, 'the unit still sees the app')
    return problems + works_again(truck), truck


CASES = {name: (test,) for name, test in find_cases(globals()).items()}
INSTALL_STEPS, REMOVE_STEPS = 11, 5
# Toolbox has one step more, the link, and its program is one block shorter.
for step in range(1, INSTALL_STEPS + 1):
    CASES['power off after change %d of installing toolbox' % step] = (
        power_off_while_installing_toolbox,
        step,
    )
    CASES['change %d of installing toolbox refused' % step] = refused_while_installing_toolbox, step
for step in range(1, REMOVE_STEPS + 2):
    CASES['power off after change %d of removing toolbox' % step] = (
        power_off_while_removing_toolbox,
        step,
    )
for name, *damage in (
    ('program', APP_FOLDER + '/main.ujbc', b'x'),
    ('list of apps', APP_LIST, b'<AppInfo></AppInfo>'),
    ('missing icon', APP_FOLDER + '/icon_n.BMP', None),
    ('missing link', STATUS_LINK, None),
    ('link to another file', STATUS_LINK, b'/tmp/status.txt'),
    ('file instead of the link', STATUS_LINK, b'TBOX01', ()),
):
    CASES['toolbox is damaged, ' + name] = toolbox_is_damaged, *damage
for step in range(1, INSTALL_STEPS + 1):
    CASES['power off after change %d of installing' % step] = power_off_while_installing, step
    CASES['change %d of installing refused' % step] = refused_while_installing, step, ENOSPC
for step in range(1, REMOVE_STEPS + 1):
    CASES['power off after change %d of removing' % step] = power_off_while_removing, step
    CASES['change %d of removing refused' % step] = refused_while_removing, step
for request in range(1, 14):
    CASES['unplugged at request %d' % request] = unplugged, request
for name, content in (
    ('empty', b''),
    ('cut off', HELLO['app.txt'][:200]),
    ('of zeros', bytes(700)),
    ('of junk', bytes(range(256)) * 3),
):
    CASES['our list is damaged, ' + name] = damaged_list, content
for path in on_the_unit(HELLO):
    path = path.replace('.xml', '.new')
    CASES['wrong bit in ' + path.rsplit('/', 1)[1]] = wrong_bit, path
for number in (11, 14):
    for messages_before in (1, 3):  # before the question, and before the last message
        name = 'signal %d with the lock held, after %d messages' % (number, messages_before)
        CASES[name] = signal, number, messages_before
NAMES = list(CASES)


def run_case(number):
    test, *arguments = CASES[NAMES[number]]
    problems, truck = test(*arguments)
    return problems, report_of(truck)


if __name__ == '__main__':
    sys.exit(run_cases(NAMES, run_case, sys.argv[1:]))
