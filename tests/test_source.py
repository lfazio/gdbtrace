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


# ====================================================================== définitions, historique
def test_definitions_index(elf):
    """Index DWARF des définitions : fonctions (dont `static`), globales, types, énumérateurs,
    aux lignes du source ; un nom à deux sens (enum mode / variable mode) rend les deux."""
    from gdbtrace.core.symbols import SymbolTable
    syms = SymbolTable(elf)
    assert not syms.definitions_ready
    syms.definitions()
    assert syms.definitions_ready

    def where(name, kind):
        d = [d for d in syms.definition(name) if d.kind == kind]
        assert len(d) == 1, (name, kind, syms.definition(name))
        return os.path.basename(d[0].file), d[0].line
    assert where("fib", "fonction") == ("main.c", line_of(MAIN_C, "uint32_t fib("))
    assert where("update_sensor", "fonction") == ("main.c", line_of(MAIN_C, "static void update_sensor("))
    assert where("counter", "variable") == ("main.c", line_of(MAIN_C, "volatile uint32_t counter;"))
    assert where("sensor", "struct") == ("main.c", line_of(MAIN_C, "struct sensor {"))
    assert where("MODE_FAULT", "énumérateur") == ("main.c", line_of(MAIN_C, "enum mode {"))
    kinds = sorted(d.kind for d in syms.definition("mode"))
    assert kinds == ["enum", "variable"]
    typ = [d for d in syms.definition("uint32_t") if d.kind == "type"]
    assert typ and typ[0].file.endswith("stdint.h")
    assert syms.definition("pas_de_tel_nom") == []
    assert all(not d.declaration for d in syms.definition("fib"))


def test_word_at_and_history():
    from gdbtrace.views.code import NavHistory, word_at
    text = "    s->value = (int32_t)fib(tick % 20);"
    assert word_at(text, text.index("fib") + 1) == "fib"
    assert word_at(text, text.index("fib") + 3) == "fib"          # juste après le nom
    assert word_at(text, text.index("value")) == "value"
    assert word_at(text, text.index("20")) == "" and word_at(text, 0) == ""
    h = NavHistory(limit=3)
    assert h.back(("a.c", 1)) is None
    h.jump(("a.c", 1))
    h.jump(("a.c", 9))
    h.jump(("a.c", 9))                                           # pas de doublon consécutif
    assert h.back_stack == [("a.c", 1), ("a.c", 9)]
    assert h.back(("b.c", 5)) == ("a.c", 9) and h.forward_stack == [("b.c", 5)]
    assert h.forward(("a.c", 9)) == ("b.c", 5) and h.back_stack == [("a.c", 1), ("a.c", 9)]
    h.back(("b.c", 5))
    h.jump(("a.c", 9))                                           # un nouveau saut coupe l'avant
    assert h.forward_stack == []
    for i in range(10):
        h.jump(("c.c", i))
    assert len(h.back_stack) == 3 and h.back_stack[-1] == ("c.c", 9)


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
    m = app.edit_menu
    labels = [m.entrycget(i, "label") for i in range(m.index("end") + 1) if m.type(i) != "separator"]
    assert labels == ["Chercher…", "Aller à la ligne…", "Aller à la définition",
                      "Position précédente", "Position suivante", "Breakpoint au curseur"]
    keys = {m.entrycget(i, "label"): m.entrycget(i, "accelerator")
            for i in range(m.index("end") + 1) if m.type(i) != "separator"}
    assert keys["Aller à la définition"] == "F12" and keys["Position précédente"] == "Alt+Gauche"
    assert keys["Breakpoint au curseur"] == "F9"
    rm = app.root.nametowidget(app.root.cget("menu"))
    run = next(rm.nametowidget(rm.entrycget(i, "menu")) for i in range(rm.index("end") + 1)
               if rm.type(i) == "cascade" and rm.entrycget(i, "label") == "Run")
    runs = {run.entrycget(i, "label"): run.entrycget(i, "accelerator")
            for i in range(run.index("end") + 1) if run.type(i) != "separator"}
    assert runs["Go jusqu'au curseur"] == "Ctrl+F10" and "Placer le PC au curseur" in runs
    for cid in ("source.context_menu", "run.to_cursor", "run.set_pc", "source.toggle_bp"):
        assert cid in [c.id for c in app.commands]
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


def pump_until(app, cond, timeout=10.0):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.root.update()
        if cond():
            return True
        time.sleep(0.01)
    return False


@needs_display
def test_definition_and_navigation(app, elf):
    """F12 sur un appel → la définition (index construit en fond au premier usage) ; Alt+Gauche
    revient à l'appel, Alt+Droite repart ; deux définitions → choix ; nom inconnu → dit."""
    from test_ihm import drive

    from gdbtrace.core.symbols import SymbolTable
    from gdbtrace.views.code import GUTTER
    app.symbols = SymbolTable(elf)
    v = app.source_view()
    v.show_file(MAIN_C)
    app.root.update()
    call = line_of(MAIN_C, "update_sensor(&sensors")
    target = line_of(MAIN_C, "static void update_sensor(")
    col = v.lines[call - 1].index("update_sensor") + 2
    # un clic dans le texte pose le curseur et le point du mot
    v.text.see(f"{call}.0")
    app.root.update()
    x, y, _w, h = v.text.bbox(f"{call}.{GUTTER + col}")
    v.text.event_generate("<ButtonPress-1>", x=x + 1, y=y + h // 2)
    v.text.event_generate("<ButtonRelease-1>", x=x + 1, y=y + h // 2)
    app.root.update()
    assert v.cursor_line == call and v.word_at_cursor() == "update_sensor"
    v.text.focus_force()
    app.root.update()
    v.text.event_generate("<F12>")
    assert pump_until(app, lambda: v.cursor_line == target)
    assert "fonction" in app.status.get()
    app.root.event_generate("<Alt-Left>")
    app.root.update()
    assert v.cursor_line == call
    app.commands.run("nav.forward")
    assert v.cursor_line == target
    app.commands.run("nav.forward")
    assert "pas d'autre position" in app.status.get() and v.cursor_line == target

    # deux définitions : `mode` est un enum et une variable ; la variable choisie
    def pick(text):
        def act(d):
            labels = list(d.listbox.get(0, "end"))
            k = next(i for i, s in enumerate(labels) if s.startswith(text))
            d.listbox.selection_clear(0, "end")
            d.listbox.selection_set(k)
            d.ok()
        return act
    drive(app.root, pick("variable"))
    app.goto_definition("mode")
    assert v.cursor_line == line_of(MAIN_C, "volatile enum mode mode")
    app.goto_definition("pas_de_tel_nom")
    assert "introuvable" in app.status.get()
    app.nav_back()
    assert v.cursor_line == target


# ====================================================================== valeur au survol
def test_expression_at():
    from gdbtrace.gui.hover import expression_at, register_at, safe_expression
    text = "    s->value = a.b[2].c + t[i].x - sizeof(x); /* n */"
    at = text.index
    assert expression_at(text, at("value") + 2) == "s->value"
    assert expression_at(text, at("s->")) == "s"
    assert expression_at(text, at(".c") + 1) == "a.b[2].c"
    assert expression_at(text, at("b[")) == "a.b"
    assert expression_at(text, at("[i]") + 1) == "i"               # dans un indice : le nom seul
    assert expression_at(text, at("t[i].x") + 5) == "t[i].x"
    assert expression_at(text, at("sizeof")) == ""                 # mot-clé
    assert expression_at(text, at("2]")) == "" and expression_at(text, at("=")) == ""
    assert expression_at(text, len(text)) == ""
    assert expression_at("f(x[g(1)])", 2) == "x"                   # jamais d'appel dans un indice
    assert safe_expression("sensors[1].value * 2") and safe_expression("a == b")
    for bad in ("counter++", "x = 3", "fib(3)", "a; b", "--n", ""):
        assert not safe_expression(bad), bad
    ins = "ldr r3, [sp, #4]  ; ip fp"
    assert register_at(ins, ins.index("r3")) == "$r3"
    assert register_at(ins, ins.index("sp") + 1) == "$sp"
    assert register_at(ins, ins.index("ip")) == "$r12" and register_at(ins, ins.index("fp")) == "$r11"
    assert register_at(ins, ins.index("#4") + 1) == ""
    assert register_at("lw a0, 8(s1)", 3, riscv=True) == "$a0"
    assert register_at("lw a0, 8(s1)", 9, riscv=True) == "$s1"
    assert register_at("ldr r3, [ip]", 9, riscv=True) == ""


def wait_tip(app, ctrl, timeout=10.0):
    assert pump_until(app, lambda: ctrl.tip.text, timeout), "pas d'infobulle"
    return ctrl.tip.text, ctrl.tip.detail


@needs_display
def test_hover_values(elf, tmp_path):
    """Survol : globale et locale cible arrêtée (gdb, dans un fil), registre dans le
    Désassemblage ; globale en marche par le canal mémoire (disposition apprise à l'arrêt) ;
    rien sur un commentaire ; une réponse arrivée après un mouvement est écartée."""
    from test_gui import close_app, connected_app

    from gdbtrace.views.code import GUTTER, DisasmView
    app = connected_app(elf, tmp_path)
    try:
        app._setup_live(app.session.target)
        # pointeur hors de la fenêtre : un vrai mouvement effacerait l'infobulle du test
        r = app.root
        r.event_generate("<Motion>", warp=True, x=r.winfo_screenwidth() - r.winfo_rootx() - 1,
                         y=r.winfo_screenheight() - r.winfo_rooty() - 1)
        v = app.source_view()
        main_c = app.find_source("main.c")
        fib = line_of(MAIN_C, "uint32_t t = a + b;")
        app.toggle_breakpoint_at(file=main_c, line=fib)
        app.go()
        assert pump_until(app, lambda: app.current_frame is not None
                          and app.current_frame.func == "fib" and app.session.state == "stopped")
        v.show_file(main_c)
        app.root.update()
        h = v.hover

        def index(line, needle, k=0):
            return f"{line}.{GUTTER + v.lines[line - 1].index(needle) + k}"
        cnt = line_of(MAIN_C, "counter++;")
        assert h.hover_at(index(cnt, "counter", 2)) == "counter"
        text, detail = wait_tip(app, h)
        n = int(app.session.evaluate("counter"))
        assert text == f"counter = {n}" and detail == "volatile uint32_t"
        h.cancel()
        assert h.hover_at(index(fib, "a + b")) == "a"
        text, _ = wait_tip(app, h)
        assert text == f"a = {app.session.evaluate('a')}"
        h.cancel()
        # commentaire, mot-clé : rien
        com = line_of(MAIN_C, "/* incrémenté par SysTick")
        assert h.hover_at(index(com, "SysTick")) == ""
        assert h.hover_at(index(fib, "uint32_t")) == ""               # un type : pas de valeur
        # jeton : une réponse arrivée après un mouvement n'est pas montrée
        h.hover_at(index(cnt, "counter"))
        h.cancel()
        pump_until(app, lambda: False, 0.5)
        assert h.tip.win is None
        # registre dans le Désassemblage
        dis = app.views.show(DisasmView, "code")
        dis.refresh()
        app.root.update()
        row = next(r for r, a in sorted(dis.line_addr.items())
                   if " r" in dis.text.get(f"{r}.{dis.line_col[r]}", f"{r}.end"))
        line = dis.text.get(f"{row}.0", f"{row}.end")
        col = line.index(" r", dis.line_col[row]) + 1
        expr = dis.hover.hover_at(f"{row}.{col}")
        assert expr.startswith("$r")
        text, _ = wait_tip(app, dis.hover)
        val = int(app.session.evaluate(expr))
        assert text.startswith(f"{expr[1:]} = {val:#010x}")
        dis.hover.cancel()
        # en marche : la globale apprise à l'arrêt, lue par QMP
        for bp in list(app.cached_breakpoints):
            app.toggle_breakpoint_at(file=main_c, line=bp.line)
        app.go()
        v = app.source_view()
        # la vue passée en marche (son `on_running` efface le survol en cours)
        assert pump_until(app, lambda: app.session.state == "running" and v.pc_line is None)
        assert v.hover.hover_at(index(cnt, "counter")) == "counter"
        text, detail = wait_tip(app, v.hover)
        assert text.startswith("counter = ") and text.split(" = ")[1].isdigit()
        assert detail == "en direct"
        v.hover.cancel()
        assert v.hover.hover_at(index(fib, "a + b")) == "a"           # locale : rien en marche
        pump_until(app, lambda: False, 0.3)
        assert v.hover.tip.win is None
        app.halt()
        assert pump_until(app, lambda: app.session.state == "stopped")
    finally:
        close_app(app)


# ====================================================================== menu, Go jusqu'ici
def test_find_rows_by_line():
    from gdbtrace.trace.etm.listing import TraceRow, find_rows
    rows = [TraceRow(-6, "instruction", 0x10, "f", "a", "/x/main.c", 4),
            TraceRow(-5, "instruction", 0x12, "f", "b", "/x/main.c", 4),
            TraceRow(-4, "instruction", 0x14, "f", "c", "/x/main.c", 5),
            TraceRow(-3, "exception", None, "", "SysTick"),
            TraceRow(-2, "instruction", 0x10, "f", "a", "/x/main.c", 4),
            TraceRow(-1, "instruction", 0x10, "g", "a", "/y/other.c", 4)]
    assert find_rows(rows, "ligne main.c:4") == [0, 4]          # chaque passage, une fois
    assert find_rows(rows, "line /autre/chemin/main.c:5") == [2]  # nom de base comparé
    assert find_rows(rows, "ligne main.c:9") == [] and find_rows(rows, "ligne main.c") == []


def stop_in(app, func):
    assert pump_until(app, lambda: app.session.state == "stopped" and app.current_frame is not None
                      and app.current_frame.func == func), app.current_frame


@needs_display
def test_context_menu_and_run_to_cursor(elf, tmp_path):
    """Menu de la ligne (entrées grisées en marche), F9, Go jusqu'ici (Ctrl+F10 : arrivée à la
    ligne, aucun breakpoint laissé), Placer le PC ici (dans la fonction ; hors d'elle après
    confirmation), Watch, Désassemblage ↔ Source."""
    from test_gui import close_app, connected_app
    from test_ihm import drive

    from gdbtrace.views.code import DisasmView
    from gdbtrace.views.data import WatchView
    app = connected_app(elf, tmp_path)
    try:
        s = app.session
        s.break_("main", temporary=True)
        app.go()
        stop_in(app, "main")
        v = app.source_view()
        main_c = app.find_source("main.c")
        v.show_file(main_c)
        app.root.update()

        def labels(m):
            return {m.entrycget(i, "label"): i for i in range(m.index("end") + 1)
                    if m.type(i) == "command"}
        inc = line_of(MAIN_C, "counter++;")
        v.set_cursor(inc)
        v.click = (inc, v.lines[inc - 1].index("counter") + 1)
        m = v.build_menu()
        items = labels(m)
        for want in ("Breakpoint ici", "Breakpoint avec options…", "Go jusqu'ici", "Placer le PC ici",
                     "Ajouter « counter » au Watch", "Afficher « counter » en mémoire",
                     "Aller à la définition de « counter »", "Désassemblage de la ligne", "Copier"):
            assert want in items, (want, list(items))
        assert m.entrycget(items["Go jusqu'ici"], "accelerator") == "Ctrl+F10"
        assert m.entrycget(items["Chercher la ligne dans la trace"], "state") == "disabled"   # sans trace
        m.invoke(items["Ajouter « counter » au Watch"])
        app.root.update()
        assert "counter" in app.views.find(WatchView).roots

        # F9 au curseur, deux fois
        v.text.focus_force()
        app.root.update()
        v.text.event_generate("<F9>")
        app.root.update()
        assert [bp.line for bp in app.cached_breakpoints] == [inc]
        assert labels(v.build_menu()).get("Retirer le breakpoint") is not None
        v.text.event_generate("<F9>")
        app.root.update()
        assert app.cached_breakpoints == []

        # Go jusqu'ici par Ctrl+F10 : arrêt sur la ligne, rien ne reste
        v.text.event_generate("<Control-F10>")
        assert pump_until(app, lambda: s.state == "stopped" and app.current_frame is not None
                          and app.current_frame.line == inc)
        assert s.breakpoints() == [] and app.cached_breakpoints == []
        pump_until(app, lambda: False, 0.2)

        # Placer le PC ici, dans main : la ligne d'après la boucle d'animation
        nxt = line_of(MAIN_C, "animate(counter);")
        v.set_cursor(nxt)
        app.set_pc_at_cursor(v)
        import re
        pc = int(re.search(r"0x[0-9a-f]+", s.evaluate("$pc")).group(), 16)
        assert pc == min(app._line_addresses(main_c, nxt))
        assert app.current_frame.line == nxt
        # hors de la fonction : confirmation refusée, PC inchangé
        v.set_cursor(line_of(MAIN_C, "uint32_t t = a + b;"))
        drive(app.root, lambda d: d.choose(1))                    # « Non »
        app.set_pc_at_cursor(v)
        assert app.current_frame.line == nxt

        # Désassemblage de la ligne, puis retour à la Source par le menu
        v.set_cursor(inc)
        v._disassemble_line()
        dis = app.views.find(DisasmView)
        loc = dis.cursor_location()
        assert loc == {"addr": min(app._line_addresses(main_c, inc))}
        dm = dis.build_menu()
        dl = labels(dm)
        assert "Source de l'instruction" in dl and "Chercher l'instruction dans la trace" in dl
        v.set_cursor(1)
        dm.invoke(dl["Source de l'instruction"])
        assert app.source_view().cursor_line == inc

        # en marche : grisé
        app.go()
        assert pump_until(app, lambda: s.state == "running" and v.pc_line is None)
        m = v.build_menu()
        items = labels(m)
        for name in ("Go jusqu'ici", "Placer le PC ici", "Breakpoint ici", "Désassemblage de la ligne"):
            assert m.entrycget(items[name], "state") == "disabled", name
        assert m.entrycget(items["Copier"], "state") == "normal"
        assert v.copy_selection_or_line() == v.lines[inc - 1]
        app.halt()
        assert pump_until(app, lambda: s.state == "stopped")
    finally:
        close_app(app)


@needs_display
def test_find_line_in_trace(elf, tmp_path):
    """Chercher la ligne dans la trace (ETM simulé) : chaque passage de la ligne, la ligne
    choisie dans le listing est bien celle du source."""
    from test_gui import close_app, connected_app

    from gdbtrace.views.trace import TraceView
    app = connected_app(elf, tmp_path, etm_sim=True)
    try:
        s = app.session
        body = line_of(MAIN_C, "uint32_t t = a + b;")
        s.break_("animate")                   # après update_sensor, donc après fib
        app.go()
        stop_in(app, "animate")
        assert pump_until(app, lambda: app.trace.etm.stats["instructions"] > 100 and not app.trace.etm_busy)
        v = app.source_view()
        v.show_file(app.find_source("main.c"))
        v.set_cursor(body)
        m = v.build_menu()
        k = next(i for i in range(m.index("end") + 1) if m.type(i) == "command"
                 and m.entrycget(i, "label") == "Chercher la ligne dans la trace")
        assert m.entrycget(k, "state") == "normal"
        m.invoke(k)
        tv = app.views.find(TraceView)
        hits = tv._hits
        assert hits, app.status.get()
        rows = tv.rows
        runs = [i for i, r in enumerate(rows) if r.kind == "instruction" and r.line == body
                and r.file and r.file.endswith("main.c")
                and not (i and rows[i - 1].line == body and rows[i - 1].kind == "instruction")]
        assert hits == runs
        sel = tv.listing.selection()
        assert sel and tv._row_iids.index(sel[0]) == hits[0]
        assert "passage(s)" in app.status.get()
    finally:
        close_app(app)


# ====================================================================== marge : exécutions, profil
def test_profile_line_shares(elf):
    from gdbtrace.core.symbols import SymbolTable
    from gdbtrace.trace.profile import Profile
    syms = SymbolTable(elf)
    body = line_of(MAIN_C, "uint32_t t = a + b;")
    ret = line_of(MAIN_C, "    return a;")
    main_c = next(f for f in syms.source_files() if f.endswith("main.c"))
    p = Profile(syms)
    for _ in range(3):
        p.add(syms.addresses_for_line(main_c, body)[0])
    p.add(syms.addresses_for_line(main_c, ret)[0])
    p.add(None)                                                  # sommeil : compté dans le total
    assert p.line_shares(main_c) == {body: 60.0, ret: 20.0}
    assert p.line_shares("/ailleurs/main.c") == {body: 60.0, ret: 20.0}   # nom de base
    assert Profile(syms).line_shares(main_c) == {}


def test_heat_and_notes():
    from gdbtrace.views.code import count_note, heat_level, share_note
    assert [heat_level(v, 10_000) for v in (0, 1, 10, 100, 10_000)] == [0, 1, 1, 2, 3]
    assert count_note(1234) == "   ◂ 1 234×" and share_note(12.5) == "   ◂ 12,5 %"


def run_traced(app, func):
    """Go jusqu'à `func`, puis la trace de cette exécution décodée. QEMU chargé : le pas qui
    enjambe le breakpoint revient parfois sans avoir avancé (limite connue) : trois essais."""
    etm = app.trace.etm
    for _ in range(3):
        n = etm.stats["instructions"]
        app.go()
        stop_in(app, func)
        if pump_until(app, lambda: etm.stats["instructions"] > n and not app.trace.etm_busy, 5.0):
            return
    raise AssertionError(f"pas de nouvelle trace : {etm.stats}")


@needs_display
def test_margin_executions_and_profile(elf, tmp_path):
    """Marge « Exécutions » (ETM simulé) : compte de la ligne = plus grand nombre de passages
    d'une de ses instructions dans la trace, chaleur, note ; Désassemblage : compte par
    instruction ; « Profil » : part des échantillons ; « Couverture » suit la case de la vue
    Couverture ; « Rien » retire tout ; mémorisée dans l'état de la vue."""
    from test_gui import close_app, connected_app

    from gdbtrace.trace.etm.qemu_log import Step
    from gdbtrace.views.code import GUTTER, HEAT_TAGS, DisasmView
    from gdbtrace.views.coverage import CoverageView
    from gdbtrace.views.profile import ProfileView
    app = connected_app(elf, tmp_path, etm_sim=True)
    try:
        s = app.session
        s.break_("animate")
        etm = app.trace.etm
        for _ in range(3):                                      # trois tours de la boucle
            run_traced(app, "animate")
        v = app.source_view()
        main_c = app.find_source("main.c")
        v.show_file(main_c)
        body = line_of(MAIN_C, "uint32_t t = a + b;")
        addrs = set(app._line_addresses(main_c, body))
        seen: dict[int, int] = {}
        for ev in etm.last(etm.history.maxlen):
            if isinstance(ev, Step) and ev.addr in addrs:
                seen[ev.addr] = seen.get(ev.addr, 0) + 1
        want = max(seen.values())
        assert want >= 3                                           # fib(1) + fib(2) + fib(3)…

        app.set_source_margin("Exécutions")
        assert v.margin_var.get() == "Exécutions" and not app.coverage_in_source
        assert v.margin_values[body] == want
        line = v.text.get(f"{body}.0", f"{body}.end")
        assert line.endswith(f"◂ {want}×") and line[GUTTER:].startswith(v.lines[body - 1])
        assert set(v.text.tag_names(f"{body}.3")) & set(HEAT_TAGS)
        v.set_cursor(body)
        assert v.copy_selection_or_line() == v.lines[body - 1]     # sans la note
        hottest = max(v.margin_values, key=v.margin_values.get)
        assert "heat3" in v.text.tag_names(f"{hottest}.3")
        # Désassemblage : compte de chaque instruction
        a0 = min(addrs)
        app.errors = []
        app.report_error = app.errors.append
        app.show_disassembly(a0)
        dis = app.views.find(DisasmView)
        assert not app.errors, app.errors
        row = dis.cursor_row
        assert dis.text.get(f"{row}.0", f"{row}.end").endswith(f"◂ {seen.get(a0, 0)}×") or not seen.get(a0)
        assert dis.text.tag_ranges("note")
        # Couverture : la case de la vue Couverture suit, et inversement
        cv = app.views.show(CoverageView)
        app.set_source_margin("Couverture")
        assert cv.annotate_var.get() and app.coverage_in_source and not v.text.tag_ranges("note")
        cv.annotate_var.set(False)
        cv._toggle_annotate()
        assert app.source_margin == "Rien" and v.margin_var.get() == "Rien"
        # Profil : échantillons du PC de la vue Profil
        pv = app.views.show(ProfileView)
        pv.profile.symbols = app.symbols                        # comme au démarrage du profil
        for _ in range(3):
            pv.profile.add(a0)
        pv.profile.add(app.symbols.function("main").start)
        app.set_source_margin("Profil")
        assert v.margin_values[body] == 75.0
        assert v.text.get(f"{body}.0", f"{body}.end").endswith("◂ 75,0 %")
        # Rien : plus de note ; état mémorisé
        assert v.get_state()["margin"] == "Profil"
        app.set_source_margin("Rien")
        assert not v.text.tag_ranges("note") and not dis.text.tag_ranges("note")
        assert not any(v.text.tag_ranges(t) for t in HEAT_TAGS)
    finally:
        close_app(app)
