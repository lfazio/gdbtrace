"""Trace.List / couverture : trace d'instructions ETM (capture TPIU ou ETM simulé sous QEMU).

Onglets :
- Listing : les dernières instructions exécutées avant l'arrêt, avec fonction, désassemblage
  et ligne source ; exceptions et retours intercalés ;
- Appels : flot des appels/retours/exceptions, indenté par profondeur ;
La couverture de code a sa propre vue (views/coverage.py).

Trace par tâche (trace/tasksegments.py) : quand le journal des tâches du firmware s'aligne sur
la trace, colonne Tâche du listing, filtre « Tâche » (les dernières instructions de la tâche)
et changements de tâche marqués dans l'onglet Appels.
"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk

from ..trace.etm.listing import export_csv, find_rows, listing_rows
from ..gui import filedialog
from ..gui.view_base import View, insert_rows
from .profile import _source_line

FLOW_ICONS = {"call": "→", "return": "←", "exception": "⚡", "exc-return": "↩", "start": "•",
              "branch": "↷", "gap": "┄"}
ALL_TASKS = "Toutes"


def task_segments_of(app):
    """Segments de tâche de la trace affichée (fil du GUI, cible arrêtée, journal relu), ou
    None : trace non découpée (pas de journal, autre cœur, cible en marche, décodage en
    cours, alignement refusé)."""
    api = getattr(app, "api", None)
    session = getattr(app, "session", None)
    if api is None or session is None or session.state != "stopped" \
            or app.trace.task_trace_reason() is not None:
        return None
    try:
        found = api._task_segments(required=False, wait=False)
    except Exception:  # noqa: BLE001 - la trace par tâche n'est qu'un complément
        return None
    return found[0] if found and found[0].labelled else None


def task_choices(segs) -> list[str]:
    """Valeurs d'une liste « Tâche » : Toutes, les tâches connues, puis « ? » / « — »."""
    if segs is None:
        return [ALL_TASKS]
    return [ALL_TASKS, *segs.names(),
            *sorted({sg.name for sg in segs.segments if not sg.known})]


class TraceView(View):
    title = "Trace"
    kind = "trace"

    def __init__(self, master, app, **kw):
        super().__init__(master, app, **kw)
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Label(bar, text="Dernières :").pack(side="left")
        self.count_var = tk.StringVar(value="2000")
        e = ttk.Entry(bar, textvariable=self.count_var, width=7)
        e.pack(side="left", padx=2)
        e.bind("<Return>", lambda _e: self.render(force=True))
        ttk.Button(bar, text="Rafraîchir", command=lambda: self.render(force=True)).pack(side="left", padx=2)
        ttk.Button(bar, text="Effacer", command=self._clear).pack(side="left")
        # fenêtre plus ancienne (aller à un index lointain : appel le plus long d'une distribution)
        self.offset = 0
        self.end_button = ttk.Button(bar, text="Fin", width=4, command=self._to_end)
        self.info = ttk.Label(bar, text="")
        self.info.pack(side="left", padx=6)

        ttk.Button(bar, text="Exporter…", command=self._export).pack(side="right")
        # trace par tâche : filtre (les dernières instructions de la tâche choisie)
        self.task_var = tk.StringVar(value=ALL_TASKS)
        self.task_box = ttk.Combobox(bar, textvariable=self.task_var, state="readonly", width=16,
                                     values=[ALL_TASKS])
        self.task_box.pack(side="right", padx=(2, 8))
        self.task_box.bind("<<ComboboxSelected>>", lambda _e: self._task_changed())
        ttk.Label(bar, text="Tâche :").pack(side="right")
        self.segments = None              # TaskSegments de la trace affichée, ou None
        find = ttk.Frame(self)
        find.pack(fill="x")
        ttk.Label(find, text="Chercher :").pack(side="left")
        self.find_var = tk.StringVar(value="")
        fe = ttk.Entry(find, textvariable=self.find_var, width=28)
        fe.pack(side="left", padx=2)
        fe.bind("<Return>", lambda _e: self.find_next(1))
        self.find_entry = fe
        ttk.Button(find, text="◀", width=3, command=lambda: self.find_next(-1)).pack(side="left")
        ttk.Button(find, text="▶", width=3, command=lambda: self.find_next(1)).pack(side="left")
        ttk.Button(find, text="Tout trouver", command=self.find_all).pack(side="left", padx=2)
        ttk.Button(find, text="Retour ici", command=self._replay_here).pack(side="left", padx=(8, 2))
        self.find_info = ttk.Label(find, text="adresse, fonction, « exception SysTick », texte")
        self.find_info.pack(side="left", padx=6)

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        f_list, f_flow = ttk.Frame(self.tabs), ttk.Frame(self.tabs)
        self.tabs.add(f_list, text="Listing")
        self.tabs.add(f_flow, text="Appels")
        # « task » en dernier dans les valeurs (index des autres inchangés), montrée en premier
        self.listing = self._tree(f_list, [("addr", "Adresse", 80), ("func", "Fonction", 150),
                                           ("instr", "Instruction", 200), ("src", "Source", 300),
                                           ("task", "Tâche", 90)],
                                  ("#", 70), stretch="src")
        self.listing["displaycolumns"] = ("addr", "func", "instr", "src")
        self.listing.bind("<Double-1>", lambda _e: self._goto(self.listing))
        self.flow = self._tree(f_flow, [("func", "Fonction", 320), ("addr", "Adresse", 90)],
                               ("#", 70), stretch="func")
        self.flow.bind("<Double-1>", lambda _e: self._goto(self.flow))

        self._locs: dict[str, tuple[str, int]] = {}
        self.rows = []                    # lignes du listing (TraceRow), dans l'ordre affiché
        self._row_iids: list[str] = []
        self._hits: list[int] = []
        self._hit_pos = -1
        self._generation = -1
        app.trace.etm_listeners.append(self._on_new_trace)
        self.render(force=True)
        self.after(1000, self._tick)

    def apply_theme(self, p) -> None:
        super().apply_theme(p)
        self.listing.tag_configure("exc", foreground=p.exc)
        self.listing.tag_configure("func", foreground=p.func)
        self.listing.tag_configure("hit", background=p.hit, foreground=p.on(p.hit))
        self.flow.tag_configure("exception", foreground=p.exc)
        self.flow.tag_configure("task", foreground=p.task)

    @staticmethod
    def _tree(master, cols, first, stretch):
        tv = ttk.Treeview(master, columns=[c[0] for c in cols], show="tree headings", selectmode="browse")
        tv.heading("#0", text=first[0])
        tv.column("#0", width=first[1], stretch=False, anchor="e")
        for cid, label, width in cols:
            tv.heading(cid, text=label)
            tv.column(cid, width=width, stretch=cid == stretch)
        sb = ttk.Scrollbar(master, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return tv

    def destroy(self) -> None:
        if self._on_new_trace in self.app.trace.etm_listeners:
            self.app.trace.etm_listeners.remove(self._on_new_trace)
        super().destroy()

    # ------------------------------------------------------------------ données
    @property
    def etm(self):
        return self.app.trace.shown_etm

    def _on_new_trace(self) -> None:
        # trace qui change encore (marche, décodage en retard) : la liste changerait sans cesse ;
        # dessinée à la notification qui suit la fin du décodage, ou par refresh() à l'arrêt
        if not self.winfo_exists() or self.etm is None:
            return
        self.offset = 0                  # nouvelle trace : les index ont changé
        if self.trace_settling:
            self._update_info()
        else:
            self.render()

    def refresh(self) -> None:
        if self.etm is not None and self.trace_settling:
            self._update_info()
            return
        self.render()

    def _clear(self) -> None:
        self.offset = 0
        if self.etm is not None:
            self.etm.reset()             # la trace ; la couverture a sa propre remise à zéro
        self.render(force=True)

    def _source_of(self, addr: int) -> tuple[str, int] | None:
        sym = self.app.symbols
        le = sym.line_at(addr) if sym else None
        f = sym.function_at(addr) if sym else None
        return (le.file, le.line) if le and f else None

    def _update_info(self) -> None:
        etm, tm = self.etm, self.app.trace
        st = etm.stats
        if not st["instructions"] or tm.etm_pending():
            # rien de décodé : d'où cela devrait venir, et pourquoi ; ou le retard du décodage
            self.info.configure(text=tm.trace_status())
            return
        self.info.configure(text=f"{tm.source_label()} — {st['instructions']} instructions décodées, "
                                 f"{st['octets']} octets, {st['erreurs']} erreurs")

    def _tick(self) -> None:
        """Tant que rien n'est décodé, l'état de la capture est suivi (connexion, octets)."""
        if not self.winfo_exists():
            return
        if self.etm is not None and not self.etm.stats["instructions"]:
            self._update_info()
        self.after(1000, self._tick)

    def render(self, force: bool = False) -> None:
        etm = self.etm
        if etm is None:
            self.info.configure(text="trace ETM indisponible (capstone requis, ou pas d'ELF)")
            return
        self._update_info()
        if not force and etm.generation == self._generation:
            return
        self._generation = etm.generation
        try:
            n = max(10, min(int(self.count_var.get()), 50_000))
        except ValueError:
            n = 2000
        self._locs.clear()
        segs = self.segments = self._task_segments()
        task = self.task_var.get()
        indexes = None
        if segs is not None and task != ALL_TASKS:
            hist = etm.last(etm.history.maxlen or len(etm.history))
            sub, pos = segs.events_of(task, hist, segs.total - len(hist))
            events = sub[-n:]
            indexes = [p - segs.total for p in pos[len(pos) - len(events):]]
            self.offset = 0
        else:
            events = etm.last(n + self.offset)
            if self.offset:
                events = events[:max(0, len(events) - self.offset)]
        self._render_listing(events, segs, indexes)
        self._render_flow(etm.call_flow(max(n, 20_000))[-n:])

    # ------------------------------------------------------------------ trace par tâche
    def _task_segments(self):
        """Segments de tâche de la trace affichée (journal relu, cible arrêtée), ou None :
        trace non découpée (pas de journal, autre cœur, cible en marche, décodage en cours)."""
        segs = task_segments_of(self.app)
        names = task_choices(segs)
        self.task_box.configure(values=names)
        if self.task_var.get() not in names:
            self.task_var.set(ALL_TASKS)
        self.listing["displaycolumns"] = (("task",) if segs is not None else ()) + (
            "addr", "func", "instr", "src")
        return segs

    def _task_changed(self) -> None:
        self.offset = 0
        self.render(force=True)
        task = self.task_var.get()
        if task != ALL_TASKS:
            self.find_info.configure(text=f"tâche {task} : ses dernières instructions")

    def _render_listing(self, events, segs=None, indexes=None) -> None:
        tv = self.listing
        tv.delete(*tv.get_children())
        self.rows = listing_rows(events, self.etm.image, self.app.symbols, self.offset,
                                 segments=segs, indexes=indexes)
        self._hits, self._hit_pos = [], -1
        prev_func = None
        lines = []                           # (texte, tags, valeurs) de chaque ligne
        for r in self.rows:
            if r.kind != "instruction":
                label = r.text if r.kind != "exception" else f"{r.text} ──"
                lines.append((str(r.index), ("exc",), (
                    f"{r.addr:08x}" if r.addr is not None else "",
                    f"── {label}" + ("" if r.kind == "exception" else " ──"), "", "", r.task)))
                if r.kind != "horodatage":
                    prev_func = None
                continue
            src = f"{os.path.basename(r.file)}:{r.line}  {_source_line(r.file, r.line)}" if r.file else ""
            new = r.func != prev_func
            lines.append((str(r.index), ("func",) if new else (), (
                f"{r.addr:08x}", r.func if new else "", r.text, src, r.task)))
            prev_func = r.func
        self._row_iids = insert_rows(tv, lines)
        self._locs.update((iid, (r.file, r.line)) for iid, r in zip(self._row_iids, self.rows)
                          if r.kind == "instruction" and r.file)
        kids = tv.get_children()
        if kids:
            tv.see(kids[-1])
        if self.offset and not self.end_button.winfo_ismapped():
            self.end_button.pack(side="left", padx=2, after=self.info)
        elif not self.offset and self.end_button.winfo_ismapped():
            self.end_button.pack_forget()

    def _replay_here(self) -> None:
        """Retour arrière à la ligne choisie du listing (vue Retour arrière)."""
        sel = self.listing.focus()
        if not sel:
            self.app.status.set("choisir une ligne du listing")
            return
        from .replay import ReplayView
        view = self.app.views.show(ReplayView, "code")
        if view is not None:
            view.goto_index(int(self.listing.item(sel, "text")))

    def _to_end(self) -> None:
        self.offset = 0
        self.render(force=True)

    def goto_index(self, index: int) -> bool:
        """Montre la ligne d'index `index` (-1 : le dernier événement) dans le listing ; une
        position plus ancienne que le listing déplace sa fenêtre (bouton Fin pour revenir)."""
        if self.etm is None or index is None:
            return False
        if self.task_var.get() != ALL_TASKS:     # les index ne se suivent plus : toute la trace
            self.task_var.set(ALL_TASKS)
            self.render(force=True)
        try:
            n = max(10, min(int(self.count_var.get()), 50_000))
        except ValueError:
            n = 2000
        if not -(n + self.offset) <= index < -self.offset:
            self.offset = max(0, -index - n // 2)
            self.render(force=True)
        pos = next((i for i, r in enumerate(self.rows) if r.index == index), None)
        if pos is None:
            self.app.status.set(f"index {index} hors de la trace gardée")
            return False
        iid = self._row_iids[pos]
        self.tabs.select(0)
        self.listing.selection_set(iid)
        self.listing.focus(iid)
        self.listing.see(iid)
        self.find_info.configure(text=f"index {index}" + (f" (fenêtre : {self.offset} événements "
                                                           "plus récents cachés, « Fin » pour revenir)"
                                                           if self.offset else ""))
        return True

    # ------------------------------------------------------------------ Trace.Find
    def _search(self) -> list[int]:
        query = self.find_var.get()
        hits = find_rows(self.rows, query)
        for i in self._hits:
            if i < len(self._row_iids):
                tags = [t for t in self.listing.item(self._row_iids[i], "tags") if t != "hit"]
                self.listing.item(self._row_iids[i], tags=tags)
        self._hits = hits
        return hits

    def start_find(self) -> None:
        """Édition › Chercher (Ctrl+F) quand la vue a le focus : le champ « Chercher »."""
        self.find_entry.focus_set()
        self.find_entry.select_range(0, "end")

    def find_next(self, step: int = 1) -> int | None:
        """Trace.Find : occurrence suivante (ou précédente) dans le listing ; rend sa position."""
        if not self._hits or self._hits != find_rows(self.rows, self.find_var.get()):
            self._search()
            self._hit_pos = -1 if step > 0 else len(self._hits)
        if not self._hits:
            self.find_info.configure(text="aucune occurrence" if self.find_var.get().strip() else "")
            return None
        self._hit_pos = (self._hit_pos + step) % len(self._hits)
        pos = self._hits[self._hit_pos]
        iid = self._row_iids[pos]
        self.tabs.select(0)
        self.listing.selection_set(iid)
        self.listing.focus(iid)
        self.listing.see(iid)
        self.find_info.configure(text=f"{self._hit_pos + 1} / {len(self._hits)} (index {self.rows[pos].index})")
        return pos

    def find_all(self) -> list[int]:
        """Trace.FindAll : toutes les occurrences surlignées ; la première choisie."""
        hits = self._search()
        for i in hits:
            iid = self._row_iids[i]
            self.listing.item(iid, tags=tuple(self.listing.item(iid, "tags")) + ("hit",))
        self._hit_pos = -1
        if hits:
            self.find_next(1)
        self.find_info.configure(text=f"{len(hits)} occurrence(s)" if hits else "aucune occurrence")
        return hits

    def _export(self) -> None:
        if not self.rows:
            self.app.status.set("rien à exporter : la trace est vide")
            return
        path = filedialog.asksaveasfilename(parent=self, title="Exporter la trace (CSV)",
                                            defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if path:
            n = export_csv(self.rows, path)
            self.app.status.set(f"{n} lignes de trace exportées dans {os.path.basename(path)}")

    def _render_flow(self, rows) -> None:
        tv = self.flow
        tv.delete(*tv.get_children())
        segs, task = self.segments, None
        lines, addrs = [], []                # (texte, tags, valeurs), adresse de chaque ligne
        for r in rows:
            if segs is not None:                 # changement de tâche : une ligne marquée
                now = segs.task_at(segs.total + r.index)
                if now is not None and now.name != task:
                    entry = f" (entrée {now.seq})" if now.seq is not None else ""
                    lines.append((str(now.start - segs.total), ("task",),
                                  (f"⇄ tâche {now.name}{entry}", "")))
                    addrs.append(None)
                    task = now.name
            icon = FLOW_ICONS.get(r.kind, "")
            label = {"exc-return": "retour d'exception", "gap": "trace interrompue"}.get(r.kind, r.func)
            lines.append((str(r.index), ("exception",) if r.kind.startswith("exc") else (), (
                "    " * r.depth + f"{icon} {label}", f"{r.addr:08x}" if r.addr else "")))
            addrs.append(r.addr)
        for iid, addr in zip(insert_rows(tv, lines), addrs):
            loc = self._source_of(addr) if addr else None
            if loc:
                self._locs[iid] = loc
        kids = tv.get_children()
        if kids:
            tv.see(kids[-1])

    # ------------------------------------------------------------------ navigation
    def _goto(self, tv) -> None:
        loc = self._locs.get(tv.focus())
        if loc:
            self.app.show_source(*loc)

    def get_state(self) -> dict:
        return {"count": self.count_var.get(), "tab": self.tabs.index("current"),
                "task": self.task_var.get()}

    def set_state(self, state: dict) -> None:
        self.count_var.set(state.get("count", "2000"))
        task = state.get("task", ALL_TASKS)
        if task != self.task_var.get():
            self.task_var.set(task)
            self.render(force=True)
        if "tab" in state and state["tab"] < len(self.tabs.tabs()):
            self.tabs.select(state["tab"])
