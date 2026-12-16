"""Coloration syntaxique de la vue Source (C, assembleur), sans Tk.

`ranges(path, lignes)` rend, par tag, les plages à colorer : `{tag: [(ligne, col0, col1)…]}`
(lignes à partir de 1, colonnes en caractères, `col1` exclue). La vue pose chaque tag en un
seul appel Tk (`tag_add` reçoit toutes les plages) : un appel par jeton attendrait, à chaque
fois, le GIL tenu par les fils de trace.
"""
from __future__ import annotations

import os
import re

#: tags, du plus au moins prioritaire à l'affichage (créés dans cet ordre par la vue)
TAGS = ("syn_comment", "syn_string", "syn_preproc", "syn_keyword", "syn_type", "syn_number")

C_KEYWORDS = frozenset("""
    auto break case const continue default do else enum extern for goto if inline register
    restrict return sizeof static struct switch typedef union volatile while _Alignas _Alignof
    _Atomic _Generic _Noreturn _Static_assert _Thread_local asm __asm __asm__ __attribute__
    __volatile__ __inline __inline__ __restrict __extension__ __typeof__ typeof alignas alignof
    static_assert thread_local noreturn
    class namespace template typename public private protected virtual override final new
    delete this throw try catch using operator friend explicit mutable constexpr nullptr
    true false NULL
""".split())

C_TYPES = frozenset("""
    void char short int long float double signed unsigned bool _Bool _Complex wchar_t
    char16_t char32_t
""".split())

_C_TOKEN = re.compile(r"""
    (?P<line>//.*)
  | (?P<block>/\*)
  | (?P<string>"(?:\\.|[^"\\])*"?)
  | (?P<char>'(?:\\.|[^'\\])*'?)
  | (?P<number>(?<![\w.])(?:0[xX][0-9a-fA-F']+|0[bB][01']+|\d[\d']*(?:\.\d*)?(?:[eE][+-]?\d+)?
                |\.\d+(?:[eE][+-]?\d+)?)[uUlLfF]*(?!\w))
  | (?P<ident>[A-Za-z_]\w*)
""", re.X)

_PREPROC = re.compile(r"\s*(#\s*[A-Za-z_]*)")
_INCLUDE_FILE = re.compile(r"\s*(<[^>]*>)")

_ASM_DIRECTIVE = re.compile(r"\.[A-Za-z_][\w.]*")
_ASM_LABEL = re.compile(r"\s*([A-Za-z_.$][\w.$]*|\d+):")
_ASM_TOKEN = re.compile(r"""
    (?P<line>//.*|@.*|;.*|\#(?=\s|$).*)
  | (?P<block>/\*)
  | (?P<string>"(?:\\.|[^"\\])*"?)
  | (?P<number>\#?-?(?<![\w.])(?:0[xX][0-9a-fA-F]+|0[bB][01]+|\d+)(?!\w))
  | (?P<directive>\.[A-Za-z_][\w.]*)
  | (?P<ident>[A-Za-z_$][\w.$]*)
""", re.X)
_CPP_DIRECTIVES = frozenset("include define undef if ifdef ifndef elif else endif error "
                            "warning pragma line".split())

_C_EXT = frozenset(".c .h .cc .cpp .cxx .hpp .hh .hxx .inc .ino".split())
_ASM_EXT = frozenset(".s .S .asm .sx".split())


def language(path: str | None) -> str | None:
    """« c », « asm », ou None (pas de coloration), d'après l'extension."""
    if not path:
        return None
    ext = os.path.splitext(path)[1]
    if ext in _ASM_EXT or ext.lower() in (".asm", ".sx"):
        return "asm"
    if ext.lower() in _C_EXT:
        return "c"
    return None


def ranges(path: str | None, lines: list[str]) -> dict[str, list[tuple[int, int, int]]]:
    """Plages à colorer de `lines` (contenu de `path`), selon le langage de `path`."""
    lang = language(path)
    if lang == "c":
        return c_ranges(lines)
    if lang == "asm":
        return asm_ranges(lines)
    return {}


def _is_type(name: str) -> bool:
    return name in C_TYPES or (name.endswith("_t") and len(name) > 2)


def _block_end(text: str, start: int) -> int:
    """Fin (exclue) d'un commentaire /* */ commencé avant `start`, ou -1 s'il continue."""
    end = text.find("*/", start)
    return -1 if end < 0 else end + 2


def c_ranges(lines: list[str]) -> dict[str, list[tuple[int, int, int]]]:
    """C (et C++ courant) : commentaires, chaînes et caractères, directives du préprocesseur,
    mots-clés, types (de base et `…_t`), nombres."""
    out: dict[str, list[tuple[int, int, int]]] = {t: [] for t in TAGS}
    add = {t: out[t].append for t in TAGS}
    in_block = False
    for ln, text in enumerate(lines, 1):
        i = 0
        if in_block:
            end = _block_end(text, 0)
            if end < 0:
                if text:
                    add["syn_comment"]((ln, 0, len(text)))
                continue
            add["syn_comment"]((ln, 0, end))
            i, in_block = end, False
        if i == 0:
            m = _PREPROC.match(text)
            if m and m.group(1).startswith("#"):
                add["syn_preproc"]((ln, m.start(1), m.end(1)))
                i = m.end(1)
                if m.group(1).replace(" ", "").replace("\t", "") in ("#include", "#import"):
                    f = _INCLUDE_FILE.match(text, i)
                    if f:
                        add["syn_string"]((ln, f.start(1), f.end(1)))
                        i = f.end(1)
        while True:
            m = _C_TOKEN.search(text, i)
            if m is None:
                break
            kind = m.lastgroup
            if kind == "line":
                add["syn_comment"]((ln, m.start(), len(text)))
                break
            if kind == "block":
                end = _block_end(text, m.end())
                if end < 0:
                    add["syn_comment"]((ln, m.start(), len(text)))
                    in_block = True
                    break
                add["syn_comment"]((ln, m.start(), end))
                i = end
                continue
            if kind in ("string", "char"):
                add["syn_string"]((ln, m.start(), m.end()))
            elif kind == "number":
                add["syn_number"]((ln, m.start(), m.end()))
            else:
                name = m.group()
                if name in C_KEYWORDS:
                    add["syn_keyword"]((ln, m.start(), m.end()))
                elif _is_type(name):
                    add["syn_type"]((ln, m.start(), m.end()))
            i = max(m.end(), i + 1)
    return {t: r for t, r in out.items() if r}


def asm_ranges(lines: list[str]) -> dict[str, list[tuple[int, int, int]]]:
    """Assembleur GNU (ARM, RISC-V ; `.S` passé au préprocesseur) : commentaires (`@`, `//`,
    `;`, `#` suivi d'un blanc, `/* */`), directives du préprocesseur et de l'assembleur,
    étiquettes, mnémoniques, nombres (`#4`, `0x20`)."""
    out: dict[str, list[tuple[int, int, int]]] = {t: [] for t in TAGS}
    add = {t: out[t].append for t in TAGS}
    in_block = False
    for ln, text in enumerate(lines, 1):
        i = 0
        if in_block:
            end = _block_end(text, 0)
            if end < 0:
                if text:
                    add["syn_comment"]((ln, 0, len(text)))
                continue
            add["syn_comment"]((ln, 0, end))
            i, in_block = end, False
        if i == 0:
            m = _PREPROC.match(text)
            if m and m.group(1).lstrip("#").strip() in _CPP_DIRECTIVES:
                add["syn_preproc"]((ln, m.start(1), m.end(1)))
                i = m.end(1)
            else:
                lab = _ASM_LABEL.match(text)
                if lab:
                    add["syn_type"]((ln, lab.start(1), lab.end(1)))
                    i = lab.end()
        first = True                       # premier mot de l'instruction : le mnémonique
        while True:
            m = _ASM_TOKEN.search(text, i)
            if m is None:
                break
            kind = m.lastgroup
            if kind == "line":
                add["syn_comment"]((ln, m.start(), len(text)))
                break
            if kind == "block":
                end = _block_end(text, m.end())
                if end < 0:
                    add["syn_comment"]((ln, m.start(), len(text)))
                    in_block = True
                    break
                add["syn_comment"]((ln, m.start(), end))
                i = end
                continue
            if kind == "string":
                add["syn_string"]((ln, m.start(), m.end()))
            elif kind == "number":
                add["syn_number"]((ln, m.start(), m.end()))
            elif kind == "directive":
                add["syn_preproc"]((ln, m.start(), m.end()))
            elif first:
                add["syn_keyword"]((ln, m.start(), m.end()))
            if kind in ("directive", "ident"):
                first = False
            i = max(m.end(), i + 1)
    return {t: r for t, r in out.items() if r}
