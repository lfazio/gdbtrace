"""Page d'accueil (jalon 33) : en tête du panneau du code, sélectionnée au lancement sans
session (ni ELF ni configuration). Démarrer (ouvrir ou créer une configuration, ouvrir un ELF,
palette de commandes), configurations et ELF récents (ouvrir, connecter, lancer, retirer ; un
fichier disparu est grisé), outils trouvés sur la machine.

Un ELF récent se lance par `App.open_elf` : programmé dans la cible s'il y en a une, sinon
session avec les options par défaut (QEMU pour un ELF Cortex-M ou RISC-V, programme de l'hôte
sinon). Listes relues à chaque changement des récents (`on_recent_changed`)."""
from __future__ import annotations

import os
import shutil
import time
import tkinter as tk
from tkinter import ttk

from ..gui import theme
from ..gui.view_base import View

#: outils cherchés dans le PATH (Environnement)
TOOLS = ("gdb-multiarch", "qemu-system-arm", "qemu-system-riscv32", "openocd",
         "ST-LINK_gdbserver", "arm-none-eabi-gcc")


def _date(path: str) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
    except OSError:
        return "introuvable"


class HomeView(View):
    title = "Accueil"
    kind = "home"

    def __init__(self, master, app, **kw):
        super().__init__(master, app, **kw)
        # défilante : le panneau du code est souvent bas (console en dessous)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        outer = ttk.Frame(self.canvas, padding=(16, 12))
        self._window = self.canvas.create_window(0, 0, window=outer, anchor="nw")
        outer.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._resized)
        for w in (self.canvas, outer):
            w.bind("<Button-4>", lambda _e: self.canvas.yview_scroll(-2, "units"))
            w.bind("<Button-5>", lambda _e: self.canvas.yview_scroll(2, "units"))
            w.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.outer = outer
        self.heading = ttk.Label(outer, text="GdbTrace", font=("TkDefaultFont", 18, "bold"))
        self.heading.pack(anchor="w")
        self.subtitle = ttk.Label(outer, text="Débogueur Cortex-M et RISC-V, avec trace "
                                              "(ITM, ETM, MTB), sur gdb", justify="left")
        self.subtitle.pack(anchor="w", pady=(0, 10))

        # Démarrer : boutons à la ligne selon la largeur (_flow)
        self.start = ttk.Frame(outer)
        self.start.pack(fill="x", pady=(0, 6))
        key = app.commands.key("display.palette")
        self.start_buttons = [theme.button(self.start, text, fn, kind=kind, icon=icon) for text, fn, kind, icon in (
            ("Ouvrir une configuration…", lambda: app.commands.run("config.open"), "primary", "folder2-open"),
            ("Nouvelle configuration…", lambda: app.commands.run("config.new"), "secondary-outline", "plus-lg"),
            ("Ouvrir un ELF…", lambda: app.commands.run("file.program"), "secondary-outline", "cpu"),
            (f"Palette de commandes ({key})" if key else "Palette de commandes",
             lambda: app.commands.run("display.palette"), "secondary-outline", "search"))]
        # refait à chaque changement de largeur, et quand un bouton prend sa taille finale
        # (style, icône) : sinon la première disposition, calculée trop tôt, reste
        self._flow_pending = False
        for w in (self.start, *self.start_buttons):
            w.bind("<Configure>", lambda _e: self._schedule_flow(), add="+")
        self._flow()

        # configurations récentes
        cf = ttk.Labelframe(outer, text="Configurations récentes", padding=6)
        cf.pack(fill="both", expand=True, pady=(0, 8))
        self.configs = self._tree(cf, (("#0", "Nom", 170), ("elf", "ELF", 130),
                                       ("server", "Serveur", 70), ("date", "Modifiée", 140),
                                       ("path", "Chemin", 320)))
        self.configs.bind("<Double-1>", lambda _e: self.open_config())
        self.configs.bind("<Return>", lambda _e: self.open_config())
        bar = ttk.Frame(cf)
        bar.pack(fill="x", pady=(4, 0))
        theme.button(bar, "Ouvrir", self.open_config, kind="secondary-outline").pack(side="left")
        theme.button(bar, "Connecter", self.connect_config, kind="success").pack(side="left", padx=4)
        theme.button(bar, "Retirer de la liste", lambda: self.forget("config"),
                     kind="secondary-link").pack(side="left")

        # ELF récents
        ef = ttk.Labelframe(outer, text="ELF récents", padding=6)
        ef.pack(fill="both", expand=True, pady=(0, 8))
        self.elfs = self._tree(ef, (("#0", "Nom", 170), ("date", "Modifié", 140),
                                    ("dir", "Dossier", 440)))
        self.elfs.bind("<Double-1>", lambda _e: self.open_elf())
        self.elfs.bind("<Return>", lambda _e: self.open_elf())
        bar = ttk.Frame(ef)
        bar.pack(fill="x", pady=(4, 0))
        theme.button(bar, "Lancer", self.open_elf, kind="success").pack(side="left")
        theme.button(bar, "Retirer de la liste", lambda: self.forget("elf"),
                     kind="secondary-link").pack(side="left", padx=4)

        # environnement
        env = ttk.Labelframe(outer, text="Environnement", padding=6)
        env.pack(fill="x")
        self.tools: dict[str, ttk.Label] = {}
        for i, name in enumerate(TOOLS):
            lbl = ttk.Label(env, text="")
            lbl.grid(row=i // 3, column=i % 3, sticky="w", padx=(0, 14))
            self.tools[name] = lbl
        self.render()

    def _resized(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)
        self.subtitle.configure(wraplength=max(200, event.width - 40))

    def _schedule_flow(self) -> None:
        if not self._flow_pending:
            self._flow_pending = True
            self.after_idle(self._flow)

    def _flow(self) -> None:
        """Boutons de Démarrer sur autant de lignes que la largeur le demande."""
        self._flow_pending = False
        if not self.winfo_exists():
            return
        width = max(self.start.winfo_width(), 1)
        x = y = row_h = 0
        for b in self.start_buttons:
            w, h = b.winfo_reqwidth(), b.winfo_reqheight()
            if x and x + w > width:
                x, y, row_h = 0, y + row_h + 6, 0
            b.place(x=x, y=y)
            x, row_h = x + w + 6, max(row_h, h)
        height = y + row_h + 6
        if int(self.start.cget("height") or 0) != height:
            self.start.configure(height=height)

    def _tree(self, master, cols) -> ttk.Treeview:
        box = ttk.Frame(master)
        box.pack(fill="both", expand=True)
        tree = ttk.Treeview(box, columns=[c for c, _t, _w in cols[1:]], selectmode="browse", height=4)
        for col, text, width in cols:
            tree.heading(col, text=text, anchor="w")
            tree.column(col, width=width, stretch=col in ("#0", "path", "dir"))
        sb = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        return tree

    # ------------------------------------------------------------------ rendu
    def apply_theme(self, p) -> None:
        super().apply_theme(p)
        self.canvas.configure(background=p.surface)
        for tree in (self.configs, self.elfs):
            tree.tag_configure("missing", foreground=p.dim)
        self.subtitle.configure(foreground=p.ink2)
        self._render_tools()

    def render(self) -> None:
        from ..core.config import ConfigError, SessionConfig
        self.configs.delete(*self.configs.get_children())
        for path in self.app.recent_configs:
            name, elf, server, tags = os.path.splitext(os.path.basename(path))[0], "", "", ()
            if os.path.isfile(path):
                try:
                    cfg = SessionConfig.load(path)
                    name, server = cfg.name, cfg.server
                    elf = os.path.basename(str((cfg.data.get("cible") or {}).get("elf") or ""))
                except ConfigError as exc:
                    elf = f"illisible : {exc}"
            else:
                tags = ("missing",)
            self.configs.insert("", "end", iid=path, text=name, tags=tags,
                                values=(elf, server, _date(path), path))
        self.elfs.delete(*self.elfs.get_children())
        for path in self.app.recent_elfs:
            file = path.split("@")[0]
            self.elfs.insert("", "end", iid=path, text=os.path.basename(file),
                             values=(_date(file), os.path.dirname(file)),
                             tags=() if os.path.isfile(file) else ("missing",))
        for tree in (self.configs, self.elfs):
            kids = tree.get_children()
            if kids and not tree.selection():
                tree.selection_set(kids[0])
        self._render_tools()

    def _render_tools(self) -> None:
        p = self.app.palette
        for name, lbl in self.tools.items():
            found = shutil.which(name) is not None
            lbl.configure(text=f"{'✓' if found else '✗'} {name}",
                          foreground=p.success if found else p.muted)

    def on_recent_changed(self) -> None:
        self.render()

    # ------------------------------------------------------------------ actions
    def _selected(self, tree: ttk.Treeview) -> str | None:
        sel = tree.selection()
        return sel[0] if sel else None

    def open_config(self) -> bool:
        path = self._selected(self.configs)
        if path is None:
            return False
        if not os.path.isfile(path):
            self.app.report_error(f"configuration introuvable : {path}")
            return False
        return bool(self.app.open_config(path))

    def connect_config(self) -> None:
        if self.open_config():
            self.app.connect_config()

    def open_elf(self) -> None:
        path = self._selected(self.elfs)
        if path is None:
            return
        if not os.path.isfile(path.split("@")[0]):
            self.app.report_error(f"ELF introuvable : {path}")
            return
        self.app.open_elf(path)

    def forget(self, what: str) -> None:
        tree = self.configs if what == "config" else self.elfs
        path = self._selected(tree)
        if path is None:
            return
        if what == "config":
            self.app.recent_configs = [p for p in self.app.recent_configs if p != path]
        else:
            self.app.recent_elfs = [p for p in self.app.recent_elfs if p != path]
        self.app.recent_changed()
