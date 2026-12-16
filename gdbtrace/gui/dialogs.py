"""Boîtes de dialogue thémées (jalon 32) : celles de `simpledialog` et `messagebox` sont des
widgets tk classiques qui ignorent le thème (fond clair en sombre, boutons d'un autre âge).

`Dialog` garde le contrat de `simpledialog.Dialog` : `body(master)` construit le contenu et rend
le widget qui prend le focus, `validate()` refuse la saisie (la boîte reste ouverte),
`apply()` range le résultat ; la construction attend la fermeture (modale). Entrée = OK,
Échap = Annuler. Les fonctions `ask_string`, `ask_integer`, `ask_yes_no`, `ask_yes_no_cancel`,
`show_error`, `show_info` remplacent celles de tkinter, mêmes paramètres.

`Dialog.current` : la boîte ouverte (les tests la pilotent par `after`, puis `ok()` /
`cancel()`). Sélecteurs de fichiers : `gui/filedialog.py` (même contrat).
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from . import theme


def button(master, text: str, command, kind: str | None = None, **kw) -> ttk.Button:
    """Bouton ttk, au style du thème (`kind` : primary, secondary, danger…, suffixe -outline)."""
    return theme.button(master, text, command, kind=kind, **kw)


class Dialog(theme.Toplevel):
    """Boîte modale thémée, au contrat de `simpledialog.Dialog`."""

    #: la boîte ouverte en ce moment (la plus récente), ou None
    current: "Dialog | None" = None
    ok_text = "OK"
    cancel_text = "Annuler"

    def __init__(self, parent: tk.Misc | None, title: str | None = None):
        parent = parent or tk._default_root  # type: ignore[attr-defined]
        super().__init__(parent)
        self.withdraw()
        self.parent = parent
        self.result = None
        if title:
            self.title(title)
        if parent is not None and parent.winfo_viewable():
            self.transient(parent.winfo_toplevel())
        frame = ttk.Frame(self, padding=(14, 12, 14, 6))
        self.initial_focus = self.body(frame)
        frame.pack(fill="both", expand=True)
        self.buttonbox()
        if self.initial_focus is None:
            self.initial_focus = self
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self._place()
        self.deiconify()
        self.initial_focus.focus_set()
        previous, Dialog.current = Dialog.current, self
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:          # fenêtre pas encore visible (gestionnaire de fenêtres lent)
            pass
        try:
            self.wait_window(self)
        finally:
            Dialog.current = previous

    # ------------------------------------------------------------------ à surcharger
    def body(self, master: tk.Misc) -> tk.Misc | None:
        """Contenu de la boîte ; rend le widget qui prend le focus."""
        return None

    def validate(self) -> bool:
        return True

    def apply(self) -> None:
        pass

    def buttonbox(self) -> None:
        box = ttk.Frame(self, padding=(14, 6, 14, 12))
        box.pack(fill="x")
        button(box, self.cancel_text, self.cancel, "secondary-outline", width=10).pack(side="right")
        button(box, self.ok_text, self.ok, "primary", width=10).pack(side="right", padx=(0, 6))
        self.bind("<Return>", self.ok)
        self.bind("<KP_Enter>", self.ok)
        self.bind("<Escape>", self.cancel)

    # ------------------------------------------------------------------ actions
    def ok(self, _event=None) -> None:
        if not self.validate():
            self.initial_focus.focus_set()
            return
        self.withdraw()
        self.update_idletasks()
        try:
            self.apply()
        finally:
            self.cancel()

    def cancel(self, _event=None) -> None:
        if self.parent is not None:
            try:
                self.parent.focus_set()
            except tk.TclError:
                pass
        self.destroy()

    def _place(self) -> None:
        """Centrée sur la fenêtre de l'appelant (ou sur l'écran)."""
        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        top = self.parent.winfo_toplevel() if self.parent is not None else None
        if top is not None and top.winfo_viewable():
            x = top.winfo_rootx() + (top.winfo_width() - w) // 2
            y = top.winfo_rooty() + (top.winfo_height() - h) // 3
        else:
            x = (self.winfo_screenwidth() - w) // 2
            y = (self.winfo_screenheight() - h) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")


class _AskDialog(Dialog):
    """Une ligne de saisie : texte, ou entier (bornes facultatives)."""

    def __init__(self, title, prompt, initialvalue=None, parent=None, kind=str,
                 minvalue=None, maxvalue=None):
        self.prompt, self.initial, self.kind = prompt, initialvalue, kind
        self.minvalue, self.maxvalue = minvalue, maxvalue
        super().__init__(parent, title)

    def body(self, master):
        ttk.Label(master, text=self.prompt, justify="left", wraplength=460).pack(anchor="w")
        self.var = tk.StringVar(self, "" if self.initial is None else str(self.initial))
        self.entry = ttk.Entry(master, textvariable=self.var, width=44)
        self.entry.pack(fill="x", pady=(6, 0))
        self.error = ttk.Label(master, text="", foreground=theme.palette().danger)
        self.error.pack(anchor="w")
        self.entry.select_range(0, "end")
        return self.entry

    def validate(self) -> bool:
        text = self.var.get()
        if self.kind is int:
            try:
                value = int(text.strip(), 0)
            except ValueError:
                self.error.configure(text="Un nombre entier, s'il vous plaît")
                return False
            if self.minvalue is not None and value < self.minvalue or \
                    self.maxvalue is not None and value > self.maxvalue:
                self.error.configure(text=f"Entre {self.minvalue} et {self.maxvalue}")
                return False
            self.result = value
        else:
            self.result = text
        return True


class _ChoiceDialog(Dialog):
    """Un choix dans une liste (double-clic ou Entrée : OK)."""

    def __init__(self, title, prompt, choices, parent=None, initial=0):
        self.prompt, self.choices, self.initial = prompt, list(choices), initial
        super().__init__(parent, title)

    def body(self, master):
        ttk.Label(master, text=self.prompt, justify="left", wraplength=520).pack(anchor="w")
        self.listbox = theme.Listbox(master, height=min(12, max(3, len(self.choices))), width=72,
                                     exportselection=False, activestyle="none")
        self.listbox.pack(fill="both", expand=True, pady=(6, 0))
        for c in self.choices:
            self.listbox.insert("end", c)
        if self.choices:
            i = min(max(self.initial, 0), len(self.choices) - 1)
            self.listbox.selection_set(i)
            self.listbox.activate(i)
            self.listbox.see(i)
        self.listbox.bind("<Double-1>", self.ok)
        return self.listbox

    def validate(self) -> bool:
        sel = self.listbox.curselection()
        if not sel:
            return False
        self.result = int(sel[0])
        return True


class _MessageDialog(Dialog):
    """Message et boutons (OK ; Oui / Non ; Oui / Non / Annuler)."""

    ICONS = {"error": ("✖", "danger"), "info": ("ℹ", "info"), "question": ("?", "accent")}

    def __init__(self, title, message, parent=None, icon="info", buttons=("OK",), default=0):
        self.message, self.icon, self.buttons, self.default = message, icon, buttons, default
        self.choice: int | None = None
        super().__init__(parent, title)

    def body(self, master):
        glyph, token = self.ICONS[self.icon]
        ttk.Label(master, text=glyph, foreground=getattr(theme.palette(), token),
                  font=("TkDefaultFont", 20, "bold")).pack(side="left", anchor="n", padx=(0, 12))
        ttk.Label(master, text=self.message, justify="left", wraplength=440).pack(
            side="left", fill="both", expand=True)
        return None

    def buttonbox(self) -> None:
        box = ttk.Frame(self, padding=(14, 6, 14, 12))
        box.pack(fill="x")
        widgets = []
        for i, text in reversed(list(enumerate(self.buttons))):
            b = button(box, text, lambda i=i: self.choose(i),
                       "primary" if i == self.default else "secondary-outline", width=10)
            b.pack(side="right", padx=(6, 0))
            widgets.append(b)
        self.initial_focus = widgets[len(widgets) - 1 - self.default]
        self.bind("<Return>", lambda _e: self.choose(self.default))
        self.bind("<KP_Enter>", lambda _e: self.choose(self.default))
        self.bind("<Escape>", lambda _e: self.cancel())

    def choose(self, i: int) -> None:
        self.choice = i
        self.cancel()


def ask_string(title: str, prompt: str, initialvalue: str | None = None,
               parent: tk.Misc | None = None) -> str | None:
    """Une ligne de texte, ou None (annulé)."""
    return _AskDialog(title, prompt, initialvalue, parent).result


def ask_integer(title: str, prompt: str, initialvalue: int | None = None,
                parent: tk.Misc | None = None, minvalue: int | None = None,
                maxvalue: int | None = None) -> int | None:
    """Un entier (décimal, 0x…), ou None (annulé)."""
    return _AskDialog(title, prompt, initialvalue, parent, int, minvalue, maxvalue).result


def ask_choice(title: str, prompt: str, choices, parent: tk.Misc | None = None,
               initial: int = 0) -> int | None:
    """Index de l'élément choisi dans `choices` (libellés), ou None (annulé)."""
    return _ChoiceDialog(title, prompt, choices, parent, initial).result


def ask_yes_no(title: str, message: str, parent: tk.Misc | None = None) -> bool:
    return _MessageDialog(title, message, parent, "question", ("Oui", "Non")).choice == 0


def ask_yes_no_cancel(title: str, message: str, parent: tk.Misc | None = None) -> bool | None:
    """True (Oui), False (Non) ou None (Annuler, Échap, fenêtre fermée)."""
    choice = _MessageDialog(title, message, parent, "question", ("Oui", "Non", "Annuler")).choice
    return {0: True, 1: False}.get(choice)


def show_error(title: str, message: str, parent: tk.Misc | None = None) -> None:
    _MessageDialog(title, message, parent, "error")


def show_info(title: str, message: str, parent: tk.Misc | None = None) -> None:
    _MessageDialog(title, message, parent, "info")
