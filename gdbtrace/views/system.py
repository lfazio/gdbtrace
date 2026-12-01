"""Vue Système : ce que la puce a vraiment. Onglets :
- CoreSight : composants de débogage et de trace des tables ROM (trace/coresight.py) ;
- MPU : régions de la MPU décodées (core/mpu.py) ; TrustZone : celle de l'état courant ou la
  non sécurisée (alias du SCS, depuis l'état sécurisé) ;
- SAU : attribution de sécurité (core/security.py), cœurs TrustZone ;
- Caches : caches L1 des Cortex-M7 et M55 (core/caches.py) : géométrie, état, maintenance,
  lignes (M55 : accès direct à leurs RAM) ;
- Option bytes : ceux d'une STM32 (core/optionbytes.py) décodés ; double-clic sur un champ
  sûr pour l'écrire (jamais RDP) ;
- Puce : la puce décrite par son CMSIS-Pack (core/pack.py) et son identité lue sur la cible.

Les tables ROM sont lues à la connexion (TraceManager.discover) et sur demande ; la MPU et le
SAU à chaque arrêt, si l'onglet est visible."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..gui.view_base import View


def _tree(parent, columns, first: tuple[str, int]) -> ttk.Treeview:
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="tree headings", selectmode="browse")
    tree.heading("#0", text=first[0])
    tree.column("#0", width=first[1], stretch=False)
    for cid, label, width in columns:
        tree.heading(cid, text=label)
        tree.column(cid, width=width, stretch=cid == columns[-1][0])
    sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")
    tree.tag_configure("dim", foreground="#777777")
    tree.tag_configure("off", foreground="#777777")
    return tree


class SystemView(View):
    title = "Système"
    kind = "system"

    def __init__(self, master, app, **kw):
        super().__init__(master, app, **kw)
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True)
        self.nb.bind("<<NotebookTabChanged>>", lambda _e: self.refresh())

        # --- CoreSight
        cs = ttk.Frame(self.nb)
        self.nb.add(cs, text="CoreSight")
        bar = ttk.Frame(cs)
        bar.pack(fill="x")
        ttk.Button(bar, text="Relire les tables ROM", command=self._reread).pack(side="left")
        self.cs_info = ttk.Label(bar, text="cible non arrêtée")
        self.cs_info.pack(side="left", padx=6)
        self.cs_tree = _tree(cs, [("type", "Type", 80), ("part", "Pièce", 70), ("designer", "Fabricant", 130),
                                  ("rev", "Rév.", 40), ("addr", "Adresse", 100)], ("Composant", 300))

        # --- MPU
        mp = ttk.Frame(self.nb)
        self.nb.add(mp, text="MPU")
        self.mpu_info = ttk.Label(mp, text="cible non arrêtée", wraplength=700, justify="left")
        self.mpu_info.pack(fill="x", padx=4, pady=2)
        self.mpu_info.bind("<Configure>", lambda e: self.mpu_info.configure(wraplength=max(200, e.width - 8)))
        self.mpu_ns = tk.BooleanVar(self, value=False)
        self.mpu_ns_check = ttk.Checkbutton(mp, text="MPU non sécurisée (TrustZone)", variable=self.mpu_ns,
                                            command=lambda: self.refresh_mpu(force=True))
        self.mpu_tree = _tree(mp, [("on", "Active", 50), ("base", "Début", 95), ("end", "Fin", 95),
                                   ("size", "Taille", 80), ("sub", "Sous-régions", 110), ("ap", "Accès", 190),
                                   ("xn", "XN", 40), ("mem", "Type mémoire", 260)], ("Région", 70))
        self.mpu_stop = -1

        # --- SAU (TrustZone)
        sa = ttk.Frame(self.nb)
        self.nb.add(sa, text="SAU")
        self.sau_info = ttk.Label(sa, text="cible non arrêtée", wraplength=700, justify="left")
        self.sau_info.pack(fill="x", padx=4, pady=2)
        self.sau_info.bind("<Configure>", lambda e: self.sau_info.configure(wraplength=max(200, e.width - 8)))
        self.sau_tree = _tree(sa, [("on", "Active", 50), ("base", "Début", 95), ("end", "Fin", 95),
                                   ("size", "Taille", 80), ("attr", "Attribut", 80)], ("Région", 70))
        self.sau_stop = -1

        # --- Caches (M7, M55)
        ca = ttk.Frame(self.nb)
        self.nb.add(ca, text="Caches")
        self.cache_info = ttk.Label(ca, text="cible non arrêtée", wraplength=700, justify="left")
        self.cache_info.pack(fill="x", padx=4, pady=2)
        self.cache_info.bind("<Configure>", lambda e: self.cache_info.configure(wraplength=max(200, e.width - 8)))
        bar = ttk.Frame(ca)
        bar.pack(fill="x", padx=4)
        for text, op in (("Nettoyer D", "clean"), ("Nettoyer et invalider D", "clean_invalidate"),
                         ("Invalider I", "invalidate_i"), ("Invalider D…", "invalidate_d")):
            ttk.Button(bar, text=text, command=lambda o=op: self._cache_op(o)).pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="Lire les lignes", command=self._cache_lines).pack(side="left", padx=(8, 4))
        self.cache_kind = tk.StringVar(self, value="D")
        ttk.Combobox(bar, textvariable=self.cache_kind, values=["D", "I"], width=3,
                     state="readonly").pack(side="left")
        self.cache_tree = _tree(ca, [("ways", "Voies", 50), ("sets", "Sets", 60), ("line", "Ligne", 60),
                                     ("pol", "Politiques", 120), ("on", "État", 70)], ("Cache", 160))
        self.line_tree = _tree(ca, [("way", "Voie", 50), ("state", "État", 70), ("addr", "Adresse", 100),
                                    ("data", "Données", 420)], ("Set", 70))
        self.cache_stop = -1

        # --- Option bytes (STM32)
        ob = ttk.Frame(self.nb)
        self.nb.add(ob, text="Option bytes")
        self.ob_info = ttk.Label(ob, text="cible non arrêtée", wraplength=700, justify="left")
        self.ob_info.pack(fill="x", padx=4, pady=2)
        self.ob_info.bind("<Configure>", lambda e: self.ob_info.configure(wraplength=max(200, e.width - 8)))
        self.ob_tree = _tree(ob, [("value", "Valeur", 200), ("info", "Détail", 360)], ("Champ", 160))
        self.ob_tree.bind("<Double-1>", lambda _e: self._ob_edit())
        self.ob_stop = -1
        self.ob_state = None

        # --- Puce
        dv = ttk.Frame(self.nb)
        self.nb.add(dv, text="Puce")
        self.dev_info = ttk.Label(dv, text="aucune puce décrite (--pack, --device)", wraplength=700,
                                  justify="left")
        self.dev_info.pack(fill="x", padx=4, pady=2)
        self.dev_info.bind("<Configure>", lambda e: self.dev_info.configure(wraplength=max(200, e.width - 8)))
        self.dev_tree = _tree(dv, [("value", "Valeur", 260), ("info", "Détail", 300)], ("", 180))

    # ------------------------------------------------------------------ cycle de vie
    def _tab(self) -> str:
        try:
            return self.nb.tab(self.nb.select(), "text")
        except tk.TclError:
            return ""

    def refresh(self) -> None:
        tab = self._tab()
        if tab == "CoreSight":
            self.render_coresight()
        elif tab == "MPU":
            self.refresh_mpu()
        elif tab == "SAU":
            self.refresh_sau()
        elif tab == "Caches":
            self.refresh_caches()
        elif tab == "Option bytes":
            self.refresh_option_bytes()
        elif tab == "Puce":
            self.render_device()

    def on_running(self) -> None:
        if self._tab() == "MPU" and not self.stopped:     # événement en retard sur un arrêt
            self.mpu_info.configure(text="cible en marche : la MPU se relit à l'arrêt")
        if self._tab() == "SAU" and not self.stopped:
            self.sau_info.configure(text="cible en marche : le SAU se relit à l'arrêt")
        if self._tab() == "Caches" and not self.stopped:
            self.cache_info.configure(text="cible en marche : les caches se relisent à l'arrêt (les "
                                           "lectures en direct d'une zone en écriture différée peuvent "
                                           "être périmées)")

    def on_disconnected(self) -> None:
        for t in (self.cs_tree, self.mpu_tree, self.sau_tree, self.dev_tree, self.cache_tree, self.line_tree,
                  self.ob_tree):
            t.delete(*t.get_children())
        self.ob_info.configure(text="pas de session")
        self.ob_stop = -1
        self.cs_info.configure(text="pas de session")
        self.mpu_info.configure(text="pas de session")
        self.sau_info.configure(text="pas de session")
        self.cache_info.configure(text="pas de session")
        self.mpu_stop = self.sau_stop = self.cache_stop = -1

    # ------------------------------------------------------------------ CoreSight
    def _reread(self) -> None:
        if not self.stopped or self.app.trace is None:
            self.cs_info.configure(text="arrêter la cible pour relire les tables ROM")
            return
        self.app.safe(self.app.trace.discover, self.session)
        self.render_coresight()

    def render_coresight(self) -> None:
        t = self.cs_tree
        t.delete(*t.get_children())
        tm = self.app.trace
        comps = tm.components if tm is not None else []
        if self.session is None:
            self.cs_info.configure(text="pas de session")
            return
        if not comps:
            self.cs_info.configure(text="RISC-V : pas de CoreSight" if getattr(self.app, "riscv", False)
                                   else "pas de table ROM CoreSight lisible (QEMU n'en a pas)")
            return
        tables = sum(1 for c in comps if c.kind == "ROM")
        etm = next((c for c in comps if c.kind == "ETM"), None)
        etm_txt = f"ETMv{etm.etm_version}" if etm is not None and etm.etm_version else (
            "ETM" if etm is not None else "pas d'ETM")
        self.cs_info.configure(text=f"{len(comps) - tables} composants, {tables} table(s) ROM ; {etm_txt}")
        parents: dict[int, str] = {}
        for c in comps:
            parent = ""
            if c.depth:                          # sous la dernière table de profondeur inférieure
                parent = parents.get(c.depth - 1, "")
            iid = t.insert(parent, "end", text=c.name, open=True,
                           values=(c.kind or "?", f"{c.part:#05x}", c.designer_name, c.revision,
                                   f"{c.addr:#010x}"), tags=() if c.kind else ("dim",))
            if c.kind == "ROM":
                parents[c.depth] = iid

    # ------------------------------------------------------------------ MPU
    def refresh_mpu(self, force: bool = False) -> None:
        if self.session is None:
            return
        if not self.stopped:
            self.mpu_info.configure(text="cible en marche : la MPU se relit à l'arrêt")
            return
        if getattr(self.app, "native", False):
            self.mpu_info.configure(text="programme de l'hôte : pas de MPU Cortex-M")
            return
        if getattr(self.app, "riscv", False):
            self.mpu_info.configure(text="RISC-V : pas de MPU Cortex-M (la PMP n'est pas décodée)")
            return
        if not force and self.mpu_stop == self.session.stop_count:
            return
        api = self.app.api
        if api is None or not hasattr(api, "mpu"):
            return
        trustzone = getattr(self.app, "security", None) is not None
        if trustzone and not self.mpu_ns_check.winfo_ismapped():
            self.mpu_ns_check.pack(anchor="w", padx=4, before=self.mpu_tree.master)
        elif not trustzone and self.mpu_ns_check.winfo_ismapped():
            self.mpu_ns_check.pack_forget()
        nonsecure = trustzone and self.mpu_ns.get()
        state = self.app.safe(lambda: api.mpu(quiet=True, nonsecure=nonsecure))
        self.mpu_stop = self.session.stop_count
        self.render_mpu(state)

    def render_mpu(self, state) -> None:
        t = self.mpu_tree
        t.delete(*t.get_children())
        if state is None:
            return
        self.mpu_info.configure(text=state.summary())
        for r in state.regions:
            t.insert("", "end", text=str(r.number), tags=() if r.enabled else ("off",),
                     values=r.row())

    # ------------------------------------------------------------------ SAU
    def refresh_sau(self, force: bool = False) -> None:
        if self.session is None:
            return
        if not self.stopped:
            self.sau_info.configure(text="cible en marche : le SAU se relit à l'arrêt")
            return
        if getattr(self.app, "native", False) or getattr(self.app, "riscv", False) \
                or getattr(self.app, "security", None) is None:
            self.sau_tree.delete(*self.sau_tree.get_children())
            self.sau_info.configure(text="pas d'extension de sécurité (TrustZone) sur ce cœur")
            return
        if not force and self.sau_stop == self.session.stop_count:
            return
        from ..core.security import session_sau
        state = self.app.safe(lambda: session_sau(self.session, self.app.security))
        self.sau_stop = self.session.stop_count
        self.render_sau(state)

    def render_sau(self, state) -> None:
        t = self.sau_tree
        t.delete(*t.get_children())
        if state is None:
            return
        sec = getattr(self.app, "security", None)
        self.sau_info.configure(text=state.summary() + (f"\ncœur : {sec.text()}" if sec else ""))
        for r in state.regions:
            t.insert("", "end", text=str(r.number), tags=() if r.enabled else ("off",), values=r.row())

    # ------------------------------------------------------------------ Caches
    def refresh_caches(self, force: bool = False) -> None:
        if self.session is None:
            return
        if not self.stopped:
            self.cache_info.configure(text="cible en marche : les caches se relisent à l'arrêt")
            return
        if getattr(self.app, "native", False) or getattr(self.app, "riscv", False):
            self.cache_info.configure(text="caches L1 : Cortex-M7, M55 et M85 seulement")
            return
        if not force and self.cache_stop == self.session.stop_count:
            return
        api = self.app.api
        if api is None or not hasattr(api, "caches"):
            return
        st = self.app.safe(lambda: api.caches(quiet=True))
        self.cache_stop = self.session.stop_count
        self.render_caches(st)

    def render_caches(self, st) -> None:
        t = self.cache_tree
        t.delete(*t.get_children())
        if st is None:
            return
        note = getattr(self.app.api, "_caches", None)
        extra = f"\n{note.last_note}" if note is not None and note.last_note else ""
        clean = (note is not None and note.clean_on_stop and st.enabled.get("D"))
        if clean:
            extra += "\nD-cache nettoyé à chaque arrêt (--no-dcache-clean pour s'en passer)"
        self.cache_info.configure(text=st.summary() + extra)
        for kind, g in st.caches.items():
            t.insert("", "end", text=f"cache {kind} ({g.size // 1024} Ko)",
                     values=(g.ways, g.sets, f"{g.line} o", g.policies(),
                             "actif" if st.enabled[kind] else "inactif"),
                     tags=() if st.enabled[kind] else ("off",))

    def _cache_op(self, op: str) -> None:
        if not self.stopped or self.app.api is None:
            self.cache_info.configure(text="arrêter la cible pour la maintenance des caches")
            return
        api = self.app.api
        if op == "invalidate_d":
            from tkinter import messagebox
            if not messagebox.askyesno("Invalider le D-cache", "Invalider le D-cache sans le nettoyer perd "
                                       "ses lignes sales (écritures du programme pas encore en mémoire). "
                                       "Continuer ?", parent=self):
                return
            self.app.safe(lambda: api.cache_invalidate("D", confirm=True))
        elif op == "invalidate_i":
            self.app.safe(lambda: api.cache_invalidate("I"))
        else:
            self.app.safe(lambda: api.cache_clean(invalidate=op == "clean_invalidate"))
        self.refresh_caches(force=True)
        self.app.refresh_all()                 # la mémoire vue par la sonde a pu changer

    def _cache_lines(self) -> None:
        t = self.line_tree
        t.delete(*t.get_children())
        if not self.stopped or self.app.api is None:
            return
        lines = self.app.safe(lambda: self.app.api.cache_lines(self.cache_kind.get(), quiet=True))
        if not lines:
            return
        for ln in lines:
            s, w, state, addr, words = ln.row()
            t.insert("", "end", text=s, values=(w, state, addr, words),
                     tags=("dim",) if state == "propre" else ())

    # ------------------------------------------------------------------ Option bytes
    def refresh_option_bytes(self, force: bool = False) -> None:
        if self.session is None:
            return
        if not self.stopped:
            self.ob_info.configure(text="cible en marche : les option bytes se relisent à l'arrêt")
            return
        if getattr(self.app, "native", False) or getattr(self.app, "riscv", False):
            self.ob_info.configure(text="option bytes : puces STM32 seulement")
            return
        if not force and self.ob_stop == self.session.stop_count:
            return
        api = self.app.api
        if api is None or not hasattr(api, "option_bytes"):
            return
        self.ob_state = self.app.safe(lambda: api.option_bytes(quiet=True))
        self.ob_stop = self.session.stop_count
        self.render_option_bytes(self.ob_state)

    def render_option_bytes(self, ob) -> None:
        t = self.ob_tree
        t.delete(*t.get_children())
        if ob is None:
            return
        self.ob_info.configure(text=ob.summary() + ("\ndouble-clic sur un champ : l'écrire (champs sûrs ; "
                                                     "jamais RDP)" if ob.family and ob.rdp_level == 0 else ""))
        safe = {v.field.name for v in ob.values if v.field.safe}
        for section, rows in (ob.rows() if ob.family else []):
            node = t.insert("", "end", text=section, open=True)
            for name, value, detail in rows:
                t.insert(node, "end", iid=f"ob:{name}", text=name, values=(value, detail),
                         tags=() if name in safe else ("dim",))

    def _ob_edit(self) -> None:
        from tkinter import messagebox, simpledialog
        iid = self.ob_tree.focus()
        ob = self.ob_state
        if not iid.startswith("ob:") or ob is None or not self.stopped:
            return
        name = iid[3:]
        field = next((v for v in ob.values if v.field.name == name), None)
        if field is None or not field.field.safe or ob.rdp_level != 0:
            self.ob_info.configure(text=f"{name} : non modifiable ici (RDP, ou champ non sûr)")
            return
        text = simpledialog.askstring("Option bytes", f"{name} ({field.field.label}) =",
                                      initialvalue=hex(field.value), parent=self)
        if not text:
            return
        try:
            value = int(text, 0)
        except ValueError:
            self.ob_info.configure(text=f"{text} : valeur invalide")
            return
        if not messagebox.askyesno("Option bytes", f"Écrire {name} = {value:#x} dans les option bytes, "
                                   "puis les charger (la puce redémarre, arrêtée) ?", parent=self):
            return
        self.app.safe(lambda: self.app.api.option_bytes_set(confirm=True, **{name: value}))
        self.refresh_option_bytes(force=True)

    # ------------------------------------------------------------------ Puce
    def render_device(self) -> None:
        t = self.dev_tree
        t.delete(*t.get_children())
        api = self.app.api
        info = api.chip_rows() if api is not None and hasattr(api, "chip_rows") else None
        if not info:
            self.dev_info.configure(text="aucune puce décrite (--pack, --device)")
            return
        title, rows = info
        self.dev_info.configure(text=title)
        for section, items in rows:
            node = t.insert("", "end", text=section, open=True)
            for name, value, detail in items:
                t.insert(node, "end", text=name, values=(value, detail))

    def get_state(self) -> dict:
        return {"tab": self._tab()}

    def set_state(self, state: dict) -> None:
        tab = (state or {}).get("tab")
        for i in range(self.nb.index("end")):
            if self.nb.tab(i, "text") == tab:
                self.nb.select(i)
