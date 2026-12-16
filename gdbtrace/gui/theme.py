"""Thème de l'IHM (jalon 32) : ttkbootstrap, clair ou sombre, et la palette des vues.

ttkbootstrap habille les widgets ttk (15 familles de thèmes, chacune claire et sombre). Les
widgets tk classiques n'en profitent que par ses propres classes : le code prend `Text`,
`Listbox`, `Menu`, `Toplevel` **ici**, jamais dans tkinter, et ils suivent le thème, bascule
comprise. Une couleur passée explicitement à l'un d'eux est écrasée par le thème : leurs
couleurs propres passent par des tags.

Les vues n'ont aucune couleur en dur : elles lisent des jetons sémantiques (`Palette` :
ligne courante, valeur changée, adresse, couverture…) calculés depuis les couleurs du thème,
dans `View.apply_theme`, appelé à la création de la vue et à chaque changement de thème. Une
encre est rendue lisible sur son fond (`legible`, 4,5:1) : les 30 thèmes restent lisibles.

Les graphiques (Timing, Temps des tâches, Variables tracées) gardent leur propre surface et
la palette catégorielle de référence, validée en clair et en sombre (`Chart`) : une couleur
suit son entité, pas le thème.

Sans ttkbootstrap (installation ancienne) : thème ttk « clam » et la palette claire d'avant.

`Style` de ttkbootstrap est un singleton lié à la première racine : `ttkbootstrap.App.destroy`
le remet à zéro, une racine `tk.Tk` détruite le laisse périmé (`reset_if_stale`, `release`).
"""
from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass, field
from tkinter import ttk

try:  # pragma: no cover - selon l'installation
    import ttkbootstrap as tb
    from ttkbootstrap.style import Style as _Style
    AVAILABLE = True
except Exception:  # noqa: BLE001 - absent ou cassé : IHM au thème ttk de base
    tb = None
    _Style = None
    AVAILABLE = False

if AVAILABLE:
    Text, Listbox, Menu = tb.Text, tb.Listbox, tb.Menu

    class Toplevel(tb.Toplevel):
        """`ttkbootstrap.Toplevel` au contrat de `tk.Toplevel` : le parent en premier argument
        (celui de ttkbootstrap est le titre)."""

        def __init__(self, master: tk.Misc | None = None, **kw):
            super().__init__(master=master, iconphoto=None, **kw)
else:
    Text, Listbox, Menu, Toplevel = tk.Text, tk.Listbox, tk.Menu, tk.Toplevel

DEFAULT_FAMILY = "bootstrap"
#: les familles montrées en premier dans le menu (les autres suivent par ordre alphabétique)
PREFERRED = ("bootstrap", "nord", "one", "solarized", "gruvbox", "catppuccin", "tokyo-night")


def version() -> str | None:
    return getattr(tb, "__version__", None) if AVAILABLE else None


# ====================================================================== couleurs
def _rgb(c: str) -> tuple[float, float, float]:
    c = c.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(v * 255))) for v in rgb)


def mix(a: str, b: str, t: float) -> str:
    """`t` de `a` pour `1 - t` de `b` (un fond teinté : mix(danger, fond, 0.2))."""
    ra, rb = _rgb(a), _rgb(b)
    return _hex(tuple(t * x + (1 - t) * y for x, y in zip(ra, rb)))


def luminance(c: str) -> float:
    """Luminance relative (WCAG 2)."""
    def lin(v):
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(v) for v in _rgb(c))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def legible(c: str, bg: str, ratio: float = 4.5) -> str:
    """`c` assombrie (fond clair) ou éclaircie (fond sombre) juste assez pour atteindre
    `ratio` de contraste sur `bg` ; inchangée si elle l'atteint déjà."""
    if contrast(c, bg) >= ratio:
        return c
    toward = "#000000" if luminance(bg) > 0.18 else "#ffffff"
    out = c
    for k in range(1, 21):
        out = mix(toward, c, k / 20)
        if contrast(out, bg) >= ratio:
            return out
    return out


def legible_on(c: str, grounds, dark: bool, ratio: float = 4.5) -> str:
    """`c` éclaircie (thème sombre) ou assombrie (clair) jusqu'à `ratio` sur chacun des fonds
    `grounds` (une encre posée aussi sur la ligne courante ou un résultat de recherche)."""
    if all(contrast(c, g) >= ratio for g in grounds):
        return c
    toward = "#ffffff" if dark else "#000000"
    out = c
    for k in range(1, 41):
        out = mix(toward, c, k / 40)
        if all(contrast(out, g) >= ratio for g in grounds):
            return out
    return out


# ====================================================================== palette des vues
@dataclass(frozen=True)
class Palette:
    """Jetons sémantiques des vues (encres et fonds), d'après le thème."""
    dark: bool = False
    # interface
    surface: str = "#dcdad5"
    ink: str = "#000000"
    ink2: str = "#52514e"
    muted: str = "#777777"
    border: str = "#9e9a91"
    # zones de texte (code, console, mémoire, listes)
    code_bg: str = "#ffffff"
    code_fg: str = "#000000"
    # couleurs du thème, lisibles sur code_bg
    accent: str = "#3050a0"
    danger: str = "#d00000"
    success: str = "#208020"
    warning: str = "#a05000"
    info: str = "#1f5f8b"
    # textes sémantiques
    current: str = "#fff2a8"          # fond de la ligne courante
    hit: str = "#fff1a8"              # fond d'un résultat de recherche
    changed: str = "#d00000"          # valeur changée depuis l'arrêt précédent
    dim: str = "#888888"              # secondaire, illisible, désactivé
    addr: str = "#3050a0"
    func: str = "#3050a0"
    exc: str = "#a05000"              # exceptions (trace)
    task: str = "#207020"             # changements de tâche (trace)
    error: str = "#b00020"
    note: str = "#8a5a00"             # messages d'action, compte approché
    gutter: str = "#909090"
    src: str = "#2f6f3f"              # ligne C dans le désassemblage mêlé
    src_bg: str = "#f4f7f2"
    srcno: str = "#7a9a80"
    # couverture
    cov_ok_bg: str = "#d6f2d6"
    cov_partial_bg: str = "#fbe7b5"
    cov_never_bg: str = "#f6d6d6"
    cov_ok_ink: str = "#1d6b2f"
    cov_partial_ink: str = "#8a5a00"
    cov_never_ink: str = "#a01f1f"
    # vue Source : coloration syntaxique, ligne du curseur, ligne à breakpoint, chaleur de la
    # marge (exécutions, profil : trois niveaux)
    syn_keyword: str = "#0033b3"
    syn_type: str = "#00627a"
    syn_comment: str = "#5f6670"
    syn_string: str = "#067d17"
    syn_number: str = "#9a4600"
    syn_preproc: str = "#7a2fa0"
    cursor_bg: str = "#eef3fb"
    bp_bg: str = "#fbeaea"
    heat: tuple = ("#fdf3dc", "#fbe3ad", "#f7cf7a")
    # RTOS
    stackwarn_bg: str = "#ffd8d8"
    overflow_bg: str = "#ff9090"
    followed_bg: str = "#e4d8f4"
    followed: str = "#6a3d9a"
    state_inks: dict = field(default_factory=lambda: {
        "Running": "#107010", "Ready": "#000000", "Blocked": "#2050a0",
        "Suspended": "#888888", "Deleted": "#b00000"})
    # ITM, terminal, console
    port_inks: tuple = ("#000000", "#2050a0", "#107010", "#a05000", "#800080", "#007070")
    rtt: str = "#1d4f91"
    semihosting: str = "#000000"
    console_gdb: str = "#707070"
    console_target: str = "#007000"

    def on(self, bg: str) -> str:
        """Encre du texte ordinaire sur un fond teinté (ligne courante, débordement…)."""
        return legible(self.code_fg, bg)


#: la palette d'avant le jalon 32 (repli sans ttkbootstrap)
FALLBACK = Palette()


def _palette_from(colors, dark: bool) -> Palette:
    c = colors.get
    bg, fg, ibg, ifg = c("bg"), c("fg"), c("inputbg"), c("inputfg")

    def back(name: str, t: float) -> str:   # fond teinté (son texte : `Palette.on`)
        return mix(c(name), ibg, t)

    # ligne courante, résultat de recherche : teinte plus légère en sombre (le jaune y éclaire
    # trop le fond, les encres posées dessus devraient alors trop s'éclaircir)
    current = back("warning", 0.20 if dark else 0.32)
    hit = back("warning", 0.16 if dark else 0.26)
    grounds = (ibg, bg, current, hit)

    def ink(color: str) -> str:   # lisible sur les zones de texte, le fond et les surlignages
        return legible_on(color, grounds, dark)

    accent, danger, success = ink(c("primary")), ink(c("danger")), ink(c("success"))
    warning, info, secondary = ink(c("warning")), ink(c("info")), ink(c("secondary"))
    muted = ink(mix(fg, bg, 0.55))
    src_bg = back("success", 0.08)
    cursor_bg = back("primary", 0.07 if dark else 0.08)
    bp_bg = back("danger", 0.12 if dark else 0.10)
    code_grounds = grounds + (cursor_bg, bp_bg)

    def syn(color: str) -> str:   # coloration : lisible aussi sur le curseur et un breakpoint
        return legible_on(color, code_grounds, dark)
    heat = tuple(back("warning", k) for k in ((0.14, 0.26, 0.40) if dark else (0.14, 0.28, 0.46)))
    cov = {"ok": back("success", 0.20), "partial": back("warning", 0.24),
           "never": back("danger", 0.20)}
    return Palette(
        dark=dark, surface=bg, ink=fg, ink2=ink(mix(fg, bg, 0.75)), muted=muted,
        border=c("border"), code_bg=ibg, code_fg=ifg,
        accent=accent, danger=danger, success=success, warning=warning, info=info,
        current=current, hit=hit,
        changed=danger, dim=muted, addr=accent, func=accent, exc=warning, task=success,
        error=danger, note=warning, gutter=muted,
        src=legible(success, src_bg), src_bg=src_bg,
        srcno=legible(mix(c("success"), ibg, 0.55), src_bg),
        cov_ok_bg=cov["ok"], cov_partial_bg=cov["partial"], cov_never_bg=cov["never"],
        cov_ok_ink=legible(success, cov["ok"]), cov_partial_ink=legible(warning, cov["partial"]),
        cov_never_ink=legible(danger, cov["never"]),
        syn_keyword=syn(c("primary")), syn_type=syn(c("info")),
        syn_comment=syn(mix(fg, bg, 0.55)), syn_string=syn(c("success")),
        syn_number=syn(c("warning")), syn_preproc=syn(mix(c("primary"), c("danger"), 0.5)),
        cursor_bg=cursor_bg, bp_bg=bp_bg, heat=heat,
        stackwarn_bg=back("danger", 0.18), overflow_bg=back("danger", 0.42),
        followed_bg=back("primary", 0.20), followed=legible(accent, back("primary", 0.20)),
        state_inks={"Running": success, "Ready": ifg, "Blocked": accent, "Suspended": muted,
                    "Deleted": danger},
        port_inks=(ifg, accent, success, warning, secondary, info),
        rtt=accent, semihosting=ifg, console_gdb=muted, console_target=success)


def hint(master, text: str, **kw) -> ttk.Label:
    """Libellé d'aide d'une boîte de dialogue (encre secondaire du thème en cours)."""
    return ttk.Label(master, text=text, foreground=palette().ink2, **kw)


#: fonds des badges sans ttkbootstrap (texte blanc), par sorte
FALLBACK_BADGES = {"primary": "#6a3d9a", "secondary": "#8a8a8a", "success": "#208020",
                   "info": "#1f5f8b", "warning": "#8a3c00", "danger": "#b03030"}


def badge(master, kind: str = "secondary", pad: tuple[int, int] = (4, 1), **kw) -> tk.Widget:
    """Étiquette pleine (barre d'état, bandeaux) : fond de la couleur `kind` du thème (primary,
    secondary, success, info, warning, danger), texte contrasté ; suit les bascules de thème."""
    if AVAILABLE:
        w = tb.Label(master, bootstyle=f"@{kind}", padding=pad, **kw)
    else:
        w = tk.Label(master, fg="white", bg=FALLBACK_BADGES[kind], padx=pad[0], pady=pad[1], **kw)
    w.badge_kind = kind
    return w


def button(master, text: str = "", command=None, *, kind: str | None = None,
           icon: str | None = None, glyph: str = "", icon_only: bool = False,
           tip: str | None = None, **kw) -> ttk.Button:
    """Bouton du thème : `kind` (bootstyle : success, danger, secondary-outline…) et `icon` (nom
    Bootstrap Icons) avec ttkbootstrap ; sans lui, un `ttk.Button` dont le texte est précédé de
    `glyph` (« ▶ »). `tip` : info-bulle (ttkbootstrap seulement)."""
    if AVAILABLE:
        if kind:
            kw["bootstyle"] = kind
        if icon:
            kw["icon"] = icon
            if icon_only:
                kw["icon_only"] = True
        b = tb.Button(master, text=text, command=command, **kw)
        b.tip = tooltip(b, tip) if tip else None
    else:
        label = f"{glyph} {text}".strip() if not icon_only or not glyph else glyph
        b = ttk.Button(master, text=label or text, command=command, **kw)
        b.tip = None
    return b


def set_tip(w, text: str) -> None:
    """Change l'info-bulle d'un bouton fait par `button` (sans effet sans ttkbootstrap)."""
    tip = getattr(w, "tip", None)
    if tip is not None:
        tip.text = text
    elif AVAILABLE:
        w.tip = tooltip(w, text)


def set_icon(w, icon: str) -> None:
    """Change l'icône d'un bouton fait par `button` (sans effet sans ttkbootstrap)."""
    if AVAILABLE:
        w.configure(icon=icon)


def tooltip(w, text: str):
    """Info-bulle (ttkbootstrap) ; rien sans lui."""
    if not AVAILABLE:
        return None
    from ttkbootstrap.widgets.tooltip import ToolTip
    return ToolTip(w, text=text, delay=500)


def set_badge(w, kind: str | None = None, **kw) -> None:
    """Change la sorte d'un badge (`badge`) et ses options (texte…)."""
    if kind is not None and kind != getattr(w, "badge_kind", None):
        if AVAILABLE:
            kw["bootstyle"] = f"@{kind}"
        else:
            kw["bg"] = FALLBACK_BADGES[kind]
        w.badge_kind = kind
    if kw:
        w.configure(**kw)


# ====================================================================== graphiques
@dataclass(frozen=True)
class Chart:
    """Palette catégorielle de référence et chrome des graphiques, validés en clair et en sombre
    (même huit teintes, pas recalés pour la surface sombre ; ordre fixe, jamais cyclé)."""
    dark: bool
    slots: tuple
    other: str          # « Autres » : gris neutre, jamais une teinte générée
    surface: str
    ink: str
    ink2: str
    muted: str
    grid: str
    axis: str
    tip: str            # fond des info-bulles posées sur le graphique
    #: encre d'une étiquette posée sur une teinte (blanc, sauf sur le jaune et le gris en clair)
    label_inks: tuple
    other_label: str

    def label_ink(self, slot: int | None) -> str:
        return self.other_label if slot is None else self.label_inks[slot]

    def color(self, slot: int | None) -> str:
        return self.other if slot is None else self.slots[slot]


CHART_LIGHT = Chart(
    dark=False,
    slots=("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6"),
    other="#c3c2b7", surface="#fcfcfb", ink="#0b0b0b", ink2="#52514e", muted="#898781",
    grid="#e1e0d9", axis="#c3c2b7", tip="#ffffff",
    label_inks=("#ffffff", "#ffffff", "#ffffff", "#0b0b0b", "#ffffff", "#ffffff", "#ffffff"),
    other_label="#0b0b0b")
CHART_DARK = Chart(
    dark=True,
    slots=("#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#0ca30c", "#9085e9"),
    other="#5f5e5a", surface="#1a1a19", ink="#f0efec", ink2="#c3c2b7", muted="#898781",
    grid="#2c2c2a", axis="#383835", tip="#262625",
    label_inks=("#ffffff",) * 7, other_label="#ffffff")


def chart(dark: bool) -> Chart:
    return CHART_DARK if dark else CHART_LIGHT


# ====================================================================== racine et thème
def theme_name(family: str, dark: bool) -> str:
    return f"{family}-{'dark' if dark else 'light'}"


def _style():
    return _Style.instance if AVAILABLE else None


def reset_if_stale() -> None:
    """Le `Style` de ttkbootstrap lié à une racine détruite (une `tk.Tk` fermée sans passer par
    `ttkbootstrap.App.destroy`) est oublié : la racine suivante en reçoit un neuf."""
    st = _style()
    if st is None:
        return
    try:
        alive = bool(st.master.winfo_exists())
    except (tk.TclError, AttributeError):
        alive = False
    if not alive:
        _forget_style()


def _forget_style() -> None:
    _Style.instance = None
    try:
        from ttkbootstrap.utils.fonts import Fonts
        Fonts.reset()
    except Exception:  # noqa: BLE001 - version sans polices nommées
        pass


#: styles de base construits d'avance pour chaque thème : les vues créent des widgets ttk
#: simples, dont ttkbootstrap ne construit le style qu'à la création d'un de ses propres widgets
#: (sans cela, un Treeview reste blanc en sombre, les onglets restent ceux de « clam »)
BASE_FAMILIES = ("treeview", "notebook", "panedwindow", "checkbutton", "radiobutton", "frame",
                 "labelframe", "spinbox", "progressbar", "scale", "separator", "sizegrip")


def _build_base_styles() -> None:
    st = _style()
    if st is None:
        return
    try:
        builder = st._get_builder()
    except Exception:  # noqa: BLE001 - autre version de ttkbootstrap : styles à la demande
        return
    for family in BASE_FAMILIES:
        try:
            builder.build_style("default", family, "")
        except Exception:  # noqa: BLE001 - recette absente ou refusée : style de « clam »
            pass


def make_root(family: str = DEFAULT_FAMILY, dark: bool = False) -> tk.Tk:
    """La fenêtre principale, au thème demandé (ttkbootstrap), sinon une `tk.Tk` en « clam »."""
    if not AVAILABLE:
        root = tk.Tk()
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        return root
    reset_if_stale()
    name = theme_name(family, dark)
    try:
        root = tb.App(title="gdbtrace", theme=name, iconphoto=None)
    except Exception:  # noqa: BLE001 - thème inconnu (layout d'une autre version) : le défaut
        reset_if_stale()
        root = tb.App(title="gdbtrace", theme=theme_name(DEFAULT_FAMILY, False), iconphoto=None)
    _build_base_styles()
    return root


def adopt_root(root: tk.Misc) -> None:
    """Une racine fournie par l'appelant (`App(root=…)`) : le `Style` de ttkbootstrap s'y lie,
    sinon le thème ttk de base."""
    if not AVAILABLE:
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        return
    reset_if_stale()
    if _style() is None:
        _Style(theme=theme_name(DEFAULT_FAMILY, False))
    _build_base_styles()


def release(root: tk.Misc) -> None:
    """À la fermeture de l'App : le `Style` lié à cette racine est oublié (une
    `ttkbootstrap.App` le fait elle-même dans son `destroy`)."""
    st = _style()
    if st is not None and getattr(st, "master", None) is root:
        _forget_style()


def families() -> list[str]:
    """Familles de thèmes qui existent en clair et en sombre (menu Affichage › Thème)."""
    st = _style()
    if st is None:
        return []
    names = set(st.theme_names())
    fams = {n.rsplit("-", 1)[0] for n in names if n.endswith(("-light", "-dark"))}
    fams = {f for f in fams if f"{f}-light" in names and f"{f}-dark" in names}
    first = [f for f in PREFERRED if f in fams]
    return first + sorted(fams - set(first))


def current() -> tuple[str, bool]:
    """(famille, sombre) du thème en cours."""
    st = _style()
    if st is None:
        return ("clam", False)
    name = st.theme_use() or theme_name(DEFAULT_FAMILY, False)
    if name.endswith(("-light", "-dark")):
        fam, mode = name.rsplit("-", 1)
        return fam, mode == "dark"
    return name, getattr(getattr(st, "theme", None), "mode", "light") == "dark"


def use(family: str, dark: bool) -> bool:
    """Passe au thème (famille, sombre) ; False s'il n'existe pas (rien ne change)."""
    st = _style()
    if st is None:
        return False
    name = theme_name(family, dark)
    if name not in st.theme_names():
        return False
    if st.theme_use() != name:
        st.theme_use(name)
        _build_base_styles()
    return True


_cache: dict[str, Palette] = {}


def palette() -> Palette:
    """Jetons du thème en cours (ttkbootstrap), sinon la palette d'avant (repli)."""
    st = _style()
    if st is None:
        return FALLBACK
    name = st.theme_use()
    p = _cache.get(name)
    if p is None:
        p = _cache[name] = _palette_from(st.colors, current()[1])
    return p


__all__ = ["AVAILABLE", "Text", "Listbox", "Menu", "Toplevel", "Palette", "Chart", "FALLBACK",
           "chart", "palette", "hint", "badge", "set_badge", "button", "set_icon", "tooltip",
           "make_root", "adopt_root", "release", "reset_if_stale", "families", "current", "use",
           "mix", "legible", "legible_on", "contrast", "version"]
