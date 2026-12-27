"""File part of the process manager: paths, files, shared memory objects, named semaphores.

Files are read from folders on the PC (Kernel.mounts). What the unit writes stays in memory
(Kernel.files). The methods mXX answer messages of type XX (hexadecimal), see qnx_messages.py.
"""

import hashlib
import os
import struct
import tempfile
import zlib

from qnx_defs import (
    BLOCK,
    EAGAIN,
    EBADF,
    EEXIST,
    EINVAL,
    ENOENT,
    ENOSYS,
    ENOTEMPTY,
    ENOTTY,
    EROFS,
    ESPIPE,
    Err,
    pack32,
    unpack32,
)
from qnx_memory import Blob
from qnx_messages import accept

# Subtypes of IO_CONNECT
CONNECT_COMBINE = 0
CONNECT_COMBINE_CLOSE = 1
CONNECT_OPEN = 2
CONNECT_UNLINK = 3
CONNECT_RENAME = 4
CONNECT_MKNOD = 5
CONNECT_READLINK = 6
CONNECT_LINK = 7
# Extra data of CONNECT_LINK: a program registers a path, or a symbolic link in a file system or in
# memory ("ln -sP")
EXTRA_SYMLINK = 2
EXTRA_REGISTER = 7
EXTRA_MEMORY_SYMLINK = 8

FTYPE_SEM = 8
FTYPE_NAME = 12

# Open flags as they come in the message: the access mode is one higher than in open()
IOFLAG_WRITE = 2
O_APPEND = 8
O_CREAT = 0x100
O_TRUNC = 0x200
O_EXCL = 0x400

XTYPE_OFFSET = 5
XFLAG_NONBLOCK = 0x4000

DCMD_GETFLAGS = 0x40040101
DCMD_SETFLAGS = 0x80040102
DCMD_GETMOUNTFLAGS = 0x40040103
DCMD_STATVFS = 0x40A8020D

NULL_DEVICES = (
    '/dev/null',
    '/dev/tty',
    '/dev/console',
    '/dev/zero',
    '/dev/text',
    '/dev/stdout',
    '/dev/stderr',
    '/dev/stdin',
)

# File kinds without a size, with their stat() mode
MODES = {
    'tty': 0o020666,
    'null': 0o020666,
    'sem': 0o050777,
    'mem': 0o020600,
    'dir': 0o040777,
    'py': 0o020666,
}

# Handle numbers for the paths in Kernel.prefixes
PREFIX_HANDLE = 0x70000000

# Status and data of a request that went well and has nothing to return
DONE = (0, b'')


class File:
    """An open file.

    kind says what data holds: 'file' the content (or None: not read yet), 'shm' a Blob, 'sem' a
    semaphore, 'py' an object with read(), write() and devctl() that plays a device. The kinds
    'dir', 'mem', 'null' and 'tty' have no data.
    """

    def __init__(self, path, data=None, kind='file'):
        self.path = path
        self.data = data
        self.pos = 0
        self.kind = kind
        self.flags = 0


def unix_path(path):
    """normpath() with forward slashes, also on Windows."""
    return os.path.normpath(path).replace('\\', '/')


class Files:
    # The file tree

    def host(self, path):
        """Where a file of the unit is on this PC, or None."""
        for mount, folder in self.mounts:
            if path == mount or path.startswith(mount.rstrip('/') + '/'):
                host_path = folder + path[len(mount.rstrip('/')) :]
                if os.path.exists(host_path):
                    return host_path
        return None

    def data(self, path):
        """The content of a file, or None."""
        if path in self.files:
            return self.files[path]
        host_path = self.host(path)
        if host_path and os.path.isfile(host_path):
            with open(host_path, 'rb') as file:
                return file.read()
        return None

    def program_file(self, path):
        """Path on the PC of a program. If it was written in the emulator, it is saved first."""
        if path not in self.files:
            return self.host(path)
        content = bytes(self.files[path])
        folder = os.path.join(tempfile.gettempdir(), 'entune_programs')
        saved = os.path.join(folder, hashlib.sha256(content).hexdigest())
        if not os.path.exists(saved):
            os.makedirs(folder, exist_ok=True)
            with open(saved, 'wb') as file:
                file.write(content)
        return saved

    def isdir(self, path):
        if path in self.dirs or path == '/':
            return True
        host_path = self.host(path)
        return bool(host_path and os.path.isdir(host_path))

    def listdir(self, path):
        names = set()
        prefix = path.rstrip('/') + '/'
        for mount, folder in self.mounts:
            if path == mount or prefix.startswith(mount.rstrip('/') + '/'):
                host_path = folder + path[len(mount.rstrip('/')) :]
                if os.path.isdir(host_path):
                    names |= set(os.listdir(host_path))
            elif mount.startswith(prefix):
                names.add(mount[len(prefix) :].split('/')[0])
        for known in [*self.files, *self.dirs, *self.links]:
            if known.startswith(prefix) and known != prefix:
                names.add(known[len(prefix) :].split('/')[0])
        if path == '/proc':
            alive = [proc.pid for proc in self.procs.values() if proc.exit_reason is None]
            names |= {str(pid) for pid in alive}
        names.discard('')
        return sorted(names)

    def absolute_path(self, proc, path):
        return unix_path(proc.cwd.rstrip('/') + '/' + path)

    def resolve_links(self, path):
        """Follows the symbolic links in every part of a path, up to eight in a row."""
        for _ in range(8):
            for link, target in self.links.items():
                if path == link or path.startswith(link + '/'):
                    if target[:1] != '/':
                        target = unix_path(link.rsplit('/', 1)[0] + '/' + target)
                    path = target + path[len(link) :]
                    break
            else:
                break
        return path

    def file_data(self, file):
        if file.path in self.files:
            return self.files[file.path]
        if file.data is None:
            file.data = self.data(file.path) or b''
        return file.data

    def open_file(self, conn):
        if conn.file is None:
            raise Err(EBADF)
        return conn.file

    # Opening: everything that names a path

    def m100(self, proc, thread, conn, request):
        """IO_CONNECT"""
        fields = struct.unpack_from('<HHIHHIIIIHHHHBBH', request)
        _type, op, file_type, _reply_max, _entry_max, _key, handle, ioflag, mode = fields[:9]
        _sflag, _access, _zero, path_len, _eflag, extra_type, extra_len = fields[9:]
        path = request[0x28 : 0x28 + path_len].split(b'\0')[0].decode('latin1')
        extra = request[0x28 + ((path_len + 7) & ~7) :]
        if handle >= PREFIX_HANDLE:
            path = self.prefixes[handle - PREFIX_HANDLE] + ('/' + path if path else '')
        elif path[:1] != '/':
            return self.redirect(self.absolute_path(proc, path))
        while '//' in path:
            path = path.replace('//', '/')
        if len(path) > 1:
            path = path.rstrip('/')
        if '/./' in path or path.endswith('/.'):
            path = unix_path(path)

        if op == CONNECT_LINK and extra_type == EXTRA_REGISTER:
            return self.register_server(proc, path, extra)
        if self.overlay:
            if op in (CONNECT_UNLINK, CONNECT_RENAME, CONNECT_LINK, CONNECT_READLINK):
                # These work on the name itself, not on what it links to.
                folder, name = path.rsplit('/', 1)
                path = self.resolve_links(folder or '/').rstrip('/') + '/' + name
            else:
                path = self.resolve_links(path)

        server, chan = self.find_server(path, file_type)
        if server:
            conn.target = chan
            if server['type'] == FTYPE_NAME:
                # Connected at once, the server gets no message.
                self.trace_line('      name %s is %s' % (path, chan.proc.name))
                return DONE
            name = path[len(server['path']) :].lstrip('/')
            self.trace_line('      open %s goes to %s as "%s"' % (path, chan.proc.name, name))
            name = name.encode() + b'\0'
            name_size = len(name)
            if extra or extra_len:
                name = name.ljust((name_size + 7) & ~7, b'\0')
            forwarded = (
                request[:0x10]
                + pack32(server['handle'])
                + request[0x14:0x22]
                + struct.pack('<H', name_size)
                + request[0x24:0x28]
                + name
                + extra
            )
            answer = self.send(thread, chan, forwarded, thread.reply_buffers, thread.send_coid)
            if self.overlay and answer is BLOCK:
                self.chain_servers(thread, conn, path, server, forwarded)
            return answer

        answer = self.open_path(proc, conn, path, op, ioflag, mode, file_type, extra_type, extra)
        outcome = 'error %d' % answer.errno if isinstance(answer, Err) else 'ok'
        self.trace_line(
            '      %s %s sub %d flags %#x type %#x -> %s'
            % (proc.name, path, op, ioflag, file_type, outcome)
        )
        if isinstance(answer, Err):
            return answer
        if op == CONNECT_OPEN and conn.file is not None and conn.file.kind == 'sem':
            # sem_open() tells semaphores apart by the inode number in the answer. Without it two
            # named semaphores of one program become the same one.
            return self.m104(proc, thread, conn, b'')
        if op in (CONNECT_COMBINE, CONNECT_COMBINE_CLOSE):
            return self.combined_requests(proc, thread, conn, extra, answer)
        return answer

    def redirect(self, path):
        """Answer to a relative path: the full path, with this kernel as the only server for it.

        The C library then sends the request again with the handle given here.
        """
        self.prefixes.append(path)
        handle = PREFIX_HANDLE + len(self.prefixes) - 1
        text = path.encode('latin1') + b'\0'
        reply = struct.pack('<IIBBHIHH', 0, 0, 0, 0, 0, 0, 1, len(text))
        entry = struct.pack('<6IH6x', 0, 1, 1, handle, 0, 0xFFFFFFFF, len(text) - 1)
        return 0x80010000, reply + entry + text

    def find_server(self, path, file_type):
        """The registered program for a path and its channel, or (None, None)."""
        # Flags of servers that also get everything below their path
        subtree_flags = 0x101 if self.overlay else 1
        for server in self.servers:
            if server['type'] not in (0, FTYPE_NAME) and server['type'] != file_type:
                continue
            if path != server['path']:
                if not path.startswith(server['path'].rstrip('/') + '/'):
                    continue
                if not (
                    server['flags'] & (0x8000 | subtree_flags) or server['type'] == file_type != 0
                ):
                    continue
            proc = self.procs.get(server['pid'])
            chan = proc and proc.chans.get(server['chid'])
            if chan:
                return server, chan
        return None, None

    def combined_requests(self, proc, thread, conn, requests, answer):
        """Requests that come in the same message as the open. The last one gives the answer.

        opendir() sends two this way: set flags, then stat.
        """
        while len(requests) >= 4:
            combine_len = struct.unpack_from('<H', requests, 2)[0]
            if not combine_len & 0x8000:
                break
            handler = getattr(self, 'm%x' % struct.unpack_from('<H', requests)[0], None)
            if handler:
                result = handler(proc, thread, conn, requests)
                if isinstance(result, Err):
                    return result
            requests = requests[combine_len & 0x7FFF :]
        if len(requests) >= 2:
            handler = getattr(self, 'm%x' % struct.unpack_from('<H', requests)[0], None)
            if handler:
                return handler(proc, thread, conn, requests)
        return answer

    def register_server(self, proc, path, extra):
        _node, pid, chid, handle, flags, file_type = struct.unpack_from('<IiiIII', extra)
        self.last_link_id += 1
        server = {
            'path': path,
            'pid': pid or proc.pid,
            'chid': chid,
            'handle': handle,
            'flags': flags,
            'type': file_type,
        }
        self.servers.insert(0, server)
        # The longest path that fits wins.
        self.servers.sort(key=lambda server: -len(server['path']))
        self.note('REGISTERED', '%s now serves %s' % (proc.name, path))
        return self.last_link_id, b''

    def open_path(self, proc, conn, path, op, ioflag, mode, file_type, extra_type, extra):
        """Handles a path that no program serves."""
        if path.startswith('/dev/name/'):
            return Err(ENOENT)
        if file_type == FTYPE_SEM or path.startswith('/dev/sem/'):
            return self.open_semaphore(conn, path, op, ioflag, extra)
        if path.startswith(('/dev/shmem/', '/tmp/SHM/')):
            return self.open_shared_memory(conn, path, op, ioflag)
        if path == '/dev/mem':
            conn.file = File(path, kind='mem')
            return DONE
        if path in NULL_DEVICES:
            conn.file = File(path, kind='null')
            return DONE
        answer = self.device(proc, conn, path)
        if answer is not None:
            return answer
        if op == CONNECT_UNLINK:
            return self.unlink(proc, path)
        if op == CONNECT_MKNOD:
            return self.make_node(path, mode)
        if op == CONNECT_READLINK:
            if path in self.links:
                target = self.links[path].encode('latin1')
                return 0, struct.pack('<IIBBHIHH', 0, 0, 0, 0, 0, 0, 0, len(target)) + target
            exists = self.isdir(path) or self.data(path) is not None
            return Err(EINVAL) if exists else Err(ENOENT)
        if op == CONNECT_RENAME:
            return self.rename(proc, path, extra)
        if op == CONNECT_LINK:
            if extra_type in (EXTRA_SYMLINK, EXTRA_MEMORY_SYMLINK) and self.overlay:
                self.links[path] = extra.split(b'\0')[0].decode('latin1')
                return DONE
            self.note(
                'PATHS',
                '%s link %s kind %d not built: %s'
                % (proc.name, path, extra_type, extra[:64].hex()),
            )
            return Err(ENOSYS)
        return self.open_regular(proc, conn, path, ioflag)

    def device(self, proc, conn, path):
        """Opens a device. None when there is no such device."""
        return None

    def open_semaphore(self, conn, path, op, ioflag, extra):
        name = path.rsplit('/', 1)[1] if path.startswith('/dev/sem/') else path
        if op == CONNECT_UNLINK:
            self.sems.pop(name, None)
            return DONE
        if name not in self.sems:
            if not ioflag & O_CREAT:
                return Err(ENOENT)
            count = unpack32(extra) if len(extra) >= 4 else 0
            self.sems[name] = {'count': count, 'waiters': []}
        elif ioflag & O_CREAT and ioflag & O_EXCL:
            return Err(EEXIST)
        conn.file = File(name, self.sems[name], 'sem')
        return DONE

    def open_shared_memory(self, conn, path, op, ioflag):
        if op == CONNECT_UNLINK:
            return DONE if self.shared_memory.pop(path, None) else Err(ENOENT)
        if path not in self.shared_memory:
            if not ioflag & O_CREAT:
                return Err(ENOENT)
            self.shared_memory[path] = Blob(path)
        elif ioflag & O_CREAT and ioflag & O_EXCL:
            return Err(EEXIST)
        conn.file = File(path, self.shared_memory[path], 'shm')
        conn.file.flags = ioflag
        if ioflag & O_TRUNC and not self.shared_memory[path].users:
            self.shared_memory[path].size = 0
        return DONE

    def open_regular(self, proc, conn, path, ioflag):
        if self.isdir(path):
            conn.file = File(path, kind='dir')
            return DONE
        if self.data(path) is None:
            if not ioflag & O_CREAT:
                if path.startswith('/dev/'):
                    self.note('DEVICE', '%s opens %s: not there' % (proc.name, path))
                elif '.so' not in path:
                    self.note('FILE MISSING', '%s opens %s' % (proc.name, path))
                return Err(ENOENT)
            if not self.isdir(path.rsplit('/', 1)[0] or '/'):
                return Err(ENOENT)
            self.files[path] = b''
        elif ioflag & O_CREAT and ioflag & O_EXCL:
            return Err(EEXIST)
        if ioflag & O_TRUNC and ioflag & IOFLAG_WRITE:
            self.files[path] = b''
        conn.file = File(path)
        conn.file.flags = ioflag
        return DONE

    def unlink(self, proc, path):
        """Deletes a file or a folder."""
        if self.isdir(path) and self.listdir(path):
            return Err(ENOTEMPTY)
        if path in self.dirs and not self.overlay:
            self.dirs.discard(path)
            return DONE
        if path in self.files:
            del self.files[path]
            if self.overlay:
                self.gone.add(path)
            return DONE
        if self.overlay and (path in self.links or self.data(path) is not None or self.isdir(path)):
            if self.links.pop(path, None) is None:
                self.gone.add(path)
                self.dirs.discard(path)
            self.trace_line('FILES %s deletes %s (in memory only)' % (proc.name, path))
            return DONE
        if self.data(path) is None:
            return Err(ENOENT)
        self.note('FILES', '%s wants to delete %s: refused' % (proc.name, path))
        return Err(EROFS)

    def make_node(self, path, mode):
        if self.isdir(path) or self.data(path) is not None:
            return Err(EEXIST)
        if self.overlay:
            self.gone.discard(path)
        if mode & 0xF000 == 0x4000:
            self.dirs.add(path)
        else:
            self.files[path] = b''
        return DONE

    def rename(self, proc, path, extra):
        """The path is the new name, the old one is in the extra data."""
        old = extra.split(b'\0')[0].decode('latin1')
        if old[:1] != '/':
            old = self.absolute_path(proc, old)
        if not self.overlay:
            if old not in self.files:
                self.note('FILES', '%s wants to rename %s: refused' % (proc.name, old))
                return Err(EROFS)
            self.files[path] = self.files.pop(old)
            return DONE
        data = self.data(self.resolve_links(old))
        if data is None:
            self.note('FILES', '%s wants to rename %s to %s: not possible' % (proc.name, old, path))
            return Err(ENOENT)
        self.files[path] = bytes(data[:])
        self.gone.discard(path)
        self.files.pop(old, None)
        self.gone.add(old)
        return DONE

    # Requests for an open file

    def position(self, file, request):
        """Offset for a read or write, and whether it is the file's own position.

        pread() and pwrite() send the offset in the message; the file's position does not move.
        """
        if unpack32(request, 8) & 0xFF == XTYPE_OFFSET and file.kind in ('file', 'shm'):
            return struct.unpack_from('<Q', request, 16)[0], False
        return file.pos, True

    def m101(self, proc, thread, conn, request):
        """IO_READ"""
        file = self.open_file(conn)
        count = unpack32(request, 4)
        if file.kind == 'sem':
            return self.wait_semaphore(thread, file, nonblock=unpack32(request, 8) & XFLAG_NONBLOCK)
        if file.kind == 'dir':
            data = self.read_dir(file, count)
            return len(data), data
        if file.kind in ('tty', 'null'):
            return DONE
        if file.kind == 'py':
            return file.data.read(proc, thread, file, count)
        offset, is_own = self.position(file, request)
        if file.kind == 'shm':
            data = file.data.read(offset, min(count, max(0, file.data.size - offset)))
        else:
            data = self.file_data(file)[offset : offset + count]
        if is_own:
            file.pos += len(data)
        return len(data), data

    def wait_semaphore(self, thread, file, nonblock):
        """sem_wait() of a named semaphore is a read."""
        sem = file.data
        if sem['count'] > 0:
            sem['count'] -= 1
            return DONE
        if nonblock:
            return Err(EAGAIN)

        def cancel():
            if thread in sem['waiters']:
                sem['waiters'].remove(thread)

        sem['waiters'].append(thread)
        thread.cancel = cancel
        return self.block(thread, 'REPLY', 'named counter ' + file.path)

    def post_semaphore(self, sem):
        sem['waiters'] = [thread for thread in sem['waiters'] if thread.state == 'REPLY']
        if sem['waiters']:
            thread = max(sem['waiters'], key=lambda thread: thread.prio)
            sem['waiters'].remove(thread)
            self.finish(thread, 0)
        else:
            sem['count'] += 1

    def read_dir(self, file, count):
        """The next entries (struct dirent) that fit into count bytes. The position is an index."""
        names = self.listdir(file.path)
        data = b''
        while file.pos < len(names):
            name = names[file.pos].encode() + b'\0'
            size = (20 + len(name) + 7) & ~7
            if len(data) + size > count:
                break
            data += struct.pack('<QQhh', file.pos + 10, file.pos + 1, size, len(name) - 1)
            data += name.ljust(size - 20, b'\0')
            file.pos += 1
        return data

    def m102(self, proc, thread, conn, request):
        """IO_WRITE"""
        file = self.open_file(conn)
        count = unpack32(request, 4)
        xtype = unpack32(request, 8)
        if xtype & 0xFF not in (0, XTYPE_OFFSET):
            self.note(
                'DEVICE',
                'write of %s with unknown kind %#x' % (proc.name, xtype),
                once=('wx', proc.name),
            )
        if file.kind == 'sem':
            self.post_semaphore(file.data)
            return DONE
        offset, is_own = self.position(file, request)
        start = 16 if is_own else 24
        data = request[start : start + count]
        if file.kind == 'tty':
            self.trace_line('OUTPUT %s: %r' % (proc.name, data))
        if file.kind in ('tty', 'null'):
            return count, b''
        if file.kind == 'py':
            return file.data.write(proc, thread, file, data)
        if file.kind == 'dir':
            return Err(EBADF)
        if file.kind == 'shm':
            blob = file.data
            blob.ensure(offset + count)
            blob.mem[offset : offset + count] = data
            blob.size = max(blob.size, offset + count)
        else:
            old = self.file_data(file)
            if file.flags & O_APPEND:
                offset = len(old)
            self.files[file.path] = old[:offset].ljust(offset, b'\0') + data + old[offset + count :]
        if is_own:
            file.pos = offset + count
        return count, b''

    def m104(self, proc, thread, conn, request):
        """IO_STAT"""
        file = self.open_file(conn)
        if file.kind == 'shm':
            size = file.data.size
        elif file.kind in MODES:
            size = 0
        else:
            size = len(self.file_data(file))
        if file.path == '/proc':
            # Programs read the amount of free memory from the size of /proc.
            size = 300 << 20
        mode = MODES.get(file.kind, 0o100777)
        inode = zlib.crc32(file.path.encode()) | 1
        blocks = (size // 512, 512, (size + 511) // 512)
        stat = struct.pack('<QQ8I4IQ', inode, size, 1, 1, 0, 0, 0, 0, 0, mode, 1, 512, *blocks)
        return 0, stat

    def m105(self, proc, thread, conn, request):
        """IO_NOTIFY: nothing is ready, and no event will come"""
        return 0, pack32(0, 0)

    def m106(self, proc, thread, conn, request):
        """IO_DEVCTL"""
        file = self.open_file(conn)
        command, length = struct.unpack_from('<Ii', request, 4)
        if file.kind == 'py':
            return file.data.devctl(proc, thread, file, command, request[16:], length)
        is_terminal = file.kind in ('tty', 'null')
        if command == DCMD_GETMOUNTFLAGS and not is_terminal:
            return 0, pack32(0, 0, 4, 0, 0)
        if file.kind in ('file', 'dir', 'null'):
            if command == DCMD_GETFLAGS:
                access = max(0, (file.flags & 3) - 1)
                return 0, pack32(0, 0, 4, 0, file.flags & ~3 | access)
            if command == DCMD_SETFLAGS:
                # opendir() needs this one. Without it folders with content cannot be deleted.
                return 0, pack32(0, 0, 0, 0)
            if command == DCMD_STATVFS:
                return 0, pack32(0, 0, 168, 0) + struct.pack(
                    '<II6QI16sII84x',
                    1024,
                    1024,
                    1 << 20,
                    1 << 19,
                    1 << 19,
                    1 << 16,
                    1 << 15,
                    1 << 15,
                    1,
                    b'qnx6',
                    0,
                    510,
                )
        if not is_terminal:
            self.note(
                'DEVICE',
                '%s special request %#x on %s: not built' % (proc.name, command, file.path),
                once=('dc', proc.name, command, file.path),
            )
        return Err(ENOTTY)

    def m108(self, proc, thread, conn, request):
        """IO_PATHCONF"""
        return 1024, b''

    def m109(self, proc, thread, conn, request):
        """IO_LSEEK"""
        file = self.open_file(conn)
        whence = struct.unpack_from('<H', request, 4)[0]
        offset = struct.unpack_from('<q', request, 8)[0]
        if file.kind in ('tty', 'sem'):
            return Err(ESPIPE)
        if file.kind == 'shm':
            end = file.data.size
        elif file.kind == 'file':
            end = len(self.file_data(file))
        else:
            end = 0
        if whence == 0:
            file.pos = offset
        elif whence == 1:
            file.pos += offset
        else:
            file.pos = end + offset
        return 0, struct.pack('<Q', file.pos)

    def m110(self, proc, thread, conn, request):
        """IO_SPACE: ftruncate()"""
        file = self.open_file(conn)
        start, length = struct.unpack_from('<QQ', request, 8)
        size = start + length
        if file.kind == 'shm':
            blob = file.data
            blob.size = max(blob.size, size) if blob.users else size
            blob.ensure(blob.size)
        elif file.kind == 'file':
            self.files[file.path] = self.file_data(file)[:size].ljust(size, b'\0')
        return 0, struct.pack('<Q', size)

    def m10d(self, proc, thread, conn, request):
        """IO_OPENFD: a second handle on the same open file"""
        info = struct.unpack_from('<iiiii', request, 16) if len(request) >= 36 else (0,) * 5
        source = proc.conns.get(info[3]) or proc.conns.get(info[2])
        if not source or not source.file:
            text = '%s open on a handle: %s' % (proc.name, request[:48].hex())
            self.note('PROCESS MANAGER', text)
            return Err(EBADF)
        conn.file = source.file
        return DONE

    def m10e(self, proc, thread, conn, request):
        """IO_FDINFO: the path of an open file"""
        path = self.open_file(conn).path.encode() + b'\0'
        return len(path), b'\0' * 24 + path

    def m10f(self, proc, thread, conn, request):
        """IO_LOCK: locks are always free"""
        command = unpack32(request, 4) & 0xFFFF
        path = self.open_file(conn).path
        self.trace_line('      lock request %d of %s on %s' % (command, proc.name, path))
        lock = bytearray(request[16:48].ljust(32, b'\0'))
        if command not in (6, 7, 106, 107):
            # A question for the owner of a lock (14, 111): F_UNLCK, nobody holds it.
            lock[0:2] = b'\3\0'
        return 0, b'\0' * 12 + bytes(lock)

    def m115(self, proc, thread, conn, request):
        """IO_DUP"""
        _node, _src_node, _pid, _tid, _chid, _scoid, coid = struct.unpack_from(
            '<IIiiiii', request, 4
        )
        source = proc.conns.get(coid)
        if not source:
            return Err(EBADF)
        conn.file = source.file
        conn.target = source.target
        return DONE

    # IO_CHMOD, IO_CHOWN, IO_UTIME, IO_CLOSE, IO_SYNC
    m10a = m10b = m10c = m116 = m119 = accept
