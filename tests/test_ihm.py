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
