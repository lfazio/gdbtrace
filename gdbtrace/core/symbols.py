"""Lecture directe de l'ELF/DWARF (pyelftools), sans passer par gdb.

Sert aux vues qui ont besoin de beaucoup de résolutions adresse → symbole/ligne
(profilage, couverture, trace) : interroger gdb pour chaque échantillon serait
trop lent.
"""
from __future__ import annotations

import bisect
import fnmatch
import os
from dataclasses import dataclass

from elftools.elf.elffile import ELFFile
from elftools.elf.sections import SymbolTableSection


@dataclass(frozen=True)
class Function:
    name: str
    start: int
    size: int

    @property
    def end(self) -> int:
        return self.start + self.size


@dataclass(frozen=True)
class LineEntry:
    address: int
    file: str
    line: int


@dataclass(frozen=True)
class Definition:
    """Lieu où un nom est défini (DWARF : DW_AT_decl_file / DW_AT_decl_line)."""
    name: str
    kind: str              # fonction, variable, type, struct, union, enum, énumérateur
    file: str
    line: int
    declaration: bool = False     # seulement déclaré (extern, prototype) : pas de définition vue


#: DIE du DWARF → genre de définition (au niveau de l'unité de compilation, plus les énumérateurs)
DEF_TAGS = {"DW_TAG_subprogram": "fonction", "DW_TAG_variable": "variable",
            "DW_TAG_typedef": "type", "DW_TAG_structure_type": "struct",
            "DW_TAG_union_type": "union", "DW_TAG_enumeration_type": "enum",
            "DW_TAG_enumerator": "énumérateur"}


class SymbolTable:
    """Symboles et lignes de l'ELF, et de ceux ajoutés (`extra` : [(chemin, décalage)], par
    exemple un bootloader : `Session.add_symbols`)."""

    def __init__(self, elf_path: str, extra=()):
        self.path = elf_path
        self.extra: list[tuple[str, int]] = list(extra)
        self.functions: list[Function] = []
        self.objects: dict[str, tuple[int, int]] = {}
        self.lines: list[LineEntry] = []
        #: symboles de correspondance ARM ($t code Thumb, $a code ARM, $d données), triés :
        #: les « literal pools » ($d) au milieu du code ne sont pas des instructions
        self.mapping: list[tuple[int, str]] = []
        #: sections chargées en lecture seule (adresse, contenu) : code et constantes
        self._const: list[tuple[int, bytes]] = []
        self._defs: dict[str, list[Definition]] | None = None
        self._load()
        self._func_starts = [f.start for f in self.functions]
        self._line_addrs = [e.address for e in self.lines]
        self._map_addrs = [a for a, _ in self.mapping]

    def is_data(self, addr: int) -> bool:
        """Vrai si `addr` est dans une zone de données ($d) : constantes, tables de saut."""
        i = bisect.bisect_right(self._map_addrs, addr) - 1
        return i >= 0 and self.mapping[i][1] == "d"

    def const_cstr(self, addr: int, maxlen: int = 32) -> str | None:
        """Chaîne C d'une section en lecture seule de l'ELF (constante en flash), sans lire la
        cible ; None si l'adresse n'y est pas."""
        for start, data in self._const:
            if start <= addr < start + len(data):
                i = addr - start
                return data[i:i + maxlen].split(b"\0", 1)[0].decode("latin-1")
        return None

    def _load(self) -> None:
        for path, offset in [(self.path, 0)] + self.extra:
            self._load_elf(path, offset)
        # à adresse égale, l'alias qui a une taille en dernier : c'est lui que trouve
        # function_at() (ex. __aeabi_uidiv, taille 0, alias de __udivsi3)
        self.functions.sort(key=lambda f: (f.start, f.size))
        self.mapping.sort()
        self.lines.sort(key=lambda e: e.address)

    def _load_elf(self, path: str, offset: int) -> None:
        with open(path, "rb") as fh:
            elf = ELFFile(fh)
            for sec in elf.iter_sections():
                flags = sec["sh_flags"]
                if sec["sh_type"] == "SHT_PROGBITS" and flags & 2 and not flags & 1:   # ALLOC, pas WRITE
                    self._const.append((sec["sh_addr"] + offset, sec.data()))
                if not isinstance(sec, SymbolTableSection):
                    continue
                for sym in sec.iter_symbols():
                    kind = sym["st_info"]["type"]
                    if not sym.name or sym["st_shndx"] == "SHN_UNDEF":
                        continue
                    value = sym["st_value"] + offset
                    if sym.name[:2] in ("$t", "$a", "$d") and (len(sym.name) == 2 or sym.name[2] == "."):
                        self.mapping.append((value, sym.name[1]))
                        continue
                    if kind == "STT_FUNC":
                        # bit 0 = Thumb sur ARM, ce n'est pas une partie de l'adresse
                        self.functions.append(Function(sym.name, value & ~1, sym["st_size"]))
                    elif kind == "STT_OBJECT" and sym.name not in self.objects:
                        self.objects[sym.name] = (value, sym["st_size"])
            if elf.has_dwarf_info():
                self._load_lines(elf, offset)

    @staticmethod
    def _cu_files(cu, lp) -> tuple[list[str], bool]:
        """Chemins des fichiers de la table de lignes d'une unité (index DWARF ≥ 5 : à partir de
        0 ; avant : à partir de 1), et vrai en DWARF 5."""
        comp_dir = cu.get_top_DIE().attributes.get("DW_AT_comp_dir")
        comp_dir = comp_dir.value.decode() if comp_dir else ""
        dirs = lp["include_directory"]
        v5 = lp.header.version >= 5
        out: list[str] = []
        for fe in lp["file_entry"]:
            name = fe.name.decode()
            d = fe.dir_index if v5 else fe.dir_index - 1
            if not os.path.isabs(name):
                base = dirs[d].decode() if 0 <= d < len(dirs) else ""
                if not os.path.isabs(base):
                    base = os.path.join(comp_dir, base)
                name = os.path.normpath(os.path.join(base, name))
            out.append(name)
        return out, v5

    def _load_lines(self, elf: ELFFile, offset: int = 0) -> None:
        dwarf = elf.get_dwarf_info()
        entries: dict[int, LineEntry] = {}
        for cu in dwarf.iter_CUs():
            lp = dwarf.line_program_for_CU(cu)
            if lp is None:
                continue
            files, v5 = self._cu_files(cu, lp)
            for ent in lp.get_entries():
                st = ent.state
                if st is None or st.end_sequence:
                    continue
                idx = st.file if v5 else st.file - 1
                if not 0 <= idx < len(files):
                    continue
                entries[st.address + offset] = LineEntry(st.address + offset, files[idx], st.line)
        self.lines.extend(entries.values())

    # ------------------------------------------------------------------ définitions
    def definitions(self) -> dict[str, list[Definition]]:
        """Index nom → définitions, tiré du DWARF de l'ELF et de ceux ajoutés (fonctions,
        variables globales et statiques de fichier, types, énumérateurs), calculé une fois.
        Sans gdb : utilisable cible en marche ou sans session. Peut prendre une seconde sur un
        gros programme : l'appeler hors du thread GUI la première fois (`definitions_ready`)."""
        if self._defs is None:
            found: dict[str, set[Definition]] = {}
            for path, _offset in [(self.path, 0)] + self.extra:
                try:
                    with open(path, "rb") as fh:
                        elf = ELFFile(fh)
                        if elf.has_dwarf_info():
                            self._load_definitions(elf, found)
                except (OSError, ValueError):
                    continue
            defs: dict[str, list[Definition]] = {}
            for name, items in found.items():
                real = [d for d in items if not d.declaration]
                defs[name] = sorted(real or items, key=lambda d: (d.file, d.line, d.kind))
            self._defs = defs
        return self._defs

    @property
    def definitions_ready(self) -> bool:
        return self._defs is not None

    def definition(self, name: str) -> list[Definition]:
        """Définitions de `name` (plusieurs : des `static` homonymes dans plusieurs fichiers) ;
        seulement des déclarations si aucune définition n'est vue ; [] s'il est inconnu."""
        return self.definitions().get(name.strip(), [])

    def _load_definitions(self, elf: ELFFile, found: dict[str, set[Definition]]) -> None:
        dwarf = elf.get_dwarf_info()
        for cu in dwarf.iter_CUs():
            lp = dwarf.line_program_for_CU(cu)
            if lp is None:
                continue
            files, v5 = self._cu_files(cu, lp)

            def add(die, parent=None) -> None:
                kind = DEF_TAGS.get(die.tag)
                attrs = die.attributes
                name, line, fidx = attrs.get("DW_AT_name"), attrs.get("DW_AT_decl_line"), \
                    attrs.get("DW_AT_decl_file")
                if parent is not None and (line is None or fidx is None):
                    # GCC ne place pas les énumérateurs : lieu de leur enum
                    line, fidx = parent.attributes.get("DW_AT_decl_line"), \
                        parent.attributes.get("DW_AT_decl_file")
                if kind is None or name is None or line is None or fidx is None:
                    return
                idx = fidx.value if v5 else fidx.value - 1
                if not 0 <= idx < len(files):
                    return
                decl = bool(attrs["DW_AT_declaration"].value) if "DW_AT_declaration" in attrs else False
                text = name.value.decode(errors="replace") if isinstance(name.value, bytes) \
                    else str(name.value)
                found.setdefault(text, set()).add(
                    Definition(text, kind, files[idx], line.value, decl))

            for die in cu.get_top_DIE().iter_children():
                add(die)
                if die.tag == "DW_TAG_enumeration_type":
                    for e in die.iter_children():
                        add(e, die)

    # ------------------------------------------------------------------ requêtes
    def function_at(self, addr: int) -> Function | None:
        i = bisect.bisect_right(self._func_starts, addr) - 1
        if i >= 0:
            f = self.functions[i]
            if f.start <= addr < max(f.end, f.start + 1):
                return f
        return None

    def line_at(self, addr: int) -> LineEntry | None:
        i = bisect.bisect_right(self._line_addrs, addr) - 1
        return self.lines[i] if i >= 0 else None

    def function(self, name: str) -> Function | None:
        return next((f for f in self.functions if f.name == name), None)

    def source_files(self) -> list[str]:
        return sorted({e.file for e in self.lines})

    def addresses_for_line(self, file: str, line: int) -> list[int]:
        return [e.address for e in self.lines if e.file == file and e.line == line]


def symbol_rows(sym, pattern: str = "", kind: str = "tout") -> list[dict]:
    """Lignes du navigateur : [{nom, genre, adresse, taille, fichier, ligne}], triées par nom.
    `pattern` : sous-chaîne, ou motif avec * et ? ; sans casse. `kind` : tout, fonctions,
    variables."""
    if sym is None:
        return []
    pat = pattern.strip().lower()
    glob = any(c in pat for c in "*?[")

    def match(name: str) -> bool:
        n = name.lower()
        return not pat or (fnmatch.fnmatchcase(n, pat) if glob else pat in n)
    rows: list[dict] = []
    if kind in ("tout", "fonctions"):
        seen: set[str] = set()
        for f in sym.functions:
            if f.name in seen or not match(f.name):
                continue
            seen.add(f.name)
            line = sym.line_at(f.start)
            rows.append({"nom": f.name, "genre": "fonction", "adresse": f.start, "taille": f.size,
                         "fichier": line.file if line else None, "ligne": line.line if line else None})
    if kind in ("tout", "variables"):
        for name, (addr, size) in sym.objects.items():
            if match(name):
                rows.append({"nom": name, "genre": "variable", "adresse": addr, "taille": size,
                             "fichier": None, "ligne": None})
    rows.sort(key=lambda r: (r["nom"].lower(), r["adresse"]))
    return rows
