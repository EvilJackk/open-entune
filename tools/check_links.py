#!/usr/bin/env python3
"""Checks the links in all .md files: every linked file, picture and #heading must exist.

  python tools/check_links.py [--list]     --list also prints the links to other sites (not opened)

Needs only Python.
"""

import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGES = os.path.join(REPO, 'docs', 'images')
SKIP = {'.git', 'out', 'runs', 'logs', 'node_modules', '__pycache__', 'my_app'}

CODE_BLOCK = re.compile(r'(?ms)^(```|~~~).*?^\1\s*$')
INLINE_CODE = re.compile(r'`[^`\n]*`')
HEADING = re.compile(r'(?m)^#{1,6}\s+(.+?)\s*#*$')
# [text](target "title"), where the text may hold a picture, and src="target" or href="target"
LINK = re.compile(
    r'(!?)\[(?:[^\[\]]|\[[^\]]*\]\([^)]*\))*\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)'
    r'|(?:src|href)="([^"]+)"'
)
DESCRIPTION = re.compile(r'(?i)alt="[^"]+"|!\[[^\]]+\]')


def slug(title):
    """The name GitHub gives a heading."""
    text = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', title)
    text = re.sub(r'<[^>]+>', '', text).replace('`', '').replace('*', '').strip().lower()
    return re.sub(r'[^\w\- ]', '', text).replace(' ', '-')


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def without_code(text):
    """Removes code, but keeps the line numbers."""
    text = CODE_BLOCK.sub(lambda match: '\n' * match[0].count('\n'), text)
    return INLINE_CODE.sub('', text)


def anchors(path):
    """All names in a document that a link can go to."""
    text = CODE_BLOCK.sub('', read(path))
    names = set(re.findall(r'(?:id|name)="([^"]+)"', text))
    seen = {}
    for match in HEADING.finditer(text):
        name = slug(match[1])
        count = seen.get(name, 0)
        seen[name] = count + 1
        names.add('%s-%d' % (name, count) if count else name)
    return names


def has_description(text, match):
    """Looks for the alt text of a picture, also in the rest of its HTML tag."""
    before = text[max(0, match.start() - 300) : match.start()].rsplit('<', 1)[-1]
    after = text[match.end() : match.end() + 1500].split('>')[0]
    return DESCRIPTION.search(match[0] + after + before)


def find_documents():
    documents = []
    for folder, subfolders, files in os.walk(REPO):
        subfolders[:] = [name for name in subfolders if name not in SKIP]
        documents += [os.path.join(folder, name) for name in files if name.endswith('.md')]
    return sorted(documents)


def main():
    documents = find_documents()
    problems = []
    links = pictures = 0
    outside = set()
    used = set()
    for document in documents:
        text = without_code(read(document))
        name = os.path.relpath(document, REPO).replace(os.sep, '/')
        for match in LINK.finditer(text):
            target = match[2] or match[3]
            if re.match(r'[a-z]+:', target):
                outside.add(target)
                continue
            where = '%s:%d' % (name, text.count('\n', 0, match.start()) + 1)
            is_picture = match[1] == '!' or match[0].startswith('src')
            links += 1
            pictures += is_picture
            path, _, heading = target.partition('#')
            full = document
            if path:
                full = os.path.normpath(os.path.join(os.path.dirname(document), path))
            if not os.path.exists(full):
                problems.append('%s  missing: %s' % (where, target))
                continue
            used.add(full)
            if is_picture and not has_description(text, match):
                problems.append('%s  picture without a description: %s' % (where, target))
            if heading and full.endswith('.md') and heading not in anchors(full):
                problems.append('%s  no such heading: %s' % (where, target))
    if os.path.isdir(IMAGES):
        for name in sorted(os.listdir(IMAGES)):
            if os.path.join(IMAGES, name) not in used:
                problems.append('docs/images/%s  is not used in any document' % name)

    print(
        '%d documents, %d links inside the repo (%d pictures), %d links to the outside'
        % (len(documents), links, pictures, len(outside))
    )
    if '--list' in sys.argv:
        for target in sorted(outside):
            print('  ' + target)
    for problem in problems:
        print('  BAD  ' + problem)
    print('result: ' + ('%d problems' % len(problems) if problems else 'all fine'))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
