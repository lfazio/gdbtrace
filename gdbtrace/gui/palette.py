"""Palette de commandes (jalon 33, Ctrl+Maj+P par défaut, Affichage › Palette de commandes…) :
une ligne de saisie et la liste de ce qui y répond, au clavier.

Sans préfixe : les commandes du registre (`gui/commands.py` : menus, vues « Vue : Registres »,
thèmes…), les configurations et ELF récents. `@` : les symboles de l'ELF (`symbol_rows`, sans
gdb) ; une fonction ouvre sa source (sinon son désassemblage, cible arrêtée), une variable va
dans la vue Watch. Correspondance floue (`commands.fuzzy`) ; requête vide : commandes récentes
d'abord. Haut / Bas : sélection, Entrée : exécuter, Échap ou clic ailleurs : fermer.

`CommandPalette.current` : la palette ouverte (une seule à la fois ; les tests la pilotent).
"""
from __future__ import annotations

import os
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Any, Callable

from . import theme
from .commands import fuzzy

MAX_ROWS = 50


@dataclass
class Item:
    label: str
    category: str
    detail: str                         # raccourci, ou fichier:ligne / adresse d'un symbole
    action: Callable[[], Any]
    command: str | None = None          # identifiant du registre (commandes récentes)


class CommandPalette(theme.Toplevel):
    current: "CommandPalette | None" = None

    def __init__(self, app):
        super().__init__(app.root)
        self.withdraw()
        self.app = app
        self.title("Palette de commandes")
        self.transient(app.root)
        self.items: list[Item] = []
        self._query = None
        p = app.palette
        frame = ttk.Frame(self, padding=8)
        frame.pack(fill="both", expand=True)
        self.query_var = tk.StringVar(self, "")
        self.entry = ttk.Entry(frame, textvariable=self.query_var, width=70)
        self.entry.pack(fill="x")
        self.hint = ttk.Label(frame, text="@ : symboles de l'ELF · Entrée : exécuter · Échap : fermer",
                              foreground=p.muted)
        self.hint.pack(anchor="w", pady=(2, 4))
        box = ttk.Frame(frame)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=("cat", "detail"), show="tree", selectmode="browse",
                                 height=14)
        self.tree.column("#0", width=380, stretch=True)
        self.tree.column("cat", width=110, stretch=False)
        self.tree.column("detail", width=150, stretch=False, anchor="e")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.tag_configure("recent", foreground=p.accent)
        self._trace = self.query_var.trace_add("write", lambda *_a: self.update_results())
        for w in (self.entry, self.tree):
            w.bind("<Down>", lambda _e: (self.move(1), "break")[1])
            w.bind("<Up>", lambda _e: (self.move(-1), "break")[1])
            w.bind("<Next>", lambda _e: (self.move(10), "break")[1])
            w.bind("<Prior>", lambda _e: (self.move(-10), "break")[1])
            w.bind("<Return>", lambda _e: (self.run_selected(), "break")[1])
            w.bind("<KP_Enter>", lambda _e: (self.run_selected(), "break")[1])
        self.tree.bind("<Double-1>", lambda _e: self.run_selected())
        self.bind("<Escape>", lambda _e: self.close())
        self.bind("<FocusOut>", lambda _e: self.after(80, self._maybe_close))
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.update_results()
        self._place()
        self.deiconify()
        self.lift()
        self.entry.focus_force()
        CommandPalette.current = self

    # ------------------------------------------------------------------ fenêtre
    def _place(self) -> None:
        self.update_idletasks()
        root = self.app.root
        w = self.winfo_reqwidth()
        x = root.winfo_rootx() + max(0, (root.winfo_width() - w) // 2)
        y = root.winfo_rooty() + 40
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _maybe_close(self) -> None:
        """Clic ailleurs : la palette se ferme (pas quand le focus passe de la saisie à la liste)."""
        try:
            focus = self.focus_get()
        except (tk.TclError, KeyError):
            focus = None
        if not self.winfo_exists():
            return
        if focus is None or focus.winfo_toplevel() is not self:
            self.close()

    def close(self) -> None:
        if CommandPalette.current is self:
            CommandPalette.current = None
        try:
            self.query_var.trace_remove("write", self._trace)   # la trace retiendrait la palette
        except (tk.TclError, ValueError):
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ résultats
    def candidates(self, query: str) -> list[Item]:
        if query.startswith("@"):
            return self._symbols(query[1:].strip())
        app = self.app
        cmds = app.commands
        items = [Item(c.label, c.category, cmds.key(c.id), lambda i=c.id: cmds.run(i), c.id)
                 for c in cmds]
        for path in app.recent_configs:
            items.append(Item(f"Configuration récente : {os.path.basename(path)}", "Récents",
                              os.path.dirname(path), lambda p=path: app.open_config(p)))
        for path in app.recent_elfs:
            items.append(Item(f"ELF récent : {os.path.basename(path)}", "Récents",
                              os.path.dirname(path), lambda p=path: app.open_elf(p)))
        if not query.strip():
            order = {id: i for i, id in enumerate(cmds.recent)}
            recent = sorted((it for it in items if it.command in order), key=lambda it: order[it.command])
            return recent + [it for it in items if it.command not in order]
        scored = []
        for n, it in enumerate(items):
            s = fuzzy(query, it.label)
            if s is None:
                s = fuzzy(query, f"{it.category} {it.label}")
                s = None if s is None else s - 50
            if s is not None:
                scored.append((-s, n, it))
        scored.sort(key=lambda t: (t[0], t[1]))
        return [it for _s, _n, it in scored]

    def _symbols(self, pattern: str) -> list[Item]:
        from ..core.symbols import symbol_rows
        app = self.app
        if app.symbols is None:
            return [Item("Pas de symboles : programme non chargé", "Symboles", "", lambda: None)]
        rows = symbol_rows(app.symbols, pattern)
        syms = app.symbols
        if not syms.definitions_ready and not getattr(self, "_indexing", False):
            self._indexing = True                  # lieux des variables : index DWARF en fond
            app.pump.background(syms.definitions, then=lambda _d: self._refresh_rows())
        low = pattern.lower()
        rows.sort(key=lambda r: (not r["nom"].lower().startswith(low), len(r["nom"]), r["nom"].lower()))
        items = []
        for r in rows[:MAX_ROWS]:
            if r["genre"] == "fonction":
                where = f"{os.path.basename(r['fichier'])}:{r['ligne']}" if r["fichier"] else f"{r['adresse']:#x}"
                items.append(Item(r["nom"], "fonction", where, lambda r=r: self._open_function(r)))
            else:
                where = f"{r['adresse']:#x}"
                if syms.definitions_ready:
                    d = next((d for d in syms.definition(r["nom"]) if d.kind == "variable"), None)
                    if d is not None:
                        where = f"{os.path.basename(d.file)}:{d.line}  {where}"
                items.append(Item(r["nom"], "variable", where,
                                  lambda r=r: app.add_watch(r["nom"])))
        return items

    def _refresh_rows(self) -> None:
        """Index des définitions prêt : la liste montrée reprend les lieux des variables."""
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._query = None
        self.update_results()

    def _open_function(self, r: dict) -> None:
        app = self.app
        if r["fichier"]:
            app.show_source(r["fichier"], r["ligne"])
            return
        from ..views.code import DisasmView
        if app.session is None or app.session.state != "stopped":
            app.status.set(f"{r['nom']} : pas de source ; désassemblage, cible arrêtée")
            return
        v = app.views.show(DisasmView, "code")
        v.addr_var.set(f"{r['adresse']:#x}")
        app.safe(v._goto)

    def update_results(self) -> None:
        query = self.query_var.get()
        if query == self._query:
            return
        self._query = query
        self.items = self.candidates(query)[:MAX_ROWS]
        recent = set(self.app.commands.recent) if not query.strip() else set()
        self.tree.delete(*self.tree.get_children())
        for i, it in enumerate(self.items):
            self.tree.insert("", "end", iid=str(i), text=it.label, values=(it.category, it.detail),
                             tags=("recent",) if it.command in recent else ())
        if self.items:
            self.tree.selection_set("0")
            self.tree.see("0")

    def labels(self) -> list[str]:
        """Libellés affichés, dans l'ordre (tests)."""
        return [it.label for it in self.items]

    def move(self, delta: int) -> None:
        if not self.items:
            return
        sel = self.tree.selection()
        i = int(sel[0]) if sel else -1
        i = max(0, min(len(self.items) - 1, i + delta))
        self.tree.selection_set(str(i))
        self.tree.see(str(i))

    def run_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        item = self.items[int(sel[0])]
        self.close()
        # après la fermeture : une boîte ouverte par la commande n'a pas la palette pour parent
        self.app.root.after_idle(lambda: self.app.safe(item.action))
