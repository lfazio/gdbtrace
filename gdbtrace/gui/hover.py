"""Valeur au survol (Source, Désassemblage, jalon 34).

L'expression sous le pointeur (`expression_at` : `a.b`, `p->c`, `t[2].x` ; `register_at` dans
une instruction) est lue :

- cible arrêtée : par gdb, **dans un fil** (`pump.background`), avec son type (`whatis`) ;
  une globale scalaire y apprend sa disposition (`live_vars.classify`) pour la marche ;
- cible en marche : seulement les globales (`SymbolTable.objects`), par le canal mémoire
  (`TraceManager.live`), décodées avec la disposition apprise, sinon en hexadécimal brut.

Rien n'est évalué qui puisse changer l'état de la cible : pas d'appel de fonction, pas
d'affectation ni d'incrément (`safe_expression`, pour une sélection survolée).
"""
from __future__ import annotations

import re
import tkinter as tk

from . import highlight, theme

_IDENT = re.compile(r"\b[A-Za-z_]\w*")
# nom, puis membres (. ->) et indices simples (nom ou nombre) : jamais d'appel
_CHAIN = re.compile(r"\b[A-Za-z_]\w*(?:\s*\[\s*(?:[A-Za-z_]\w*|0[xX][0-9a-fA-F]+|\d+)\s*\]"
                    r"|\s*(?:\.|->)\s*[A-Za-z_]\w*)*")
_UNSAFE = re.compile(r"\+\+|--|(?<![=!<>])=(?!=)|\b[A-Za-z_]\w*\s*\(|[;{}]")

ARM_REGS = re.compile(r"r(?:1[0-5]|[0-9])|sp|lr|pc|ip|fp|sb|sl|[sd](?:3[01]|[12]?[0-9])"
                      r"|x?psr|apsr|primask|basepri|faultmask|control|msp|psp")
ARM_ALIASES = {"ip": "r12", "fp": "r11", "sb": "r9", "sl": "r10"}
RISCV_REGS = re.compile(r"zero|ra|sp|gp|tp|fp|t[0-6]|s(?:1[01]|[0-9])|a[0-7]|pc")

MAX_TEXT = 400              # valeur affichée au plus (un tableau entier serait illisible)
MAX_LIVE = 64               # octets lus en marche pour une globale sans disposition apprise


def expression_at(text: str, col: int) -> str:
    """Expression C sous la colonne `col` de `text` : le nom survolé et la chaîne qui le précède
    (`s->value`, `sensors[2].id`) ; dans un indice, le nom seul ; "" sur un mot-clé, un nombre,
    une ponctuation ou au-delà du texte."""
    for m in _CHAIN.finditer(text):
        if not m.start() <= col < m.end():
            continue
        for w in _IDENT.finditer(text, m.start(), m.end()):
            if not w.start() <= col < w.end():
                continue
            if w.group() in highlight.C_KEYWORDS:
                return ""
            before = text[m.start():w.start()]
            if before.count("[") > before.count("]"):        # dans un indice : le nom seul
                return w.group()
            return re.sub(r"\s+", "", text[m.start():w.end()])
        return ""
    return ""


def safe_expression(expr: str) -> bool:
    """Une sélection survolée s'évalue seulement si elle ne peut rien changer : ni affectation,
    ni ++/--, ni appel de fonction."""
    return bool(expr.strip()) and "\n" not in expr and not _UNSAFE.search(expr)


def register_at(text: str, col: int, riscv: bool = False) -> str:
    """Registre (`r0`, `sp`, `a0`…) sous la colonne `col` d'une instruction → expression gdb
    (`$r0`, alias ARM ramenés : ip → r12…), ou ""."""
    for w in _IDENT.finditer(text):
        if w.start() <= col < w.end():
            name = w.group().lower()
            if riscv:
                return f"${name}" if RISCV_REGS.fullmatch(name) else ""
            if ARM_REGS.fullmatch(name):
                return f"${ARM_ALIASES.get(name, name)}"
            return ""
    return ""


def _int_value(value: str) -> int | None:
    try:
        return int(value.split()[0], 0)
    except (ValueError, IndexError):
        return None


def _clip(text: str) -> str:
    text = " ".join(text.split()) if "\n" in text else text
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + " …"


def read_value(app, expr: str, done) -> None:
    """Lit `expr` pour l'infobulle ; `done(texte, détail)` revient dans le thread GUI. Rien si
    l'expression ne s'évalue pas (hors de portée, macro), ni sans session."""
    s = app.session
    if s is None or s.state == "disconnected":
        return
    syms = app.symbols
    glob = syms.objects.get(expr) if syms is not None and _IDENT.fullmatch(expr) else None
    if s.state == "stopped":
        def work():
            try:
                value = s.evaluate(expr)
            except Exception:  # noqa: BLE001 - hors de portée : pas d'infobulle
                return None
            if expr.startswith("$"):
                v = _int_value(value)
                return (f"{expr[1:]} = {v:#010x}  ({v})" if v is not None else f"{expr[1:]} = {value}"), ""
            try:
                typ = s.cli(f"whatis {expr}").strip()
                typ = typ.split("=", 1)[1].strip() if typ.startswith("type") else ""
            except Exception:  # noqa: BLE001
                typ = ""
            if glob is not None:
                _learn(app, s, expr, glob)
            return f"{expr} = {_clip(value)}", typ
        app.pump.background(work, then=lambda r: r and done(*r))
        return
    # cible en marche : les globales seulement, par le canal mémoire
    if glob is None:
        return
    live = getattr(app.trace, "live", None)
    if live is None:
        done(f"{expr} : cible en marche", "arrêter la cible pour lire (pas de canal mémoire)")
        return
    addr, size = glob
    layout = _layouts(app).get(expr)

    def read():
        try:
            if layout is not None and layout.addr == addr:
                from ..core.live_vars import decode
                return decode(layout, live.read(addr, layout.size)), True
            data = live.read(addr, max(1, min(size or 4, MAX_LIVE)))
        except Exception:  # noqa: BLE001
            return None
        more = " …" if size > MAX_LIVE else ""
        return " ".join(f"{b:02x}" for b in data) + more, False
    app.pump.background(read, then=lambda r: r and done(
        f"{expr} = {r[0]}", "en direct" if r[1] else f"en direct, octets bruts ({size} octets)"))


def _layouts(app) -> dict:
    d = getattr(app, "_hover_layouts", None)
    if d is None:
        d = app._hover_layouts = {}
    return d


def _learn(app, s, expr: str, glob: tuple[int, int]) -> None:
    """Disposition d'une globale scalaire, apprise à l'arrêt pour la lire en marche."""
    from ..core.live_vars import LeafLayout, classify
    addr, size = glob
    try:
        size = size or int(s.evaluate(f"sizeof({expr})").split()[0])
        cls = classify(s.ptype(expr), size)
    except Exception:  # noqa: BLE001
        return
    if cls is not None:
        _layouts(app)[expr] = LeafLayout(addr, size, cls[0], cls[1], live=True)


class HoverTip:
    """Infobulle thémée sans décor : valeur, puis détail (type, « en direct ») en encre douce."""

    def __init__(self, widget: tk.Misc, font=None):
        self.widget, self.font = widget, font
        self.win: tk.Toplevel | None = None
        self.text = ""
        self.detail = ""

    def show(self, x: int, y: int, text: str, detail: str = "") -> None:
        self.hide()
        p = theme.palette()
        w = tk.Toplevel(self.widget)
        w.withdraw()
        w.overrideredirect(True)
        frame = tk.Frame(w, background=p.border, padx=1, pady=1)
        frame.pack()
        body = tk.Frame(frame, background=p.surface)
        body.pack()
        tk.Label(body, text=text, background=p.surface, foreground=p.ink, font=self.font,
                 justify="left", anchor="w", wraplength=640, padx=6, pady=2).pack(anchor="w")
        if detail:
            tk.Label(body, text=detail, background=p.surface, foreground=p.muted,
                     justify="left", anchor="w", padx=6, pady=1).pack(anchor="w")
        w.update_idletasks()
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        x = max(0, min(x, sw - w.winfo_reqwidth() - 4))
        if y + w.winfo_reqheight() > sh:
            y = max(0, y - w.winfo_reqheight() - 24)
        w.geometry(f"+{x}+{y}")
        w.deiconify()
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.win, self.text, self.detail = w, text, detail

    def hide(self) -> None:
        if self.win is not None:
            try:
                self.win.destroy()
            except tk.TclError:
                pass
        self.win, self.text, self.detail = None, "", ""


class HoverController:
    """Survol d'une zone de code : après `DELAY` ms d'immobilité sur une expression
    (`expr_at(index)` de la vue), sa valeur dans une infobulle ; effacée au mouvement, au clic,
    à une touche ou en quittant la zone. Un jeton écarte les réponses arrivées trop tard."""

    DELAY = 400

    def __init__(self, view, text: tk.Text, expr_at):
        self.view, self.text, self.expr_at = view, text, expr_at
        self.tip = HoverTip(text, font=getattr(view, "mono", None))
        self.token = 0
        self._after = None
        self._expr = ""
        text.bind("<Motion>", self._motion, add="+")
        text.bind("<Leave>", self._leave, add="+")
        for seq in ("<ButtonPress>", "<KeyPress>", "<MouseWheel>", "<Destroy>"):
            text.bind(seq, self.cancel, add="+")

    def _leave(self, event) -> None:
        """Sortie de la zone : l'infobulle s'efface, sauf si le pointeur passe sur elle."""
        win = self.tip.win
        if win is not None:
            try:
                under = self.text.winfo_containing(event.x_root, event.y_root)
            except (tk.TclError, KeyError):
                under = None
            if under is not None and str(under).startswith(str(win)):
                return
        self.cancel()

    def _motion(self, event) -> None:
        index = self.text.index(f"@{event.x},{event.y}")
        expr = self.expr_at(index)
        if expr and expr == self._expr:
            return                       # même expression : l'infobulle (ou l'attente) reste
        self.cancel()
        self._expr = expr
        if expr:
            self._after = self.text.after(self.DELAY, self.hover_at, index,
                                          event.x_root, event.y_root)

    def cancel(self, _event=None) -> None:
        if self._after is not None:
            try:
                self.text.after_cancel(self._after)
            except tk.TclError:
                pass
        self._after = None
        self._expr = ""
        self.token += 1
        self.tip.hide()

    def hover_at(self, index: str, x_root: int | None = None, y_root: int | None = None) -> str:
        """Survol de `index` (appelé après le délai, ou directement par les tests) : rend
        l'expression lue (sa valeur arrive ensuite dans l'infobulle), ou ""."""
        self._after = None
        expr = self.expr_at(index)
        if not expr:
            return ""
        self._expr = expr
        self.token += 1
        token = self.token
        if x_root is None or y_root is None:
            box = self.text.bbox(index) or (0, 0, 0, 0)
            x_root = self.text.winfo_rootx() + box[0]
            y_root = self.text.winfo_rooty() + box[1]

        def done(text: str, detail: str) -> None:
            if token != self.token:
                return                   # le pointeur a bougé entre-temps
            try:
                if not self.text.winfo_exists():
                    return
            except tk.TclError:
                return
            self.tip.show(x_root + 12, y_root + 18, text, detail)
        read_value(self.view.app, expr, done)
        return expr

    def destroy(self) -> None:
        self.cancel()
