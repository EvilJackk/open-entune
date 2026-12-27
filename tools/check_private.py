#!/usr/bin/env python3
"""Looks for things that must not be in this repo: private data, files that belong to Toyota or its
suppliers, held-back details.

  python tools/check_private.py                 all tracked and new files and the whole git history
  python tools/check_private.py --words FILE    use another list of private words
  python tools/check_private.py --show          print the found text, too (off, as logs get shared)

The general rules are in this file. The private words are not: they come from a file outside the
repo, by default private_words.txt in the folder above it. One entry per line:

  label | text              found exactly as it is, also in the case of the characters
  label | re:pattern        a Python regular expression

Without that file only the general rules run, which is what happens in CI.
Exit code 0: nothing found.
"""

import argparse
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_SIZE = 1_000_000  # nothing in this repo has a reason to be larger

# General rules for text: label, pattern
TEXT_RULES = [
    (
        'Windows user folder',
        r'(?i)[a-z]:[\\/]+users[\\/]+(?!<|name\b|you\b|public\b|\[)[^\\/\s"\'<>|]+',
    ),
    ('Unix home folder', r'(?<![\w/])/(?:home|Users)/(?!<|name\b|you\b)[a-z][\w.-]+/'),
    (
        'mail address',
        r'(?<![\w.+-])(?!git@)[\w.+-]+@(?!users\.noreply\.github\.com|anthropic\.com\b|\d)'
        r'[\w-]+(?:\.[\w-]+)*\.[a-zA-Z]{2,}\b',
    ),
    ('private key', r'-----BEGIN [A-Z ]*PRIVATE KEY'),
    (
        'token',
        r'\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}'
        r'|AKIA[0-9A-Z]{16}|xox[baprs]-[\w-]{10,})',
    ),
    ('password', r'(?i)\b(?:password|passwd|pwd)\s*[:=]\s*["\'][^"\']{3,}["\']'),
    ('password hash', r'\$(?:1|2[aby]|5|6)\$[./\w]{4,}'),
    ('SSH key', r'\bssh-(?:rsa|dss|ed25519) AAAA'),
    (
        'MAC or Bluetooth address',
        r'(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])',
    ),
    (
        'phone number',
        r'(?<![\w.+-])(?:\+?1[ .-])?(?:\(\d{3}\) ?|\d{3}[.-])\d{3}[.-]\d{4}(?![\w.-])',
    ),
    ('position', r'(?<![\w.])-?\d{1,2}\.\d{5,}\s*,\s*-?\d{1,3}\.\d{5,}'),
    ('long hex dump', r'(?:\b[0-9A-Fa-f]{2}[ ,]+){48,}'),
    ('long hex string', r'(?<![0-9A-Fa-f])[0-9A-Fa-f]{200,}'),
    ('long base64 string', r'(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{400,}={0,2}'),
]
TEXT_RULES = [(label, re.compile(pattern)) for label, pattern in TEXT_RULES]
VIN = re.compile(
    r'(?<![A-Za-z0-9])(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-Z])'
    r'[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])'
)

# Files that do not belong here, by their first bytes and by their names
FILE_STARTS = [
    (b'\x7fELF', 'ELF program'),
    (b'MZ', 'Windows program'),
    (b'PK\x03\x04', 'ZIP'),
    (b'\x1f\x8b', 'gzip'),
    (b'\xeb\x7e\xff\x00', 'QNX boot image'),
    (b'imagefs', 'QNX image'),
    (b'\x00\x01\x00\x00\x00', 'TrueType font'),
    (b'OTTO', 'OpenType font'),
    (b'SQLite format 3', 'database'),
    (b'%PDF', 'PDF'),
    (b'ujbc', 'compiled app'),
    (b'RIFF', 'sound or video'),
    (b'\xff\xd8\xff', 'JPEG photo'),
]
FILE_NAMES = re.compile(
    r'(?i)\.(kwi|ifs|prt|img|exe|dll|so|bin|ttf|otf|ujbc|pkl|pyc|log|o|elf|db|sqlite'
    r'|jpe?g|heic|mp4|mov)$'
    r'|(^|/)(entune\.ini|private_words\.txt|id_rsa|\.env)$'
)
PNG = b'\x89PNG\r\n\x1a\n'
GIF = b'GIF8'


def is_vin(text):
    """Tests the check digit. Without it every long name in capitals would be a hit."""
    values = dict(
        zip(
            'ABCDEFGHJKLMNPRSTUVWXYZ',
            [1, 2, 3, 4, 5, 6, 7, 8, 1, 2, 3, 4, 5, 7, 9, 2, 3, 4, 5, 6, 7, 8, 9],
        )
    )
    weights = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]
    total = sum((int(c) if c.isdigit() else values[c]) * weight for c, weight in zip(text, weights))
    rest = total % 11
    return text[8] == ('X' if rest == 10 else str(rest))


def read_words(path):
    """Returns the private words as rules: (label, pattern)."""
    rules = []
    with open(path, encoding='utf-8') as f:
        for number, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            label, _, text = line.partition('|')
            text = text.strip()
            if not text:
                sys.exit('line %d of the word list has no "label | text"' % number)
            pattern = text[3:] if text.startswith('re:') else re.escape(text)
            rules.append((label.strip(), re.compile(pattern)))
    return rules


def picture_problems(data):
    """Finds text and camera data inside PNG and GIF files."""
    if data.startswith(PNG):
        position = len(PNG)
        while position + 8 <= len(data):
            size = int.from_bytes(data[position : position + 4], 'big')
            kind = data[position + 4 : position + 8]
            if kind in (b'tEXt', b'iTXt', b'zTXt', b'eXIf', b'tIME'):
                yield 'picture carries %s data' % kind.decode()
            position += 12 + size
        if position != len(data):
            yield 'picture has %d extra bytes at the end' % (len(data) - position)
    elif re.search(rb'\x21\xfe[\x01-\xff][ -~]{8,}', data):
        yield 'picture carries a comment'


def search_text(where, text, rules):
    for label, pattern in rules:
        for match in pattern.finditer(text):
            line = text.count('\n', 0, match.start()) + 1
            yield '%s:%d' % (where, line), label, match[0]


def search(where, name, data, words):
    """Yields (place, label, found text) for everything in one file or commit message."""
    if name and FILE_NAMES.search(name):
        yield where, 'file name that does not belong here', name
    if len(data) > MAX_SIZE:
        yield where, 'file over %d bytes' % MAX_SIZE, str(len(data))
    for start, label in FILE_STARTS:
        if data.startswith(start):
            yield where, label, ''

    if data.startswith((PNG, GIF)):
        for problem in picture_problems(data):
            yield where, problem, ''
        # Only the readable parts, and only the private words: the general rules would find
        # something in any compressed data.
        text = '\n'.join(part.decode('latin-1') for part in re.findall(rb'[ -~]{8,}', data))
        yield from search_text(where, text, words)
    else:
        if b'\0' in data[:8000]:
            yield where, 'binary file', ''
        text = data.decode('utf-8', 'replace')
        for place, label, found in search_text(where, text, [('vehicle number', VIN)]):
            if is_vin(found):
                yield place, label, found
        yield from search_text(where, text, TEXT_RULES + words)

    if name:
        for label, pattern in words:
            match = pattern.search(name)
            if match:
                yield where, label + ' (in the file name)', match[0]


def git(*arguments):
    command = ['git', '-C', REPO, *arguments]
    return subprocess.run(command, capture_output=True, check=True).stdout


def search_files(words):
    """Searches the files as they are now: tracked ones and new ones that are not ignored."""
    listed = git('ls-files', '-z', '--cached', '--others', '--exclude-standard').decode()
    findings = []
    count = total = 0
    for name in sorted(set(listed.split('\0')) - {''}):
        path = os.path.join(REPO, name)
        if not os.path.isfile(path):
            continue
        with open(path, 'rb') as f:
            data = f.read()
        count += 1
        total += len(data)
        findings += search(name, name, data, words)
    print('files now:     %d, %.1f MB' % (count, total / 1e6))
    return findings


def search_history(words):
    """Searches everything that any commit, branch, tag or stash ever held, and loose objects."""
    names = {}
    for line in (
        git('rev-list', '--all', '--reflog', '--objects').decode('utf-8', 'replace').splitlines()
    ):
        sha, _, name = line.partition(' ')
        names.setdefault(sha, name)
    findings = []
    count = {'blob': 0, 'commit': 0, 'tag': 0, 'tree': 0}
    for line in git('cat-file', '--batch-all-objects', '--batch-check').decode().splitlines():
        sha, kind, _ = line.split()
        count[kind] += 1
        if kind == 'tree':
            continue  # file names come with the blobs
        name = names.get(sha, '')
        where = '%s %s %s' % (kind, sha[:10], name)
        data = git('cat-file', kind, sha)
        findings += search(where, name if kind == 'blob' else '', data, words)
    print('history:       %(commit)d commits, %(blob)d file versions, %(tag)d tags' % count)
    if count['commit']:
        people = git('log', '--all', '--format=%an <%ae>%n%cn <%ce>').decode().split('\n')
        print('authors:       ' + ', '.join(sorted(set(people) - {''})))
    else:
        print('authors:       no commit yet')
    return findings


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    default_words = os.path.join(os.path.dirname(REPO), 'private_words.txt')
    parser.add_argument('--words', default=os.environ.get('ENTUNE_PRIVATE_WORDS') or default_words)
    parser.add_argument('--show', action='store_true')
    options = parser.parse_args()

    words = read_words(options.words) if os.path.isfile(options.words) else []
    if words:
        print('private words: %d entries' % len(words))
    else:
        print('private words: NO LIST FOUND, only the general rules run')
    findings = search_files(words) + search_history(words)

    for where, label, text in findings:
        shown = '   ' + repr(text[:80]) if options.show else ''
        print('  FOUND  %-32s %s%s' % (label, where, shown))
    print('result:        ' + ('%d findings' % len(findings) if findings else 'nothing found'))
    return 1 if findings else 0


if __name__ == '__main__':
    sys.exit(main())
