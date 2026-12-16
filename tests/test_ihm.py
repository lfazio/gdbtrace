"""IHM, suite (jalon 33) : sélecteur de fichiers thémé, registre de commandes, palette,
raccourcis configurables, page d'accueil. Sans cible : l'App n'est pas connectée."""
import os
import pathlib

import pytest

tk = pytest.importorskip("tkinter")
pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="pas de DISPLAY")

from gdbtrace.gui import dialogs, filedialog  # noqa: E402
import test_theme  # noqa: E402
from test_theme import close_app  # noqa: E402

PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "gdbtrace"

#: erreurs des actions jouées par `drive` (relevées à la fin de chaque test)
FAILED: list[BaseException] = []


def _close_all(root) -> None:
    d = dialogs.Dialog.current
    if d is not None:
        try:
            d.cancel()
        except tk.TclError:
            pass
        root.after(10, lambda: _close_all(root))


def drive(root, *actions):
    """`test_theme.drive`, mais une action qui échoue ferme toutes les boîtes ouvertes (sinon
    le test attendrait sans fin) ; son erreur est relevée à la fin du test."""
    def wrap(fn):
        def run(d):
            try:
                fn(d)
            except BaseException as exc:  # noqa: BLE001
                FAILED.append(exc)
                root.after(0, lambda: _close_all(root))
        return run
    test_theme.drive(root, *map(wrap, actions))


@pytest.fixture(autouse=True)
def _no_failed_action():
    FAILED.clear()
    yield
    if FAILED:
        raise FAILED[0]


@pytest.fixture
def app(tmp_path):
    from gdbtrace.gui.app import App
    a = App(layout_file=str(tmp_path / "layout.json"))
    a.errors = []
    a.report_error = a.errors.append
    yield a
    close_app(a)


@pytest.fixture
def files(tmp_path):
    """Dossier de test : deux ELF, un HEX, un caché, un sous-dossier."""
    d = tmp_path / "fichiers"
    (d / "sous").mkdir(parents=True)
    for name in ("demo.elf", "autre.ELF", "image.hex", ".cache.elf", "sous/dedans.elf"):
        (d / name).write_bytes(b"x" * 10)
    return d


# ====================================================================== sélecteur de fichiers
def test_no_tk_dialogs_left():
    """Aucun module du paquet n'importe les boîtes de Tk (`simpledialog`, `messagebox`,
    `filedialog` de tkinter) : toutes passent par gui/dialogs.py et gui/filedialog.py."""
    bad = []
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for needle in ("simpledialog", "messagebox", "from tkinter import filedialog",
                       "tkinter.filedialog"):
            if needle in text and path.name not in ("dialogs.py", "filedialog.py"):
                bad.append(f"{path.relative_to(PACKAGE)} : {needle}")
    assert not bad, bad


def test_file_types_and_names():
    assert filedialog.parse_types([("ELF", "*.elf *.axf"), ("Tous", "*")]) == \
        [("ELF", ["*.elf", "*.axf"]), ("Tous", ["*"])]
    assert filedialog.parse_types([("Images", ("*.hex", "*.bin"))]) == [("Images", ["*.hex", "*.bin"])]
    assert filedialog.matches("DEMO.ELF", ["*.elf"]) and not filedialog.matches("a.hex", ["*.elf"])
    assert filedialog.matches("rien", ["*"])
    assert filedialog.human_size(10) == "10 o" and filedialog.human_size(1536) == "1,5 Ko"


def test_open_file(app, files):
    """Ouvrir : filtre du type, dossiers d'abord, cachés sur la case, navigation, chemin tapé,
    fichier introuvable refusé en ligne, motif tapé qui filtre la liste."""
    r = app.root
    seen = {}

    def look(d):
        seen["first"] = d.shown()
        d.hidden_var.set(True)
        d.refresh()
        seen["hidden"] = d.shown()
        d.hidden_var.set(False)
        d.type_box.current(1)
        d._type_changed()
        seen["all"] = d.shown()
        d.name_var.set("absent.elf")
        d.ok()
        seen["error"] = d.error.cget("text")
        d.name_var.set("*.hex")
        d.ok()
        seen["pattern"] = d.shown()
        d.name_var.set("sous")              # un dossier tapé : on y va
        d.ok()
        seen["dir"] = d.dir
        d.go_up()
        assert d.shown() == ["sous/", "image.hex"]     # le motif tapé reste
        d._type_changed()                    # jusqu'au choix d'un type
        assert d.select("demo.elf")
        d._row_activated()                   # double-clic sur un fichier : OK
    drive(r, look)
    path = filedialog.askopenfilename(parent=r, initialdir=str(files),
                                      filetypes=[("ELF", "*.elf *.axf"), ("Tous", "*")])
    assert path == str(files / "demo.elf")
    assert seen["first"] == ["sous/", "autre.ELF", "demo.elf"]
    assert seen["hidden"] == ["sous/", ".cache.elf", "autre.ELF", "demo.elf"]
    assert seen["all"] == ["sous/", "autre.ELF", "demo.elf", "image.hex"]
    assert "introuvable" in seen["error"]
    assert seen["pattern"] == ["sous/", "image.hex"]
    assert seen["dir"] == str(files / "sous")
    assert filedialog.RECENT_DIRS[0] == str(files)
    # chemin absolu tapé, annulation
    drive(r, lambda d: (d.name_var.set(str(files / "sous" / "dedans.elf")), d.ok()))
    assert filedialog.askopenfilename(parent=r) == str(files / "sous" / "dedans.elf")
    drive(r, lambda d: (d.focus_force(), d.update(), d.event_generate("<Escape>")))
    assert filedialog.askopenfilename(parent=r, initialdir=str(files)) == ""
    # dossier de départ absent : son premier parent qui existe
    start = {}
    drive(r, lambda d: (start.setdefault("dir", d.dir), d.cancel()))
    filedialog.askopenfilename(parent=r, initialdir=str(files / "pas" / "là"))
    assert start["dir"] == str(files)
    assert dialogs.Dialog.current is None and not app.errors


def test_save_file(app, files):
    """Enregistrer : extension du type choisi, sinon defaultextension ; remplacement confirmé
    (Non : la boîte reste ouverte) ; dossier absent refusé."""
    r = app.root
    types = [("Rapport HTML", "*.html"), ("LCOV", "*.info"), ("Tous", "*")]
    drive(r, lambda d: (d.name_var.set("rapport"), d.ok()))
    assert filedialog.asksaveasfilename(parent=r, initialdir=str(files), filetypes=types,
                                        defaultextension=".html") == str(files / "rapport.html")
    drive(r, lambda d: (d.type_box.current(1), d._type_changed(), d.name_var.set("cov"), d.ok()))
    assert filedialog.asksaveasfilename(parent=r, initialdir=str(files), filetypes=types,
                                        defaultextension=".html") == str(files / "cov.info")
    drive(r, lambda d: (d.type_box.current(2), d.name_var.set("brut"), d.ok()))
    assert filedialog.asksaveasfilename(parent=r, initialdir=str(files), filetypes=types,
                                        defaultextension="txt") == str(files / "brut.txt")

    state = {}

    def replace(d):
        state["dlg"] = d
        d.after(10, d.ok)                    # demo.elf existe : question par-dessus

    def again(d):                            # Non : la même boîte, toujours ouverte
        state["still"] = d is state["dlg"] and d.winfo_exists()
        d.name_var.set("nouveau/x.bin")     # dossier absent : refusé en ligne
        d.ok()
        state["err"] = d.error.cget("text")
        d.name_var.set("demo.elf")
        d.after(10, d.ok)
    drive(r, replace, lambda q: q.choose(1), again, lambda q: q.choose(0))
    assert filedialog.asksaveasfilename(parent=r, initialdir=str(files),
                                        initialfile="demo.elf") == str(files / "demo.elf")
    assert state["still"] and "introuvable" in state["err"]

    drive(r, lambda d: d.after(10, d.ok), lambda q: q.choose(0))
    assert filedialog.asksaveasfilename(parent=r, initialfile=str(files / "demo.elf")) == \
        str(files / "demo.elf")
    assert dialogs.Dialog.current is None


def test_choose_directory(app, files):
    r = app.root
    seen = {}

    def pick(d):
        seen["shown"] = d.shown()            # les dossiers seulement
        d.select("sous")
        d._row_selected()
        d.ok()
    drive(r, pick)
    assert filedialog.askdirectory(parent=r, initialdir=str(files)) == str(files / "sous")
    assert seen["shown"] == ["sous/"]
    drive(r, lambda d: d.ok())
    assert filedialog.askdirectory(parent=r, initialdir=str(files)) == str(files)


def test_recent_dirs_in_layout(tmp_path, files):
    """Dossiers récents : emplacements de la boîte, gardés dans le layout, relus."""
    from gdbtrace.gui.app import App
    layout = str(tmp_path / "layout.json")
    a = App(layout_file=layout)
    try:
        filedialog.RECENT_DIRS[:] = []
        filedialog.remember_dir(str(files / "sous"))
        filedialog.remember_dir(str(files))
        a.save_layout()
    finally:
        close_app(a)
    filedialog.RECENT_DIRS[:] = []
    b = App(layout_file=layout)
    try:
        assert filedialog.RECENT_DIRS == [str(files), str(files / "sous")]
        places = {}

        def look(d):
            places.update({d.places.item(i, "text"): p for i, p in d.place_paths.items()})
            d.cancel()
        drive(b.root, look)
        filedialog.askopenfilename(parent=b.root)
        assert places["fichiers"] == str(files) and places["sous"] == str(files / "sous")
        assert places["Dossier courant"] == os.getcwd()
    finally:
        close_app(b)


# ====================================================================== registre de commandes
def press(app, seq):
    """Touche générée vers la fenêtre principale (le focus d'abord : sinon Tk l'ignore)."""
    app.root.focus_force()
    app.root.update()
    app.root.event_generate(seq)
    app.root.update()


def record(app, *ids):
    """Remplace les commandes `ids` par un enregistreur ; rend la liste des appels."""
    calls = []
    for i in ids:
        app.commands.get(i).fn = lambda i=i: calls.append(i)
    return calls


class FakeEvent:
    def __init__(self, keysym, state=0):
        self.keysym, self.state = keysym, state


def test_shortcut_notation():
    from gdbtrace.gui import commands as c
    assert c.normalize("ctrl+shift+p") == "Ctrl+Maj+P" and c.normalize("maj+f11") == "Maj+F11"
    assert c.normalize("Ctrl++") == "Ctrl++" and c.normalize("") == ""
    assert c.to_tk("Ctrl+O") == ["<Control-o>", "<Control-O>"]
    assert c.to_tk("Ctrl+Maj+P") == ["<Control-Shift-P>"]
    assert c.to_tk("Maj+F11") == ["<Shift-KeyPress-F11>"] and c.to_tk("Alt+Suppr") == ["<Alt-KeyPress-Delete>"]
    assert c.from_event(FakeEvent("P", 0x5)) == "Ctrl+Maj+P"
    assert c.from_event(FakeEvent("o", 0x4 | 0x10)) == "Ctrl+O"       # Verr. Num ignoré
    assert c.from_event(FakeEvent("F11", 0x1)) == "Maj+F11"
    assert c.from_event(FakeEvent("Control_L", 0x4)) is None
    for bad in ("P", "Maj+P", "Suppr", "Hyper+P", "Ctrl+é", "F99", "Ctrl+"):
        with pytest.raises(c.ShortcutError):
            c.check(bad)
    assert c.check("F6") == "F6" and c.check("alt+g") == "Alt+G"


def test_fuzzy_order():
    from gdbtrace.gui.commands import fuzzy
    assert fuzzy("xyz", "Vue : Registres") is None
    assert fuzzy("regis", "Vue : Registres") > fuzzy("regis", "Programmer un ELF (registre)")
    assert fuzzy("evaluer", "Évaluer") is not None                    # sans accents
    assert fuzzy("vr", "Vue : Registres") > fuzzy("vr", "Arrêt sur faute (vérifier)")   # débuts de mot
    assert fuzzy("go", "Go") > fuzzy("go", "Go (tous les cœurs)")       # le plus court


def test_command_registry(app):
    """Menus et barre d'outils construits depuis le registre : chaque entrée porte le raccourci
    de sa commande ; les raccourcis d'avant le registre marchent ; une case à cocher change
    d'état par le clavier ; un raccourci changé suit dans le menu, la liaison et l'infobulle."""
    from gdbtrace.gui import theme
    cmds = app.commands
    items = cmds.accelerators()
    assert {i for i, _l, _a in items} >= {"file.program", "run.go", "config.save", "view.memory.float"}
    for id, _label, accel in items:
        assert accel == cmds.key(id), id
    expected = {"run.go": "F5", "run.halt": "F8", "run.step": "F11", "run.over": "F10",
                "run.out": "Maj+F11", "run.stepi": "F7", "file.program": "Ctrl+O",
                "file.reprogram": "Ctrl+R", "config.save": "Ctrl+S"}
    assert {i: cmds.key(i) for i in expected} == expected
    calls = record(app, *expected)
    for seq in ("<KeyPress-F5>", "<KeyPress-F8>", "<KeyPress-F11>", "<KeyPress-F10>",
                "<Shift-KeyPress-F11>", "<KeyPress-F7>", "<Control-o>", "<Control-r>", "<Control-s>"):
        press(app, seq)
    assert calls == list(expected)
    app.buttons["Break"].invoke()
    assert calls[-1] == "run.halt" and cmds.recent[0] == "run.halt"
    # case à cocher : le clavier (ou la palette) change la variable avant la commande
    before = app.verify_var.get()
    cmds.run("file.verify")
    assert app.verify_var.get() is not before and app.verify_program == app.verify_var.get()
    # raccourci changé : menu, liaison, infobulle ; pris par une autre commande : refusé
    cmds.set_key("run.go", "F6")
    assert ("run.go", "Go", "F6") in cmds.accelerators()
    press(app, "<KeyPress-F5>")
    press(app, "<KeyPress-F6>")
    assert calls[-1] == "run.go" and calls.count("run.go") == 2
    if theme.AVAILABLE:
        assert app.buttons["Go"].tip.text == "Go (F6)"
    from gdbtrace.gui.commands import ShortcutError
    with pytest.raises(ShortcutError, match="Break"):
        cmds.set_key("run.reset", "F8")
    cmds.set_key("run.reset", "F8", steal=True)
    assert cmds.key("run.halt") == "" and cmds.overrides() == {"run.go": "F6", "run.reset": "F8",
                                                               "run.halt": ""}
    cmds.reset()
    assert cmds.overrides() == {} and cmds.key("run.go") == "F5"
    # vue montrée par sa commande (ouverte à sa place si elle était fermée)
    app.views.forget(next(v for v in app.views.views if v.kind == "registers"))
    assert not any(v.kind == "registers" for v in app.views.views)
    cmds.run("view.registers")
    view = next(v for v in app.views.views if v.kind == "registers")
    assert app.views.where(view) == "data"
    assert not app.errors


def test_shortcuts_saved_in_layout(tmp_path):
    """Raccourcis modifiés et commandes récentes gardés dans le layout (écarts seulement),
    relus par l'App suivante ; un raccourci illisible est ignoré et dit."""
    import json
    from gdbtrace.gui.app import App
    layout = tmp_path / "layout.json"
    a = App(layout_file=str(layout))
    try:
        a.commands.set_key("run.go", "F6")
        a.commands.set_key("run.halt", "")
        record(a, "run.reset")
        a.commands.run("run.reset")
        a.save_layout()
    finally:
        close_app(a)
    data = json.loads(layout.read_text())
    assert data["raccourcis"] == {"run.go": "F6", "run.halt": ""}
    assert data["commandes_recentes"][0] == "run.reset"
    data["raccourcis"]["run.step"] = "Q"                 # refusé : caractère seul
    data["raccourcis"]["pas.une.commande"] = "F9"        # ignoré sans bruit
    layout.write_text(json.dumps(data))
    b = App(layout_file=str(layout))
    try:
        assert b.commands.key("run.go") == "F6" and b.commands.key("run.halt") == ""
        assert b.commands.key("run.step") == "F11" and b.commands.recent[0] == "run.reset"
        calls = record(b, "run.go")
        press(b, "<KeyPress-F5>")
        press(b, "<KeyPress-F6>")
        assert calls == ["run.go"]
        text = "".join(v.out.get("1.0", "end") for v in b.console_views)
        assert "raccourci de run.step ignoré" in text
    finally:
        close_app(b)


# ====================================================================== palette de commandes
def open_palette(app):
    from gdbtrace.gui.palette import CommandPalette
    press(app, "<Control-Shift-P>")
    p = CommandPalette.current
    assert p is not None and p.winfo_exists()
    return p


def ask(p, text):
    p.query_var.set(text)
    p.update()
    return p.labels()


def test_palette_commands(app):
    """Ctrl+Maj+P : commandes, vues, récents ; correspondance floue ; Entrée exécute (après la
    fermeture) ; commandes récentes en tête d'une requête vide ; Échap ferme."""
    from gdbtrace.gui.palette import CommandPalette
    p = open_palette(app)
    assert ask(p, "regis")[0] == "Vue : Registres"
    p.move(1)
    p.move(-1)
    p.run_selected()
    app.root.update()
    assert CommandPalette.current is None and not p.winfo_exists()
    view = next(v for v in app.views.views if v.kind == "registers")
    nb = app.views.notebooks["data"]
    assert nb.select() == str(view)
    # commande récente en tête, raccourci affiché
    calls = record(app, "run.reset", "run.go")
    app.commands.run("run.reset")
    p = open_palette(app)
    labels = ask(p, "")
    assert labels[0] == "Reset" and labels[1] == "Vue : Registres"
    assert ask(p, "go")[0] == "Go" and p.items[0].detail == "F5"
    p.event_generate("<Return>")
    app.root.update()
    assert calls == ["run.reset", "run.go"]
    # configurations et ELF récents
    opened = []
    app.open_config = lambda path: opened.append(("config", path))
    app.open_elf = lambda path: opened.append(("elf", path))
    app.recent_configs = ["/chemin/qemu-freertos.yaml"]
    app.recent_elfs = ["/chemin/demo.elf"]
    p = open_palette(app)
    assert ask(p, "qemu-freertos")[0] == "Configuration récente : qemu-freertos.yaml"
    p.run_selected()
    app.root.update()
    p = open_palette(app)
    assert ask(p, "demo.elf")[0] == "ELF récent : demo.elf"
    p.run_selected()
    app.root.update()
    assert opened == [("config", "/chemin/qemu-freertos.yaml"), ("elf", "/chemin/demo.elf")]
    # Échap ; rouvrir la palette ouverte la remet au premier plan
    p = open_palette(app)
    assert app.open_palette() is p
    p.focus_force()
    p.update()
    p.event_generate("<Escape>")
    app.root.update()
    assert CommandPalette.current is None
    assert ("display.palette", "Palette de commandes…", "Ctrl+Maj+P") in app.commands.accelerators()
    assert not app.errors


def test_palette_symbols(app, elf):
    """@ : symboles de l'ELF sans gdb ; une fonction ouvre sa source, une variable va dans la
    vue Watch ; sans programme : dit."""
    from gdbtrace.core.symbols import SymbolTable, symbol_rows
    p = open_palette(app)
    assert ask(p, "@main") == ["Pas de symboles : programme non chargé"]
    p.close()
    app.symbols = SymbolTable(elf)
    shown, watched = [], []
    app.show_source = lambda f, line: shown.append((os.path.basename(f), line))
    app.add_watch = lambda expr, fmt="natural": watched.append(expr)
    p = open_palette(app)
    labels = ask(p, "@main")
    assert labels[0] == "main" and p.items[0].category == "fonction"
    assert p.items[0].detail.startswith("main.c:")
    p.run_selected()
    app.root.update()
    var = next(r["nom"] for r in symbol_rows(app.symbols, "", "variables") if len(r["nom"]) > 3)
    p = open_palette(app)
    assert ask(p, "@" + var)[0] == var and p.items[0].category == "variable"
    p.run_selected()
    app.root.update()
    assert shown and shown[0][0] == "main.c" and watched == [var]
    assert not app.errors


# ====================================================================== raccourcis configurables
def test_shortcuts_dialog(app):
    """Affichage › Raccourcis clavier… : capture (Échap, Suppr, combinaison refusée puis
    acceptée), conflit (Non : rien ; Oui : l'autre commande le perd), Par défaut, Annuler ne
    change rien, OK applique (menu, liaison, infobulle)."""
    from gdbtrace.gui import theme
    from gdbtrace.gui.shortcuts import CaptureDialog, ShortcutsDialog
    calls = record(app, "run.go", "run.halt", "run.reset")
    state = {}

    def table(d):
        assert isinstance(d, ShortcutsDialog)
        state["dlg"] = d
        d.filter_var.set("reset")
        d.render()
        assert d.tree.get_children() == ("run.reset",)
        d.select("run.go")
        d.after(10, d.edit)

    def capture_escape(c):
        assert isinstance(c, CaptureDialog) and c.shown.cget("text") == "F5"
        c.focus_force()
        c.update()
        c.event_generate("<Escape>")

    def edit_again(d):
        assert d is state["dlg"] and d.keys["run.go"] == "F5"
        d.after(10, d.edit)

    def capture_keys(c):
        c.key_pressed(FakeEvent("Control_L", 0x4))            # modificateur seul : on attend
        assert c.winfo_exists() and c.result is None
        c.key_pressed(FakeEvent("q"))                         # refusé : caractère seul
        assert "F1" in c.error.cget("text") and c.result is None
        c.key_pressed(FakeEvent("F8"))                        # pris par Break : question

    def conflict_no(q):
        q.choose(1)

    def after_no(d):
        assert d.keys["run.go"] == "F5" and d.keys["run.halt"] == "F8"
        d.after(10, lambda: d.assign("run.go", "F8"))

    def conflict_yes(q):
        q.choose(0)

    def finish(d):
        assert d.keys["run.go"] == "F8" and d.keys["run.halt"] == ""
        assert "changed" in d.tree.item("run.go", "tags")
        d.select("run.reset")
        d.after(10, d.edit)

    def capture_reset(c):
        c.key_pressed(FakeEvent("r", 0x4 | 0x8))              # Ctrl+Alt+R

    def close(d):
        assert d.keys["run.reset"] == "Ctrl+Alt+R"
        d.select("run.halt")
        d.after(10, d.default)                                # F8 repris à Go : question
        state["close"] = True

    drive(app.root, table, capture_escape, edit_again, capture_keys, conflict_no, after_no,
          conflict_yes, finish, capture_reset, close,
          lambda q: (q.choose(1), state["dlg"].after(20, state["dlg"].ok)))
    assert app.edit_shortcuts() is True and state.get("close")
    cmds = app.commands
    assert cmds.overrides() == {"run.go": "F8", "run.halt": "", "run.reset": "Ctrl+Alt+R"}
    assert ("run.go", "Go", "F8") in cmds.accelerators()
    if theme.AVAILABLE:
        assert app.buttons["Go"].tip.text == "Go (F8)" and app.buttons["Break"].tip.text == "Break"
    press(app, "<KeyPress-F8>")
    press(app, "<Control-Alt-r>")
    press(app, "<KeyPress-F5>")
    assert calls == ["run.go", "run.reset"]
    # Annuler : rien ne change ; Tout réinitialiser puis OK : les défauts
    drive(app.root, lambda d: (d.reset_all(), d.cancel()))
    assert app.edit_shortcuts() is False and cmds.key("run.go") == "F8"
    drive(app.root, lambda d: (d.reset_all(), d.ok()))
    assert app.edit_shortcuts() is True and cmds.overrides() == {}
    assert ("display.shortcuts", "Raccourcis clavier…", "") in cmds.accelerators()
    assert not app.errors


# ====================================================================== page d'accueil
def test_home_page(tmp_path):
    """Lancement sans session : l'accueil devant ; configurations et ELF récents (lus dans le
    YAML ; disparus grisés, retirables) ; Ouvrir, Connecter, Lancer ; une session ramène la
    source devant."""
    import json
    from gdbtrace.gui.app import App
    cfg = tmp_path / "essai.yaml"
    cfg.write_text("gdbtrace: 1\nnom: essai\ncible:\n  elf: firmware/demo.elf\n", encoding="utf-8")
    elf = tmp_path / "demo.elf"
    elf.write_bytes(b"\x7fELF")
    gone = str(tmp_path / "parti.yaml")
    layout = tmp_path / "layout.json"
    layout.write_text(json.dumps({"recent_configs": [str(cfg), gone],
                                  "recent_elfs": [str(elf), str(tmp_path / "parti.elf")]}))
    app = App(layout_file=str(layout))
    errors = []
    app.report_error = errors.append
    try:
        home = next(v for v in app.views.views if v.kind == "home")
        assert app.views.where(home) == "code"
        assert app.views.notebooks["code"].select() == str(home)
        rows = [(home.configs.item(i, "text"), home.configs.item(i, "values"), home.configs.item(i, "tags"))
                for i in home.configs.get_children()]
        assert rows[0][0] == "essai" and rows[0][1][:2] == ("demo.elf", "qemu") and not rows[0][2]
        assert rows[1][0] == "parti" and "missing" in rows[1][2] and rows[1][1][2] == "introuvable"
        assert [home.elfs.item(i, "text") for i in home.elfs.get_children()] == ["demo.elf", "parti.elf"]
        assert "missing" in home.elfs.item(home.elfs.get_children()[1], "tags")
        assert all(lbl.cget("text")[0] in "✓✗" for lbl in home.tools.values())
        # Ouvrir, Connecter
        calls = []
        app.open_config = lambda path: calls.append(("open", path)) or True
        app.connect_config = lambda: calls.append(("connect",))
        home.configs.selection_set(str(cfg))
        home.connect_config()
        assert calls == [("open", str(cfg)), ("connect",)]
        home.configs.selection_set(gone)
        assert home.open_config() is False and "introuvable" in errors[-1]
        home.forget("config")
        assert app.recent_configs == [str(cfg)] and home.configs.get_children() == (str(cfg),)
        # Lancer : sans cible, session avec les options par défaut
        started = []
        app.start_session = started.append
        home.elfs.selection_set(str(elf))
        home.open_elf()
        assert started and started[0].elf == str(elf) and app.recent_elfs[0] == str(elf)
        # avec la cible de la ligne de commande : programmé par elle
        programmed = []
        app.program_elf = lambda path, *a, **k: programmed.append(path)
        app.target_factory = lambda e: None
        home.open_elf()
        assert programmed == [str(elf)] and len(started) == 1
        # récents changés ailleurs : relus
        app._remember_config(str(tmp_path / "autre.yaml"))
        assert home.configs.get_children()[0] == str(tmp_path / "autre.yaml")
        # une session commence : la source passe devant
        app._leave_home()
        src = next(v for v in app.views.views if v.kind == "source")
        assert app.views.notebooks["code"].select() == str(src)
        assert app.commands.get("view.home").label == "Vue : Accueil"
    finally:
        close_app(app)
