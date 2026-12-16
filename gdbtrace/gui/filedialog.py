"""Sélecteur de fichiers thémé (jalon 33) : celui de Tk (`tkinter.filedialog`) est un widget tk
classique, blanc en sombre, sans dossiers récents.

Mêmes fonctions que `tkinter.filedialog` : `askopenfilename`, `asksaveasfilename`,
`askdirectory`, mêmes paramètres (`title`, `initialdir`, `initialfile`, `filetypes`,
`defaultextension`, `parent`) et `""` si l'utilisateur annule.

`FileDialog` (sur `dialogs.Dialog`, modale, `Dialog.current` dans les tests) : chemin éditable et
dossier parent en haut ; emplacements à gauche (dossier courant, personnel, racine, dossiers
récents) ; fichiers au centre (dossiers d'abord, tri par colonne, fichiers cachés sur une
case) ; nom, types et OK en bas. Un chemin tapé dans le nom (absolu, relatif, `~`) mène à son
dossier ou rend le fichier ; un motif (`*.hex`) filtre la liste. Enregistrer : extension du type
choisi (sinon `defaultextension`) ajoutée à un nom qui n'en a pas, remplacement confirmé.

`RECENT_DIRS` : dossiers des derniers fichiers choisis (gardés dans le layout par l'App).
"""
from __future__ import annotations

import fnmatch
import os
import time
import tkinter as tk
from tkinter import ttk

from . import dialogs, theme

#: dossiers des derniers choix, le plus récent d'abord (layout : « dossiers_recents »)
RECENT_DIRS: list[str] = []
MAX_RECENT = 8

TITLES = {"open": "Ouvrir un fichier", "save": "Enregistrer sous", "dir": "Choisir un dossier"}
OK_TEXTS = {"open": "Ouvrir", "save": "Enregistrer", "dir": "Choisir"}


def remember_dir(path: str) -> None:
    """`path` (un dossier) en tête des dossiers récents."""
    path = os.path.abspath(path)
    RECENT_DIRS[:] = [path] + [p for p in RECENT_DIRS if p != path][:MAX_RECENT - 1]


def parse_types(filetypes) -> list[tuple[str, list[str]]]:
    """[(libellé, motifs)] depuis les `filetypes` de Tk : motifs en chaîne séparée par des
    espaces, ou en tuple / liste."""
    out = []
    for entry in filetypes or ():
        label, pats = entry[0], entry[1]
        if isinstance(pats, str):
            pats = pats.split()
        pats = [p for p in pats if p] or ["*"]
        out.append((str(label), list(pats)))
    return out


def matches(name: str, patterns: list[str]) -> bool:
    """Le nom suit l'un des motifs (sans casse ; « * » : tout)."""
    low = name.lower()
    return any(p == "*" or fnmatch.fnmatchcase(low, p.lower()) for p in patterns)


def human_size(n: int) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024 or unit == "Go":
            return f"{n} {unit}" if unit == "o" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return str(n)


def _existing_dir(path: str | None) -> str:
    """Le dossier `path`, ou son premier parent qui existe, sinon le dossier courant."""
    if path:
        path = os.path.abspath(os.path.expanduser(path))
        while path and not os.path.isdir(path):
            parent = os.path.dirname(path)
            if parent == path:
                break
            path = parent
        if path and os.path.isdir(path):
            return path
    return os.getcwd()


class FileDialog(dialogs.Dialog):
    """Ouvrir (`mode` « open »), enregistrer (« save ») ou choisir un dossier (« dir »)."""

    def __init__(self, parent=None, mode: str = "open", title: str | None = None,
                 initialdir: str | None = None, initialfile: str | None = None,
                 filetypes=None, defaultextension: str | None = None):
        self.mode = mode
        self.types = parse_types(filetypes) or [("Tous", ["*"])]
        self.defaultextension = defaultextension or ""
        if initialfile and os.path.dirname(initialfile) and not initialdir:
            initialdir, initialfile = os.path.split(initialfile)
        self.dir = _existing_dir(initialdir)
        self.initialfile = os.path.basename(initialfile) if initialfile else ""
        self.pattern: list[str] | None = None        # motif tapé dans le nom (« *.hex »)
        self.sort_key, self.sort_reverse = "name", False
        self.rows: dict[str, tuple[str, bool]] = {}  # iid → (chemin, dossier ?)
        self.ok_text = OK_TEXTS[mode]
        super().__init__(parent, title or TITLES[mode])

    # ------------------------------------------------------------------ construction
    def body(self, master):
        p = theme.palette()
        master.columnconfigure(1, weight=1)
        master.rowconfigure(1, weight=1)
        top = ttk.Frame(master)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        theme.button(top, "Parent", self.go_up, kind="secondary-outline", icon="arrow-up",
                     glyph="↑", icon_only=True, tip="Dossier parent (Retour arrière)").pack(side="left")
        self.path_var = tk.StringVar(self, self.dir)
        self.path_entry = ttk.Entry(top, textvariable=self.path_var)
        self.path_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.path_entry.bind("<Return>", lambda _e: (self.navigate(self.path_var.get()), "break")[1])
        self.path_entry.bind("<KP_Enter>", lambda _e: (self.navigate(self.path_var.get()), "break")[1])

        # emplacements
        self.places = ttk.Treeview(master, show="tree", selectmode="browse", height=14)
        self.places.column("#0", width=170, stretch=False)
        self.places.grid(row=1, column=0, sticky="ns", padx=(0, 6))
        self.place_paths: dict[str, str] = {}
        self._fill_places()
        self.places.bind("<<TreeviewSelect>>", self._place_selected)

        # fichiers
        box = ttk.Frame(master)
        box.grid(row=1, column=1, sticky="nsew")
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(box, columns=("size", "date"), selectmode="browse", height=14)
        for col, text, width, anchor, stretch in (("#0", "Nom", 300, "w", True),
                                                  ("size", "Taille", 80, "e", False),
                                                  ("date", "Modifié", 130, "w", False)):
            key = {"#0": "name"}.get(col, col)
            self.tree.heading(col, text=text, anchor=anchor, command=lambda k=key: self.sort_by(k))
            self.tree.column(col, width=width, anchor=anchor, stretch=stretch)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.tag_configure("dir", foreground=p.accent)
        self.tree.bind("<<TreeviewSelect>>", self._row_selected)
        self.tree.bind("<Double-1>", self._row_activated)
        self.tree.bind("<Return>", lambda _e: (self._row_activated(), "break")[1])
        self.tree.bind("<BackSpace>", lambda _e: self.go_up())

        # nom, types, cachés, erreur
        bottom = ttk.Frame(master)
        bottom.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        bottom.columnconfigure(1, weight=1)
        ttk.Label(bottom, text="Dossier :" if self.mode == "dir" else "Nom :").grid(
            row=0, column=0, sticky="w", padx=(0, 6))
        self.name_var = tk.StringVar(self, self.initialfile)
        self.name_entry = ttk.Entry(bottom, textvariable=self.name_var)
        self.name_entry.grid(row=0, column=1, sticky="ew")
        self.type_var = tk.StringVar(self, self._type_label(0))
        self.type_box = ttk.Combobox(bottom, textvariable=self.type_var, state="readonly", width=34,
                                     values=[self._type_label(i) for i in range(len(self.types))])
        if self.mode != "dir":
            self.type_box.grid(row=0, column=2, sticky="e", padx=(6, 0))
        self.type_box.bind("<<ComboboxSelected>>", lambda _e: self._type_changed())
        self.hidden_var = tk.BooleanVar(self, False)
        ttk.Checkbutton(bottom, text="Fichiers cachés", variable=self.hidden_var,
                        command=self.refresh).grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.error = ttk.Label(bottom, text="", foreground=p.danger)
        self.error.grid(row=1, column=1, columnspan=2, sticky="e", pady=(4, 0))
        self.refresh()
        if self.initialfile:
            self.select(self.initialfile)
            self.name_var.set(self.initialfile)
        self.name_entry.select_range(0, "end")
        return self.name_entry

    def _type_label(self, i: int) -> str:
        label, pats = self.types[i]
        return f"{label} ({' '.join(pats)})"

    def _fill_places(self) -> None:
        self.places.delete(*self.places.get_children())
        self.place_paths.clear()
        places = [("Dossier courant", os.getcwd()), ("Dossier personnel", os.path.expanduser("~")),
                  ("Racine", os.path.abspath(os.sep))]
        recent = [(os.path.basename(d) or d, d) for d in RECENT_DIRS if os.path.isdir(d)]
        for label, path in places:
            self.place_paths[self.places.insert("", "end", text=label)] = path
        if recent:
            parent = self.places.insert("", "end", text="Récents", open=True)
            for label, path in recent:
                self.place_paths[self.places.insert(parent, "end", text=label)] = path

    # ------------------------------------------------------------------ navigation
    @property
    def patterns(self) -> list[str]:
        if self.pattern:
            return self.pattern
        i = self.type_box.current()
        return self.types[i if i >= 0 else 0][1]

    def navigate(self, path: str) -> bool:
        """Va au dossier `path` (relatif au dossier affiché) ; False s'il n'existe pas ou
        n'est pas lisible (dit en ligne, le dossier affiché reste)."""
        path = os.path.expanduser(path.strip())
        path = os.path.normpath(os.path.join(self.dir, path))
        if not os.path.isdir(path):
            self.error.configure(text=f"Dossier introuvable : {path}")
            self.path_var.set(self.dir)
            return False
        try:
            os.listdir(path)
        except OSError as exc:
            self.error.configure(text=f"Dossier illisible : {exc.strerror or exc}")
            self.path_var.set(self.dir)
            return False
        self.dir = path
        self.path_var.set(path)
        self.error.configure(text="")
        self.refresh()
        return True

    def go_up(self) -> None:
        self.navigate(os.path.dirname(self.dir) or self.dir)

    def entries(self) -> list[tuple[str, bool, int, float]]:
        """(nom, dossier ?, taille, date) du dossier affiché, filtrés et triés."""
        out = []
        hidden = self.hidden_var.get()
        try:
            it = list(os.scandir(self.dir))
        except OSError as exc:
            self.error.configure(text=f"Dossier illisible : {exc.strerror or exc}")
            return []
        pats = self.patterns
        for e in it:
            if not hidden and e.name.startswith("."):
                continue
            try:
                is_dir = e.is_dir()
                st = e.stat()
            except OSError:                  # lien cassé, fichier disparu
                continue
            if not is_dir and (self.mode == "dir" or not matches(e.name, pats)):
                continue
            out.append((e.name, is_dir, 0 if is_dir else st.st_size, st.st_mtime))
        key = {"name": lambda r: r[0].lower(), "size": lambda r: r[2], "date": lambda r: r[3]}[self.sort_key]
        out.sort(key=key, reverse=self.sort_reverse)
        out.sort(key=lambda r: not r[1])         # dossiers d'abord (tri stable)
        return out

    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        for name, is_dir, size, mtime in self.entries():
            iid = self.tree.insert("", "end", text=name + ("/" if is_dir else ""),
                                   values=("" if is_dir else human_size(size),
                                           time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))),
                                   tags=("dir",) if is_dir else ())
            self.rows[iid] = (os.path.join(self.dir, name), is_dir)

    def shown(self) -> list[str]:
        """Noms affichés, dans l'ordre (dossiers suivis de « / »)."""
        return [self.tree.item(i, "text") for i in self.tree.get_children()]

    def select(self, name: str) -> bool:
        """Sélectionne la ligne `name` (sans « / ») ; False si elle n'est pas affichée."""
        for iid, (path, _d) in self.rows.items():
            if os.path.basename(path) == name:
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self.tree.see(iid)
                return True
        return False

    def sort_by(self, key: str) -> None:
        self.sort_reverse = not self.sort_reverse if key == self.sort_key else False
        self.sort_key = key
        self.refresh()

    def _type_changed(self) -> None:
        self.pattern = None
        self.refresh()

    def _place_selected(self, _event=None) -> None:
        sel = self.places.selection()
        if sel and sel[0] in self.place_paths:
            self.navigate(self.place_paths[sel[0]])

    def _row_selected(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        path, is_dir = self.rows[sel[0]]
        if is_dir == (self.mode == "dir"):
            self.name_var.set(os.path.basename(path))

    def _row_activated(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        path, is_dir = self.rows[sel[0]]
        if is_dir:
            self.name_var.set("")
            self.navigate(path)
        else:
            self.name_var.set(os.path.basename(path))
            self.ok()

    # ------------------------------------------------------------------ résultat
    def _extension(self) -> str:
        """Extension ajoutée à un nom qui n'en a pas : celle du type choisi s'il n'en désigne
        qu'une (« *.info »), sinon `defaultextension`."""
        pats = self.patterns
        if len(pats) == 1 and pats[0].startswith("*.") and not any(c in pats[0][2:] for c in "*?["):
            return pats[0][1:]
        ext = self.defaultextension
        return ext if not ext or ext.startswith(".") else "." + ext

    def validate(self) -> bool:
        self.error.configure(text="")
        name = os.path.expanduser(self.name_var.get().strip())
        if self.mode == "dir":
            path = os.path.normpath(os.path.join(self.dir, name)) if name else self.dir
            if not os.path.isdir(path):
                self.error.configure(text=f"Dossier introuvable : {path}")
                return False
            self.result = path
            remember_dir(path)
            return True
        if not name:
            self.error.configure(text="Choisissez un fichier" if self.mode == "open" else "Donnez un nom")
            return False
        if any(c in os.path.basename(name) for c in "*?["):      # motif : filtre la liste
            head, pat = os.path.split(name)
            if head and not self.navigate(head):
                return False
            self.pattern = [pat]
            self.name_var.set("")
            self.refresh()
            return False
        path = os.path.normpath(os.path.join(self.dir, name))
        if os.path.isdir(path):
            self.name_var.set("")
            self.navigate(path)
            return False
        if self.mode == "open":
            if not os.path.isfile(path):
                self.error.configure(text=f"Fichier introuvable : {os.path.basename(path)}")
                return False
        else:
            if not os.path.splitext(path)[1] and self._extension():
                path += self._extension()
            folder = os.path.dirname(path)
            if not os.path.isdir(folder):
                self.error.configure(text=f"Dossier introuvable : {folder}")
                return False
            if os.path.exists(path):
                replace = dialogs.ask_yes_no("Remplacer le fichier",
                                             f"« {os.path.basename(path)} » existe déjà dans "
                                             f"{folder}.\nLe remplacer ?", parent=self)
                try:
                    self.grab_set()           # la boîte de confirmation a pris la saisie
                except tk.TclError:
                    pass
                if not replace:
                    return False
        self.result = path
        remember_dir(os.path.dirname(path))
        return True


def _ask(mode: str, parent=None, title=None, initialdir=None, initialfile=None, filetypes=None,
         defaultextension=None, **_ignored) -> str:
    return FileDialog(parent, mode, title, initialdir, initialfile, filetypes,
                      defaultextension).result or ""


def askopenfilename(**options) -> str:
    """Un fichier existant, ou "" (annulé). Paramètres de `tkinter.filedialog`."""
    return _ask("open", **options)


def asksaveasfilename(**options) -> str:
    """Un fichier à écrire (son dossier existe ; remplacement confirmé), ou ""."""
    return _ask("save", **options)


def askdirectory(**options) -> str:
    """Un dossier existant, ou ""."""
    return _ask("dir", **options)
