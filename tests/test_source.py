"""Vue Source enrichie (jalon 34) : coloration, recherche, aller à la ligne, navigation,
définitions, valeur au survol, menu contextuel, annotations par ligne."""
import os
import pathlib

import pytest

from gdbtrace.gui import highlight

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAIN_C = str(ROOT / "examples" / "firmware" / "main.c")

needs_display = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="pas de DISPLAY")


def spans(lines, ranges):
    """{tag: [texte de chaque plage]}"""
    return {tag: [lines[ln - 1][a:b] for ln, a, b in r] for tag, r in ranges.items()}


def line_of(path, needle):
    """Numéro (à partir de 1) de la première ligne de `path` qui contient `needle`."""
    with open(path, encoding="utf-8") as fh:
        for i, text in enumerate(fh, 1):
            if needle in text:
                return i
    raise AssertionError(f"{needle!r} absent de {path}")


# ====================================================================== coloration
def test_highlight_c():
    lines = ['#include <stdio.h>',
             '#  define N 0x1F',
             'int interval = 3; /* bloc',
             '   suite */ static const char *s = "a // b"; // fin',
             "char c = '\\''; uint32_t x = 1.5e3f + .5 + 10u;",
             'if (interval) return sizeof(TickType_t);']
    s = spans(lines, highlight.c_ranges(lines))
    assert s["syn_preproc"] == ["#include", "#  define"]
    assert s["syn_string"] == ["<stdio.h>", '"a // b"', "'\\''"]
    assert s["syn_comment"] == ["/* bloc", "   suite */", "// fin"]
    # mot-clé ≠ identifiant qui le contient ; `…_t` est un type
    assert s["syn_keyword"] == ["static", "const", "if", "return", "sizeof"]
    assert s["syn_type"] == ["int", "char", "char", "uint32_t", "TickType_t"]
    assert s["syn_number"] == ["0x1F", "3", "1.5e3f", ".5", "10u"]
    assert highlight.language("x.c") == "c" and highlight.language("y.H") == "c"
    assert highlight.language("start.S") == "asm" and highlight.language("notes.txt") is None
    assert highlight.ranges("notes.txt", lines) == {}


def test_highlight_asm():
    lines = ['    .syntax unified',
             '_start:  @ entrée',
             '    ldr r0, =0x20000000   // pile',
             '    movs r1, #4 ; suite',
             '#include "x.h"',
             '    li a0, 10    # RISC-V',
             '/* bloc */ b _start']
    s = spans(lines, highlight.asm_ranges(lines))
    assert s["syn_preproc"] == [".syntax", "#include"]
    assert s["syn_type"] == ["_start"]                  # étiquette
    assert s["syn_keyword"] == ["ldr", "movs", "li", "b"]
    assert s["syn_comment"] == ["@ entrée", "// pile", "; suite", "# RISC-V", "/* bloc */"]
    assert s["syn_number"] == ["0x20000000", "#4", "10"]


def test_highlight_is_fast():
    """Le noyau FreeRTOS (près de 9 000 lignes) se colore en bien moins d'une seconde."""
    import time
    path = ROOT / "examples" / "freertos" / "FreeRTOS-Kernel" / "tasks.c"
    if not path.exists():
        pytest.skip("noyau FreeRTOS absent")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    t0 = time.perf_counter()
    r = highlight.ranges(str(path), lines)
    assert time.perf_counter() - t0 < 1.0 and len(r["syn_comment"]) > 1000


# ====================================================================== vue Source, sans cible
@pytest.fixture
def app(tmp_path):
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_theme import close_app

    from gdbtrace.gui.app import App
    a = App(layout_file=str(tmp_path / "layout.json"))
    a.errors = []
    a.report_error = a.errors.append
    yield a
    close_app(a)


@needs_display
def test_source_colors_find_and_goto(app):
    """Coloration posée aux bonnes colonnes (après la marge), ligne à breakpoint teintée sans
    perdre ses couleurs, Ctrl+F (occurrences, suivante, précédente, Échap), Ctrl+G."""
    from test_ihm import drive

    from gdbtrace.views.code import GUTTER
    v = app.source_view()
    v.show_file(MAIN_C)
    app.root.update()
    t = v.text
    inc = line_of(MAIN_C, "#include")
    assert "syn_preproc" in t.tag_names(f"{inc}.{GUTTER}")
    assert "syn_preproc" not in t.tag_names(f"{inc}.0")      # la marge n'est pas colorée
    first = t.tag_ranges("syn_keyword")
    assert first and t.get(first[0], first[1]) in highlight.C_KEYWORDS

    # recherche : la barre apparaît, toutes les occurrences marquées, parcours circulaire
    app.edit_find()
    app.root.update()
    assert v.findbar.winfo_ismapped()
    v.find_var.set("fib")
    hits = [i for i, text in enumerate(v.lines, 1) for _ in range(text.count("fib"))]
    assert v.find_info.cget("text") == f"{len(hits)} occurrence(s)"
    assert len(t.tag_ranges("hit")) // 2 == len(hits)
    ln, col = v.find_next(1)
    assert ln == hits[0] and v.find_info.cget("text") == f"1 / {len(hits)}"
    assert v.lines[ln - 1][col:col + 3] == "fib" and v.cursor_line == ln
    assert v.find_next(-1)[0] == hits[-1]                    # avant la première : la dernière
    v.find_case.set(True)
    v.find_var.set("FIB")
    assert v.find_info.cget("text") == "aucune occurrence" and not t.tag_ranges("hit")
    v.find_entry.focus_force()
    app.root.update()
    v.find_entry.event_generate("<Escape>")
    app.root.update()
    assert not v.findbar.winfo_ismapped()

    # aller à la ligne, dans le fichier ouvert puis par « fichier:ligne »
    def answer(text):
        def act(d):
            d.var.set(text)
            d.ok()
        return act
    drive(app.root, answer("12"))
    app.edit_goto_line()
    assert v.cursor_line == 12 and t.tag_ranges("cursor")
    drive(app.root, answer("main.c:20"))
    app.edit_goto_line()
    assert v.cursor_line == 20
    drive(app.root, answer("inconnu.c:3"))
    app.edit_goto_line()
    assert "inconnu.c" in app.status.get() and v.cursor_line == 20


@needs_display
def test_edit_commands_follow_the_focus(app):
    """Ctrl+F agit sur la vue qui a le focus si elle sait chercher (Trace), sinon sur la Source ;
    les commandes Édition sont au registre, avec leur raccourci au menu."""
    from gdbtrace.views.trace import TraceView
    assert app.commands.key("edit.find") == "Ctrl+F" and app.commands.key("edit.goto_line") == "Ctrl+G"
    labels = [app.edit_menu.entrycget(i, "label") for i in range(app.edit_menu.index("end") + 1)]
    assert labels == ["Chercher…", "Aller à la ligne…"]
    assert app.edit_menu.entrycget(0, "accelerator") == "Ctrl+F"
    tv = app.views.show(TraceView, "code")
    tv.listing.focus_force()
    app.root.update()
    assert app.focused_view() is tv
    app.commands.run("edit.find")
    app.root.update()
    assert app.root.focus_get() is tv.find_entry
    tv.find_entry.event_generate("<Control-f>")     # déjà dans la vue Trace : reste dans la Trace
    app.root.update()
    assert app.root.focus_get() is tv.find_entry
    app.root.focus_force()
    app.root.update()
    app.commands.run("edit.find")
    app.root.update()
    assert app.source_view().findbar.winfo_ismapped()
