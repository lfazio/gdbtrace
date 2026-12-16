"""Raccourcis clavier configurables (jalon 33, Affichage › Raccourcis clavier…).

`ShortcutsDialog` : les commandes du registre (`gui/commands.py`) avec leur raccourci, un
filtre, « Modifier… » (double-clic, Entrée), « Retirer », « Par défaut », « Tout réinitialiser » ;
les changements portent sur une copie, appliquée par OK (`Commands.set_keys` : menus, liaisons,
infobulles). Un raccourci pris par une autre commande : la question est posée, l'autre le perd.

`CaptureDialog` : « Appuyez sur la combinaison » ; Échap annule, Suppr ou Retour arrière
retire le raccourci, Entrée seule n'en fait pas un. Ses touches ne vont pas aux liaisons
globales (« break ») : F5 pendant la capture ne lance pas Go.

Les écarts aux défauts sont enregistrés dans le layout (`"raccourcis"`, `Commands.overrides`).
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from . import dialogs, theme
from .commands import Commands, ShortcutError, check, from_event


class CaptureDialog(dialogs.Dialog):
    """Saisie d'une combinaison de touches ; `result` : le raccourci, "" (aucun) ou None."""

    def __init__(self, parent, label: str, current: str):
        self.label, self.current = label, current
        super().__init__(parent, "Raccourci")

    def body(self, master):
        p = theme.palette()
        ttk.Label(master, text=f"Appuyez sur la combinaison pour « {self.label} »",
                  wraplength=420, justify="left").pack(anchor="w")
        ttk.Label(master, text="Échap : annuler · Suppr : aucun raccourci",
                  foreground=p.muted).pack(anchor="w", pady=(2, 8))
        self.shown = ttk.Label(master, text=self.current or "(aucun)",
                               font=("TkDefaultFont", 14, "bold"), anchor="center")
        self.shown.pack(fill="x", pady=4)
        self.error = ttk.Label(master, text="", foreground=p.danger, wraplength=420,
                               justify="left")
        self.error.pack(anchor="w")
        self.bind("<KeyPress>", self.key_pressed)
        for seq in ("<Delete>", "<BackSpace>"):
            self.bind(seq, lambda _e: (self.clear(), "break")[1])
        return None                     # la boîte elle-même prend le focus (toutes les touches)

    def key_pressed(self, event) -> str:
        key = from_event(event)
        if key is None:                 # modificateur seul : on attend la touche
            return "break"
        try:
            self.result = check(key)
        except ShortcutError as exc:
            self.shown.configure(text=key)
            self.error.configure(text=str(exc))
            self.result = None
            return "break"
        self.shown.configure(text=self.result)
        self.error.configure(text="")
        self.after_idle(self.ok)
        return "break"

    def clear(self) -> None:
        self.result = ""
        self.ok()

    def validate(self) -> bool:
        if self.result is None:
            self.error.configure(text="Appuyez sur une combinaison (Ctrl, Alt ou une touche F1 à F35)")
            return False
        return True


class ShortcutsDialog(dialogs.Dialog):
    """Tableau des raccourcis ; OK les applique au registre."""

    def __init__(self, parent, commands: Commands):
        self.commands = commands
        self.keys = {c.id: commands.key(c.id) for c in commands}
        self.applied = False
        super().__init__(parent, "Raccourcis clavier")

    def body(self, master):
        p = theme.palette()
        top = ttk.Frame(master)
        top.pack(fill="x")
        ttk.Label(top, text="Filtre :").pack(side="left")
        self.filter_var = tk.StringVar(self, "")
        entry = ttk.Entry(top, textvariable=self.filter_var, width=30)
        entry.pack(side="left", padx=(4, 0))
        entry.bind("<KeyRelease>", lambda _e: self.render())
        ttk.Label(top, text="en couleur : modifié", foreground=p.accent).pack(side="right")
        box = ttk.Frame(master)
        box.pack(fill="both", expand=True, pady=(6, 0))
        self.tree = ttk.Treeview(box, columns=("cat", "key"), selectmode="browse", height=18)
        for col, text, width, stretch in (("#0", "Commande", 320, True), ("cat", "Menu", 110, False),
                                          ("key", "Raccourci", 120, False)):
            self.tree.heading(col, text=text, anchor="w")
            self.tree.column(col, width=width, stretch=stretch)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.tag_configure("changed", foreground=p.accent)
        self.tree.bind("<Double-1>", lambda _e: self.edit())
        self.tree.bind("<Return>", lambda _e: (self.edit(), "break")[1])
        side = ttk.Frame(box, padding=(8, 0, 0, 0))
        side.pack(side="left", fill="y")
        for text, fn, kind in (("Modifier…", self.edit, "primary"),
                               ("Retirer", lambda: self.assign(self.selected(), ""), "secondary-outline"),
                               ("Par défaut", self.default, "secondary-outline"),
                               ("Tout réinitialiser", self.reset_all, "secondary-outline")):
            dialogs.button(side, text, fn, kind, width=16).pack(fill="x", pady=(0, 4))
        self.render()
        return entry

    # ------------------------------------------------------------------ tableau
    def render(self) -> None:
        sel = self.selected()
        text = self.filter_var.get().strip().lower()
        self.tree.delete(*self.tree.get_children())
        for c in self.commands:
            key = self.keys[c.id]
            if text and text not in c.label.lower() and text not in c.category.lower() \
                    and text not in key.lower():
                continue
            self.tree.insert("", "end", iid=c.id, text=c.label, values=(c.category, key),
                             tags=("changed",) if key != c.key else ())
        if sel and self.tree.exists(sel):
            self.tree.selection_set(sel)
            self.tree.see(sel)

    def selected(self) -> str | None:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def select(self, id: str) -> None:
        self.filter_var.set("")
        self.render()
        self.tree.selection_set(id)
        self.tree.see(id)

    # ------------------------------------------------------------------ actions
    def edit(self) -> None:
        id = self.selected()
        if id is None:
            return
        key = CaptureDialog(self, self.commands.get(id).label, self.keys[id]).result
        self._regrab()
        if key is not None:
            self.assign(id, key)

    def assign(self, id: str | None, key: str) -> bool:
        """Donne `key` à `id` dans la copie ; pris par une autre commande : la question est
        posée (Non : rien ne change)."""
        if id is None:
            return False
        try:
            key = check(key)
        except ShortcutError as exc:
            dialogs.show_error("Raccourci refusé", str(exc), parent=self)
            self._regrab()
            return False
        other = next((i for i, k in self.keys.items() if key and k == key and i != id), None)
        if other is not None:
            ok = dialogs.ask_yes_no("Raccourci déjà pris",
                                    f"« {key} » est le raccourci de « {self.commands.get(other).label} ».\n"
                                    f"Le donner à « {self.commands.get(id).label} » ?", parent=self)
            self._regrab()
            if not ok:
                return False
            self.keys[other] = ""
        self.keys[id] = key
        self.render()
        return True

    def default(self) -> None:
        id = self.selected()
        if id is not None:
            self.assign(id, self.commands.default(id))

    def reset_all(self) -> None:
        self.keys = {c.id: c.key for c in self.commands}
        self.render()

    def _regrab(self) -> None:
        try:
            self.grab_set()             # une boîte par-dessus a pris la saisie
        except tk.TclError:
            pass

    def apply(self) -> None:
        self.commands.set_keys(self.keys)
        self.applied = True
