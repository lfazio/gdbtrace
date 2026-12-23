"""Vues détachables de GdbTrace.

Chaque vue est un `ttk.Frame`. Le `ViewManager` peut l'afficher dans un onglet d'un
`ttk.Notebook` ou la détacher dans un `Toplevel` (fenêtre flottante). Comme un
widget tkinter ne peut pas changer de parent, détacher = détruire et recréer la vue
avec le nouveau parent ; l'état utile est transmis via `get_state()`/`set_state()`.

Couleurs : aucune en dur dans une vue. `apply_theme(p)` reçoit les jetons du thème
(`gui/theme.Palette`) à la création de la vue et à chaque changement de thème ; les widgets
tk classiques (`Text`, `Listbox`, `Menu`, `Toplevel`) viennent de `gui/theme`.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import TYPE_CHECKING, Any, Callable

from . import theme

if TYPE_CHECKING:
    from .app import App


def mono_font() -> tkfont.Font:
    f = tkfont.nametofont("TkFixedFont").copy()
    f.configure(size=10)
    return f


#: tags des `Treeview` communs à toutes les vues → jeton d'encre de la palette
TREE_TAGS = {"changed": "changed", "disabled": "dim", "dim": "dim", "missing": "dim",
             "unread": "dim", "unknown": "dim", "off": "dim", "error": "error"}


def insert_rows(tree: ttk.Treeview, rows: list[tuple[str, tuple, tuple]]) -> tuple[str, ...]:
    """Ajoute des lignes (texte, tags, valeurs) à la fin d'un Treeview, en un seul appel Tk, et
    rend leurs identifiants : un appel par ligne attend le GIL à chaque fois quand un fil décode
    la trace (une demi-seconde pour 2000 lignes)."""
    if not rows:
        return ()
    ids = tree.tk.call("apply", "{w rows} {set ids {}; foreach row $rows {lassign $row text tags values; "
                       "lappend ids [$w insert {} end -text $text -tags $tags -values $values]}; "
                       "return $ids}", str(tree), tuple(rows))
    return tuple(str(i) for i in tree.tk.splitlist(ids))


class View(ttk.Frame):
    title = "Vue"
    #: identifiant stable pour la sauvegarde du layout
    kind = "view"

    def __init__(self, master: tk.Misc, app: "App", **kw: Any):
        super().__init__(master, **kw)
        self.app = app
        self.mono = mono_font()

    # ---- cycle de vie, à surcharger
    @property
    def trace_settling(self) -> bool:
        """La trace d'instructions change encore : cible en marche, ou trace reçue en cours de
        décodage (le décodage rattrape un SWO saturé). Les vues qui la dessinent en entier
        (liste, Timing, couverture) attendent : redessiner à chaque paquet gèle le GUI."""
        if self.session is not None and self.session.state == "running":
            return True
        trace = getattr(self.app, "trace", None)
        return trace is not None and trace.etm_pending()

    @property
    def shown(self) -> bool:
        """La vue est à l'écran (onglet sélectionné, fenêtre ouverte). Les rendus périodiques
        des vues cachées sont du temps GUI perdu : ils attendent `<Map>` (`redraw_when_shown`)."""
        try:
            return bool(self.winfo_ismapped())
        except tk.TclError:
            return False

    def redraw_when_shown(self, render: Callable[[], object]) -> None:
        """`render()` dès que la vue redevient visible (onglet choisi)."""
        self.bind("<Map>", lambda e: render() if e.widget is self else None, add="+")

    def refresh(self) -> None:
        """Relit l'état de la cible. Appelé dans le thread GUI quand la cible est arrêtée."""

    def on_running(self) -> None:
        """La cible repart."""

    def on_disconnected(self) -> None:
        """Session fermée."""

    def apply_theme(self, p: "theme.Palette") -> None:
        """Couleurs de la vue (tags de `Text` et de `Treeview`, canvas) d'après les jetons `p`.
        Appelé à la création (avant `set_state` et `refresh`) et à chaque changement de thème.
        Par défaut : les tags communs des `Treeview` de la vue (`TREE_TAGS`) ; une vue qui
        surcharge appelle `super().apply_theme(p)` puis pose ses propres couleurs."""
        for tv in self.descendants(ttk.Treeview):
            for tag, token in TREE_TAGS.items():
                tv.tag_configure(tag, foreground=getattr(p, token))

    def descendants(self, cls: type) -> list:
        """Widgets de la classe `cls` contenus dans la vue (à toute profondeur)."""
        out, todo = [], list(self.winfo_children())
        while todo:
            w = todo.pop()
            if isinstance(w, cls):
                out.append(w)
            todo.extend(w.winfo_children())
        return out

    def get_state(self) -> dict:
        return {}

    def set_state(self, state: dict) -> None:
        pass

    def destroy(self) -> None:
        self.app.views.forget(self)
        # le rappel d'un `trace_add` est une commande Tcl qui tient la vue, et la vue tient la
        # variable : un cycle que le ramasse-miettes ne voit pas (vue détruite jamais libérée,
        # ou libérée au hasard dans un fil de travail)
        for var in list(vars(self).values()):
            if isinstance(var, tk.Variable):
                try:
                    for modes, cb in var.trace_info():
                        var.trace_remove(modes, cb)
                except tk.TclError:
                    pass
        super().destroy()

    # ---- utilitaires
    @property
    def session(self):
        return self.app.session

    @property
    def connected(self) -> bool:
        return self.app.session is not None and self.app.session.state != "disconnected"

    @property
    def stopped(self) -> bool:
        return self.app.session is not None and self.app.session.state == "stopped"


class ViewManager:
    def __init__(self, app: "App"):
        self.app = app
        self.views: list[View] = []
        self.toplevels: dict[View, tk.Misc] = {}
        self.notebooks: dict[str, ttk.Notebook] = {}

    def register_notebook(self, name: str, nb: ttk.Notebook) -> None:
        self.notebooks[name] = nb
        nb.bind("<Button-3>", lambda e, n=nb: self._tab_menu(e, n))
        nb.bind("<Double-Button-1>", lambda e, n=nb: self._detach_at(e, n))

    # ---- création
    def open(self, cls: type[View], where: str | None = None, state: dict | None = None,
             geometry: str | None = None) -> View:
        """where = nom d'un notebook, ou None pour une fenêtre flottante."""
        if where in self.notebooks:
            nb = self.notebooks[where]
            view = cls(nb, self.app)
            nb.add(view, text=view.title)
            nb.select(view)
        else:
            top = theme.Toplevel(self.app.root)
            top.title(f"{cls.title} — gdbtrace")
            if geometry:
                top.geometry(geometry)
            view = cls(top, self.app)
            view.pack(fill="both", expand=True)
            self.toplevels[view] = top
            top.protocol("WM_DELETE_WINDOW", view.destroy)
            menu = theme.Menu(top, tearoff=False)
            for name in self.notebooks:
                menu.add_command(label=f"Ancrer dans « {name} »",
                                 command=lambda v=view, n=name: self.move(v, n))
            top.bind("<Button-3>", lambda e, m=menu: m.tk_popup(e.x_root, e.y_root))
        self.app.safe(view.apply_theme, self.app.palette)
        if state:
            view.set_state(state)
        self.views.append(view)
        if self.app.session and self.app.session.state == "stopped":
            self.app.safe(view.refresh)
        return view

    def forget(self, view: View) -> None:
        if view in self.views:
            self.views.remove(view)
        top = self.toplevels.pop(view, None)
        if top is not None:
            self.app.root.after_idle(top.destroy)

    def move(self, view: View, where: str | None) -> View:
        cls, state = type(view), view.get_state()
        view.destroy()
        return self.open(cls, where, state)

    def where(self, view: View) -> str | None:
        for name, nb in self.notebooks.items():
            if str(view) in nb.tabs():
                return name
        return None

    def find(self, cls: type[View]) -> View | None:
        return next((v for v in self.views if type(v) is cls), None)

    def show(self, cls: type[View], where: str | None = None) -> View:
        """Ouvre la vue si elle n'existe pas encore, sinon la met au premier plan."""
        v = self.find(cls)
        if v is None:
            return self.open(cls, where)
        name = self.where(v)
        if name:
            self.notebooks[name].select(v)
        elif v in self.toplevels:
            self.toplevels[v].deiconify()
            self.toplevels[v].lift()
        return v

    # ---- diffusion d'événements
    def refresh_all(self) -> None:
        """Après un arrêt (ou un changement de frame, de mémoire…) : les vues à l'écran tout de
        suite, les autres une par une par la pompe, chacune son rappel. Tout rafraîchir d'un
        seul tenant figeait l'interface (0,9 s sur la F446, plus de la moitié pour des vues
        cachées) ; la pompe rend la main à Tk dès qu'un tour dépasse 100 ms. Une vue en attente
        n'est plus rafraîchie si la cible a repris entre-temps, ou si un rafraîchissement plus
        récent s'en charge (`_refresh_token`)."""
        s = getattr(self.app, "session", None)
        if s is not None and s.non_stop:        # non-stop : les vues lisent le thread suivi
            self.app.safe(s.select_focus)
        self._refresh_token = token = getattr(self, "_refresh_token", 0) + 1
        pump = getattr(self.app, "pump", None)
        later = []
        for v in list(self.views):
            if pump is None or self.visible(v):
                self.app.safe_refresh(v.refresh)
            else:
                later.append(v)
        stop = s.stop_count if s is not None else None
        for v in later:
            pump.post(self._refresh_later, v, token, stop)

    def visible(self, view: View) -> bool:
        """La vue sera à l'écran au prochain dessin : onglet choisi de son notebook, ou fenêtre
        flottante ouverte. Plus tôt que `View.shown` (`winfo_ismapped`) : un onglet choisi dans le
        même rappel n'est pas encore affiché."""
        try:
            top = self.toplevels.get(view)
            if top is not None:
                return top.state() not in ("withdrawn", "iconic")
            name = self.where(view)
            return view.shown if name is None else self.notebooks[name].select() == str(view)
        except tk.TclError:
            return False

    def _refresh_later(self, view: View, token: int, stop: int | None) -> None:
        if token != self._refresh_token or view not in self.views:
            return
        s = getattr(self.app, "session", None)
        if s is not None and (s.state != "stopped" or s.stop_count != stop):
            return                              # cible repartie : le prochain arrêt la rafraîchira
        if getattr(self.app, "busy", None):
            # programmation de la flash : gdb occupé, la vue l'attendrait (1,5 s sur la F446) ;
            # elle repasse ensuite, sauf si l'arrêt d'après programmation la rafraîchit
            self.app.root.after(100, self.app.pump.post, self._refresh_later, view, token, stop)
            return
        if s is not None and s.non_stop:
            self.app.safe(s.select_focus)
        self.app.safe_refresh(view.refresh)

    def running_all(self) -> None:
        for v in list(self.views):
            self.app.safe(v.on_running)

    def disconnected_all(self) -> None:
        for v in list(self.views):
            self.app.safe(v.on_disconnected)

    # ---- layout
    def layout(self) -> list[dict]:
        out = []
        for v in self.views:
            entry = {"kind": v.kind, "where": self.where(v), "state": v.get_state()}
            if v in self.toplevels:
                entry["geometry"] = self.toplevels[v].geometry()
            out.append(entry)
        return out

    # ---- menus d'onglets
    def _tab_at(self, event, nb: ttk.Notebook) -> View | None:
        try:
            idx = nb.index(f"@{event.x},{event.y}")
        except tk.TclError:
            return None
        widget = self.app.root.nametowidget(nb.tabs()[idx])
        return widget if isinstance(widget, View) else None

    def _detach_at(self, event, nb: ttk.Notebook) -> None:
        v = self._tab_at(event, nb)
        if v is not None:
            self.move(v, None)

    def _tab_menu(self, event, nb: ttk.Notebook) -> None:
        v = self._tab_at(event, nb)
        if v is None:
            return
        m = theme.Menu(nb, tearoff=False)
        m.add_command(label="Détacher (fenêtre flottante)", command=lambda: self.move(v, None))
        for name in self.notebooks:
            if self.notebooks[name] is not nb:
                m.add_command(label=f"Déplacer vers « {name} »", command=lambda n=name: self.move(v, n))
        m.add_separator()
        m.add_command(label="Fermer", command=v.destroy)
        m.tk_popup(event.x_root, event.y_root)
