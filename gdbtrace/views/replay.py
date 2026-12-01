"""Vue Retour arrière : l'état du cœur à une position de la trace (Step.Back).

Boutons : breakpoint précédent, ligne et instruction en arrière, en avant, retour à
l'appelant, état réel ; un index de Trace.List (vue Trace : « Retour ici »). Bandeau
« RETOUR ARRIÈRE » tant que la position n'est pas l'état réel. Registres rejoués (« ? » :
inconnu, jamais inventé), pile d'appels reconstituée, variables globales lues dans la mémoire
rejouée. Le rejeu tourne en tâche de fond (jusqu'à quelques secondes pour une longue trace) ;
la source suit la position."""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk

from ..gui.view_base import View

BANNER_BG, BANNER_FG = "#8a3c00", "#ffffff"
NAMES = [f"r{i}" for i in range(13)] + ["sp", "lr", "pc", "xpsr", "msp", "psp", "control",
                                         "primask", "basepri", "faultmask"]


class ReplayView(View):
    title = "Retour arrière"
    kind = "replay"

    def __init__(self, master, app, **kw):
        super().__init__(master, app, **kw)
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.enabled_var = tk.BooleanVar(self, value=False)
        ttk.Checkbutton(bar, text="Activer", variable=self.enabled_var, command=self._toggle).pack(side="left")
        for text, fn in (("⏮ Breakpoint", lambda api: api.back_to_break(quiet=True)),
                         ("↶ Ligne", lambda api: api.back(line=True, quiet=True)),
                         ("◀ Instr.", lambda api: api.back(quiet=True)),
                         ("▶ Instr.", lambda api: api.step(quiet=True)),
                         ("↷ Ligne", lambda api: api.step(line=True, quiet=True)),
                         ("⤴ Appelant", lambda api: api.out(quiet=True))):
            ttk.Button(bar, text=text, command=lambda f=fn: self._run(f)).pack(side="left", padx=1)
        ttk.Button(bar, text="État réel", command=self.to_real).pack(side="left", padx=(6, 1))
        ttk.Label(bar, text="Index :").pack(side="left", padx=(8, 0))
        self.index_var = tk.StringVar(self, value="")
        e = ttk.Entry(bar, textvariable=self.index_var, width=8)
        e.pack(side="left")
        e.bind("<Return>", lambda _e: self._goto_entry())
        self.banner = tk.Label(self, text="", anchor="w", padx=6)
        self.banner.pack(fill="x")
        pw = ttk.PanedWindow(self, orient="horizontal")
        pw.pack(fill="both", expand=True)
        left, right = ttk.Frame(pw), ttk.Frame(pw)
        pw.add(left, weight=1)
        pw.add(right, weight=1)
        self.regs = ttk.Treeview(left, columns=("value",), show="tree headings", selectmode="browse")
        self.regs.heading("#0", text="Registre")
        self.regs.heading("value", text="Valeur")
        self.regs.column("#0", width=80, stretch=False)
        self.regs.column("value", width=110, anchor="e")
        self.regs.tag_configure("unknown", foreground="#898781")
        self.regs.pack(fill="both", expand=True)
        self.stack = ttk.Treeview(right, columns=(), show="tree", selectmode="browse", height=6)
        self.stack.heading("#0", text="Pile")
        self.stack.pack(fill="x")
        wbar = ttk.Frame(right)
        wbar.pack(fill="x", pady=(4, 0))
        ttk.Label(wbar, text="Variable globale :").pack(side="left")
        self.var_entry = ttk.Entry(wbar, width=16)
        self.var_entry.pack(side="left", padx=2)
        self.var_entry.bind("<Return>", lambda _e: self._add_var())
        self.watch = ttk.Treeview(right, columns=("value",), show="tree headings", selectmode="browse")
        self.watch.heading("#0", text="Variable")
        self.watch.heading("value", text="Valeur")
        self.watch.column("value", width=110, anchor="e")
        self.watch.pack(fill="both", expand=True)
        self.watch.bind("<Delete>", lambda _e: self._remove_var())
        self.notes = ttk.Label(self, text="", foreground="#52514e", wraplength=700, justify="left")
        self.notes.pack(fill="x", padx=4)
        self.vars: list[str] = []
        self.last: dict | None = None
        self._busy = False

    # ------------------------------------------------------------------ actions
    @property
    def api(self):
        return self.app.api.replay if self.app.api is not None else None

    def _toggle(self) -> None:
        mgr = getattr(self.app, "replay", None)
        if mgr is None:
            return
        self.app.status.set(mgr.enable(self.enabled_var.get()))
        self.render(None)

    def _run(self, fn) -> None:
        if self.api is None or not self.stopped or self._busy:
            return
        self._busy = True
        self.banner.configure(text="rejeu…", bg="#c3c2b7", fg="#0b0b0b")

        def done(st):
            self._busy = False
            if self.winfo_exists():
                self.render(st)
        self.app.pump.background(lambda: self._safe(fn), then=done)

    def _safe(self, fn):
        try:
            return fn(self.api)
        except Exception as exc:  # noqa: BLE001 - dit dans le bandeau
            return {"erreur": str(exc)}

    def goto_index(self, index: int) -> None:
        """Va à un index de Trace.List (vue Trace : Retour ici)."""
        if not self.app.replay.enabled:
            self.enabled_var.set(True)
            self.app.replay.enable(True)
        self.index_var.set(str(index))
        self._run(lambda api: api.goto(index, quiet=True))

    def _goto_entry(self) -> None:
        try:
            index = int(self.index_var.get(), 0)
        except ValueError:
            return
        self._run(lambda api: api.goto(index, quiet=True))

    def to_real(self) -> None:
        if self.api is not None:
            self.api.end()
        self.render(None)

    def _add_var(self) -> None:
        name = self.var_entry.get().strip()
        if name and name not in self.vars:
            self.vars.append(name)
            self.var_entry.delete(0, "end")
            self.render(self.last)

    def _remove_var(self) -> None:
        sel = self.watch.focus()
        if sel and self.watch.item(sel, "text") in self.vars:
            self.vars.remove(self.watch.item(sel, "text"))
            self.render(self.last)

    # ------------------------------------------------------------------ rendu
    def refresh(self) -> None:
        mgr = getattr(self.app, "replay", None)
        if mgr is not None:
            self.enabled_var.set(mgr.enabled)
        self.render(self.last if self.api is not None and self.api.pos is not None else None)

    def on_running(self) -> None:
        self.banner.configure(text="cible en marche : le retour arrière porte sur la trace à l'arrêt",
                              bg="#c3c2b7", fg="#0b0b0b")

    def on_disconnected(self) -> None:
        self.last = None
        self.banner.configure(text="pas de session", bg="#c3c2b7", fg="#0b0b0b")

    def render(self, st: dict | None) -> None:
        for t in (self.regs, self.stack, self.watch):
            t.delete(*t.get_children())
        if st is not None and "erreur" in st:
            self.banner.configure(text=st["erreur"], bg="#c3c2b7", fg="#0b0b0b")
            return
        self.last = st
        if st is None or st.get("réel"):
            mgr = getattr(self.app, "replay", None)
            on = mgr is not None and mgr.enabled
            self.banner.configure(text="État réel" + ("" if on else " — cocher Activer : instantané à "
                                                      "chaque reprise, puis lancer et arrêter la cible"),
                                  bg="#1f5f8b" if on else "#c3c2b7", fg=BANNER_FG if on else "#0b0b0b")
            self.notes.configure(text="")
            if st is None:
                return
        else:
            loc = f"{os.path.basename(st['fichier'])}:{st['ligne']}" if st["fichier"] else ""
            pc = f"{st['pc']:08x}" if st["pc"] is not None else "?"
            self.banner.configure(text=f"RETOUR ARRIÈRE — index {st['index']} : {pc} "
                                       f"{st['fonction'] or '??'} {loc}", bg=BANNER_BG, fg=BANNER_FG)
            if st["fichier"] and st["ligne"]:
                self.app.show_source(st["fichier"], st["ligne"])
        regs = st["registres"]
        for n in NAMES:
            if n in regs:
                v = regs[n]
                self.regs.insert("", "end", text=n, values=("?" if v is None else f"{v:08x}",),
                                 tags=("unknown",) if v is None else ())
        if not st["émulé"]:
            self.regs.insert("", "end", text="", values=("Unicorn absent : position seulement",),
                             tags=("unknown",))
        for name in reversed(st["pile"]):
            self.stack.insert("", "end", text=name)
        for name in self.vars:
            try:
                v = self.api.var(name)
                text = "?" if v is None else f"{v} ({v:#x})"
            except Exception as exc:  # noqa: BLE001
                text = f"erreur : {exc}"
            self.watch.insert("", "end", text=name, values=(text,))
        notes = list(st["notes"])
        if st["désynchronisations"]:
            notes.insert(0, f"{st['désynchronisations']} désynchronisation(s)")
        self.notes.configure(text=" ; ".join(notes))

    def get_state(self) -> dict:
        return {"vars": list(self.vars)}

    def set_state(self, state: dict) -> None:
        self.vars = list(state.get("vars", []))
