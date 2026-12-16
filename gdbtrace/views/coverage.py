"""COVerage.ListModule / ListFunc : couverture de code mesurée par la trace ETM.

Arbre fichiers → fonctions : état (ok / partiel / jamais, écrit en toutes lettres), part des
instructions exécutées, des issues de branchements vues, nombre d'entrées. La base s'accumule
d'exécution en exécution ; elle se remet à zéro, s'enregistre, se fusionne avec une campagne
enregistrée et s'exporte (HTML, LCOV, JSON). « Annoter Source et Désassemblage » colore les
lignes et les instructions (✔ ok, ½ partiel, ✘ jamais) et nomme l'issue manquante des
branchements.
"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk

from ..gui import filedialog
from ..gui.view_base import View
from ..trace.coverage import NEVER, OK, PARTIAL


def _bar(percent: float, width: int = 10) -> str:
    n = percent / 100 * width
    return "█" * int(n) + ("▌" if n - int(n) >= 0.5 else "")

MARK = {OK: "✔", PARTIAL: "½", NEVER: "✘"}


class CoverageView(View):
    title = "Couverture"
    kind = "coverage"

    def __init__(self, master, app, **kw):
        super().__init__(master, app, **kw)
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Button(bar, text="RàZ", width=5, command=self._reset).pack(side="left", padx=2)
        ttk.Button(bar, text="Charger…", command=self._load).pack(side="left")
        ttk.Button(bar, text="Enregistrer…", command=self._save).pack(side="left", padx=2)
        ttk.Button(bar, text="Exporter…", command=self._export).pack(side="left")
        # trace par tâche : la couverture d'une tâche, sur l'historique gardé de la trace
        from .trace import ALL_TASKS
        self.task_var = tk.StringVar(value=ALL_TASKS)
        self.task_box = ttk.Combobox(bar, textvariable=self.task_var, values=[ALL_TASKS],
                                     state="readonly", width=16)
        self.task_box.pack(side="right", padx=2)
        self.task_box.bind("<<ComboboxSelected>>", lambda _e: self._task_changed())
        ttk.Label(bar, text="Tâche :").pack(side="right")
        self._task_db = None              # (clé, base de la tâche)
        opts = ttk.Frame(self)
        opts.pack(fill="x")
        self.annotate_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Annoter Source et Désassemblage", variable=self.annotate_var,
                        command=self._toggle_annotate).pack(side="left", padx=2)
        self.hide_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Masquer les fonctions couvertes", variable=self.hide_var,
                        command=lambda: self.render(force=True)).pack(side="left", padx=8)
        self.info = ttk.Label(self, text="", anchor="w")
        self.info.pack(fill="x", padx=4, pady=(2, 0))
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        cols = [("status", "État", 78), ("pct", "Instr.", 62), ("bar", "", 70),
                ("n", "", 64), ("br", "Branches", 66), ("issues", "Issues", 58), ("entries", "Entrées", 60)]
        self.tree = ttk.Treeview(body, columns=[c[0] for c in cols], show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="Fichier / fonction")
        self.tree.column("#0", width=200, minwidth=120, stretch=True)
        for cid, label, width in cols:
            self.tree.heading(cid, text=label)
            self.tree.column(cid, width=width, stretch=False, anchor="w" if cid in ("status", "bar") else "e")
        self.tree.tag_configure("file", font=("TkDefaultFont", 9, "bold"))
        sb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        hb = ttk.Scrollbar(body, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sb.set, xscrollcommand=hb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        hb.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.tree.bind("<Double-1>", lambda _e: self._goto())
        self.tree.bind("<Return>", lambda _e: self._goto())
        self._loc: dict[str, tuple[str, int]] = {}
        self._gen = None
        app.trace.etm_listeners.append(self._on_new_trace)
        self.render(force=True)
        self.after(1000, self._tick)

    def apply_theme(self, p) -> None:
        for st, ink in ((OK, p.cov_ok_ink), (PARTIAL, p.cov_partial_ink), (NEVER, p.cov_never_ink)):
            self.tree.tag_configure(st, foreground=ink)

    def destroy(self) -> None:
        if self._on_new_trace in self.app.trace.etm_listeners:
            self.app.trace.etm_listeners.remove(self._on_new_trace)
        super().destroy()

    # ------------------------------------------------------------------ données
    @property
    def base_db(self):
        etm = self.app.trace.shown_etm
        return etm.cov if etm is not None else None

    @property
    def db(self):
        """Couverture affichée : celle de la trace, ou celle de la tâche choisie."""
        from .trace import ALL_TASKS
        base = self.base_db
        task = self.task_var.get()
        if base is None or task == ALL_TASKS:
            return base
        etm = self.app.trace.shown_etm
        key = (id(base), etm.generation, etm.events_total, task)
        if self._task_db is not None and self._task_db[0] == key:
            return self._task_db[1]
        from .trace import task_segments_of
        if task_segments_of(self.app) is None:  # en marche, décodage en cours : la dernière
            return self._task_db[1] if self._task_db is not None else base
        try:
            _segs, _name, parts = self.app.api._task_events(task, wait=False)
        except Exception as exc:  # noqa: BLE001 - dit, puis toute la trace
            self.app.status.set(f"trace par tâche : {exc}")
            self.task_var.set(ALL_TASKS)
            return base
        db = base.derived()
        for events, _index in parts:
            db.add(events)
        self._task_db = (key, db)
        return db

    def _update_tasks(self) -> None:
        """Liste « Tâche » d'après les segments de la trace (cible arrêtée)."""
        from .trace import ALL_TASKS, task_choices, task_segments_of
        names = task_choices(task_segments_of(self.app))
        self.task_box.configure(values=names)
        if self.task_var.get() not in names:
            self.task_var.set(ALL_TASKS)

    def _task_changed(self) -> None:
        self.render(force=True)

    def _on_new_trace(self) -> None:
        if not self.winfo_exists():
            return
        if self.trace_settling and self.base_db is not None:
            # capture continue ou décodage en retard : seul le résumé suit (reconstruire l'arbre
            # de milliers de fonctions à chaque paquet gèle le GUI) ; redessiné à la fin
            self._update_info()
            return
        self.render()
        if self.annotate_var.get():
            self._annotate_views()

    def refresh(self) -> None:
        if self.trace_settling and self.base_db is not None:
            self._update_info()
            return
        self._update_tasks()
        self.render()

    def on_program_changed(self) -> None:
        self._gen = None
        self.render(force=True)

    def _update_info(self) -> None:
        db, tm = self.db, self.app.trace
        # rien de décodé : dire d'où la trace devrait venir et pourquoi elle n'arrive pas
        if not tm.etm.stats["instructions"] or tm.etm_pending():
            src = tm.trace_status()
        else:
            src = tm.source_label()
        if not db.e and not db.n and not db.ready:
            # rien encore : un résumé à 0 % ne vaut pas de désassembler tout l'ELF ici
            self.info.configure(text=src)
            return
        if db is not self.base_db:
            src = f"tâche {self.task_var.get()}, historique gardé de la trace — {src}"
        self.info.configure(text=f"{db.summary()} — {src}")

    def _tick(self) -> None:
        """Tant que rien n'est décodé, l'état de la capture est suivi (connexion, octets)."""
        if not self.winfo_exists():
            return
        if self.db is not None and not self.app.trace.shown_etm.stats["instructions"]:
            self._update_info()
        self.after(1000, self._tick)

    def render(self, force: bool = False) -> None:
        db = self.db
        if db is None:
            self.info.configure(text="Pas de trace d'instructions : --etm-sim / --mtb-sim sous QEMU ; "
                                     "ETM par SWO, --trace / --trace-file ou --mtb sur matériel")
            self.tree.delete(*self.tree.get_children())
            return
        self._update_info()
        key = (id(db), db.generation, self.hide_var.get())
        if not force and key == self._gen:
            return
        self._gen = key
        if not db.e and not db.n:
            # aucune trace reçue : toutes les fonctions « jamais » en rouge induiraient en erreur
            self.tree.delete(*self.tree.get_children())
            self._loc.clear()
            return
        opened = {self.tree.item(i, "text") for i in self.tree.get_children() if self.tree.item(i, "open")}
        first = not self.tree.get_children()
        self.tree.delete(*self.tree.get_children())
        self._loc.clear()
        sym = self.app.symbols
        # fichiers du projet d'abord (même racine que la vue Fichiers), bibliothèques ensuite
        from .files import racine_projet
        mods = db.files()
        root = racine_projet(db.image.path, [m.path for m in mods])
        hint = (root or os.path.dirname(os.path.abspath(db.image.path))).rstrip(os.sep) + os.sep
        files = sorted(mods, key=lambda m: (not m.path.startswith(hint), m.path))
        for m in files:
            label = os.path.relpath(m.path, hint) if m.path.startswith(hint) else os.path.basename(m.path)
            fid = self.tree.insert("", "end", text=label, values=self._values(m, ""),
                                   tags=("file", m.status),
                                   open=label in opened or (first and m.path.startswith(hint)))
            for f in m.functions:
                if self.hide_var.get() and f.status == OK:
                    continue
                iid = self.tree.insert(fid, "end", text=f.name, values=self._values(f, f.entries),
                                       tags=(f.status,))
                le = sym.line_at(f.start) if sym else None
                if le is not None:
                    self._loc[iid] = (le.file, le.line)

    @staticmethod
    def _values(c, entries) -> tuple:
        br = f"{c.branch_percent:.0f} %" if c.branch_percent is not None else "—"
        issues = f"{c.outcomes}/{2 * c.branches}" if c.branches else ""
        return (f"{MARK[c.status]} {c.status}", f"{c.percent:.1f} %", _bar(c.percent, 6),
                f"{c.covered}/{c.instrs}", br, issues, entries)

    # ------------------------------------------------------------------ actions
    def _goto(self) -> None:
        loc = self._loc.get(self.tree.focus())
        if loc:
            if not self.annotate_var.get():
                self.annotate_var.set(True)
                self._toggle_annotate()
            self.app.show_source(*loc)

    def _reset(self) -> None:
        from .trace import ALL_TASKS
        self.task_var.set(ALL_TASKS)              # la couverture cumulée de la trace
        if self.db is not None:
            self.db.reset()
            self.render(force=True)
            self._annotate_views()

    def _load(self) -> None:
        from .trace import ALL_TASKS
        self.task_var.set(ALL_TASKS)              # fusionnée dans la couverture cumulée
        if self.db is None:
            return
        path = filedialog.askopenfilename(title="Ajouter une couverture enregistrée",
                                          filetypes=[("Couverture gdbtrace", "*.json"), ("Tous", "*")])
        if path:
            self.app.safe(self.db.load, path)
            self.render(force=True)
            self._annotate_views()

    def _save(self) -> None:
        if self.db is None:
            return
        path = filedialog.asksaveasfilename(title="Enregistrer la couverture", defaultextension=".json",
                                            filetypes=[("Couverture gdbtrace", "*.json")])
        if path:
            self.app.safe(self.db.save, path)
            self.app.status.set(f"Couverture enregistrée : {path}")

    def _export(self) -> None:
        if self.db is None:
            return
        path = filedialog.asksaveasfilename(
            title="Exporter la couverture", defaultextension=".html",
            filetypes=[("Rapport HTML", "*.html"), ("LCOV (genhtml, CI)", "*.info"),
                       ("Base gdbtrace", "*.json")])
        if path:
            self.export(path)

    def export(self, path: str) -> None:
        from ..trace.coverage_report import export
        tm = self.app.trace
        note = tm.source_label()
        if self.db is not self.base_db:
            note += f", tâche {self.task_var.get()} (historique gardé de la trace)"
        fmt = self.app.safe(export, self.db, path, note)
        if fmt:
            self.app.status.set(f"Couverture exportée ({fmt}) : {path}")

    # ------------------------------------------------------------------ annotation
    def _toggle_annotate(self) -> None:
        self.app.coverage_in_source = self.annotate_var.get()
        self._annotate_views()

    def _annotate_views(self) -> None:
        from .code import DisasmView, SourceView
        for v in self.app.views.views:
            if isinstance(v, SourceView):
                self.app.safe(v._decorate)
            elif isinstance(v, DisasmView):
                self.app.safe(v._decorate, v._pc)

    def get_state(self) -> dict:
        return {"annotate": self.annotate_var.get(), "hide": self.hide_var.get(),
                "task": self.task_var.get()}

    def set_state(self, state: dict) -> None:
        from .trace import ALL_TASKS
        self.task_var.set(state.get("task", ALL_TASKS))
        self.annotate_var.set(state.get("annotate", False))
        self.hide_var.set(state.get("hide", False))
        self.app.coverage_in_source = self.annotate_var.get()
