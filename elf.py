"""Reads what is needed from the head unit's ELF files (32-bit ARM programs and libraries).

elf = Elf('libc.so.3')
elf.b          the whole file
elf.ph         the program headers, a list of Segment
elf.exports()  name -> (address, size, info) of every function and variable it offers
"""

import struct
from collections import namedtuple

PT_LOAD, PT_DYNAMIC = 1, 2
DT_NULL, DT_NEEDED, DT_PLTRELSZ, DT_HASH, DT_STRTAB, DT_SYMTAB = 0, 1, 2, 4, 5, 6
DT_REL, DT_RELSZ, DT_JMPREL = 17, 18, 23

Segment = namedtuple('Segment', 'type offset vaddr paddr file_size mem_size flags align')
Symbol = namedtuple('Symbol', 'name value size info section')
Relocation = namedtuple('Relocation', 'offset type symbol')


class Elf:
    def __init__(self, path):
        with open(path, 'rb') as file:
            self.b = file.read()
        header = struct.unpack_from('<16sHHIIIIIHHHHHH', self.b)
        self.entry, ph_offset, ph_size, ph_count = header[4], header[5], header[9], header[10]
        self.ph = [
            Segment._make(struct.unpack_from('<8I', self.b, ph_offset + i * ph_size))
            for i in range(ph_count)
        ]
        self.dyn = self._dynamic_section()
        self.needed = []
        self.syms = []
        self.rels = []
        tags = dict(self.dyn)
        if DT_STRTAB in tags:
            strings = self.off(tags[DT_STRTAB])
            self.needed = [self._string(strings + v) for tag, v in self.dyn if tag == DT_NEEDED]
            self._read_symbols(tags, strings)
            self._read_relocations(tags)

    def _dynamic_section(self):
        """The list of (tag, value) that tells the loader where everything is."""
        entries = []
        for segment in self.ph:
            if segment.type != PT_DYNAMIC:
                continue
            for i in range(0, segment.file_size, 8):
                tag, value = struct.unpack_from('<II', self.b, segment.offset + i)
                if tag == DT_NULL:
                    break
                entries.append((tag, value))
        return entries

    def _read_symbols(self, tags, strings):
        table = self.off(tags[DT_SYMTAB])
        # The hash table's second word is the number of symbols
        count = struct.unpack_from('<I', self.b, self.off(tags[DT_HASH]) + 4)[0]
        for i in range(count):
            name, value, size, info, _, section = struct.unpack_from(
                '<IIIBBH', self.b, table + 16 * i
            )
            self.syms.append(Symbol(self._string(strings + name), value, size, info, section))

    def _read_relocations(self, tags):
        for table_tag, size_tag in ((DT_REL, DT_RELSZ), (DT_JMPREL, DT_PLTRELSZ)):
            if table_tag not in tags:
                continue
            table = self.off(tags[table_tag])
            for i in range(0, tags[size_tag], 8):
                offset, info = struct.unpack_from('<II', self.b, table + i)
                self.rels.append(Relocation(offset, info & 0xFF, info >> 8))

    def _string(self, offset):
        return self.b[offset : self.b.find(b'\0', offset)].decode('latin1')

    def off(self, vaddr):
        """The position in the file of an address in memory, None if the file does not hold it."""
        for segment in self.ph:
            if segment.type == PT_LOAD and 0 <= vaddr - segment.vaddr < segment.file_size:
                return segment.offset + vaddr - segment.vaddr

    def exports(self):
        return {s.name: (s.value, s.size, s.info) for s in self.syms if s.section and s.name}
