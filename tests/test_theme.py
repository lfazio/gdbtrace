"""Thème de l'IHM (jalon 32) : ttkbootstrap clair / sombre, palette des vues, barres, boîtes de
dialogue thémées, repli sans ttkbootstrap. Sans cible : l'App n'est pas connectée."""
import os
import subprocess
import sys
import textwrap

import pytest

tk = pytest.importorskip("tkinter")
pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="pas de DISPLAY")

from gdbtrace.gui import dialogs, theme  # noqa: E402

needs_tb = pytest.mark.skipif(not theme.AVAILABLE, reason="ttkbootstrap absent")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def close_app(app) -> None:
    import gc
    app.quit()
    gc.collect()


def all_widgets(w):
    yield w
    for c in w.winfo_children():
        yield from all_widgets(c)


def themes():
    """(famille, sombre) de tous les thèmes du menu Affichage."""
    return [(f, d) for f in theme.families() for d in (False, True)]


def ink_pairs(p: theme.Palette):
    """(nom, encre, fond) : chaque encre de la palette sur le fond où les vues la posent, y
    compris la ligne courante et un résultat de recherche (breakpoint sur la ligne courante…)."""
    on_code = ["code_fg", "accent", "danger", "success", "warning", "info", "changed", "dim",
               "addr", "func", "exc", "task", "error", "note", "gutter", "rtt", "semihosting",
               "console_gdb", "console_target"]
    pairs = [(n, getattr(p, n), p.code_bg) for n in on_code]
    pairs += [(f"state {k}", v, p.code_bg) for k, v in p.state_inks.items()]
    pairs += [(f"port {i}", v, p.code_bg) for i, v in enumerate(p.port_inks)]
    # encres sémantiques sur la ligne courante et un résultat de recherche (breakpoint et adresse
    # sur la ligne courante, exception trouvée dans la trace) ; le texte ordinaire y prend p.on
    marked = [n for n in on_code if n not in ("code_fg", "semihosting", "rtt", "console_gdb",
                                               "console_target")]
    for ground in ("current", "hit"):
        pairs += [(f"{n} / {ground}", getattr(p, n), getattr(p, ground)) for n in marked]
    pairs += [(n, getattr(p, n), p.surface) for n in ("ink2", "muted", "accent", "danger")]
    pairs += [("src", p.src, p.src_bg), ("srcno", p.srcno, p.src_bg),
              ("cov_ok", p.cov_ok_ink, p.cov_ok_bg), ("cov_partial", p.cov_partial_ink, p.cov_partial_bg),
              ("cov_never", p.cov_never_ink, p.cov_never_bg), ("followed", p.followed, p.followed_bg)]
    # coloration de la Source : sur le fond du code, la ligne courante, un résultat de recherche,
    # la ligne du curseur et une ligne à breakpoint
    syn = ("syn_keyword", "syn_type", "syn_comment", "syn_string", "syn_number", "syn_preproc")
    for ground in ("code_bg", "current", "hit", "cursor_bg", "bp_bg"):
        pairs += [(f"{n} / {ground}", getattr(p, n), getattr(p, ground)) for n in syn]
    pairs += [(f"on heat {i}", p.on(h), h) for i, h in enumerate(p.heat)]
    pairs += [(f"on {n}", p.on(getattr(p, n)), getattr(p, n))
              for n in ("current", "hit", "stackwarn_bg", "overflow_bg", "cov_ok_bg",
                        "cov_partial_bg", "cov_never_bg", "followed_bg")]
    return pairs


@needs_tb
def test_palette_is_legible_on_every_theme():
    """Les 15 familles, claires et sombres : chaque encre de la palette se lit à 4,5:1 au moins
    sur son fond (`legible`), et le mode sombre est reconnu."""
    root = theme.make_root()
    try:
        assert len(themes()) >= 20 and theme.families()[0] == theme.DEFAULT_FAMILY
        bad = []
        for family, dark in themes():
            assert theme.use(family, dark)
            p = theme.palette()
            assert p.dark == dark and theme.chart(dark).dark == dark
            for name, ink, bg in ink_pairs(p):
                r = theme.contrast(ink, bg)
                if r < 4.5 - 0.01:
                    bad.append(f"{family}-{'dark' if dark else 'light'} {name} {ink}/{bg} {r:.2f}")
        assert not bad, bad
    finally:
        root.destroy()


def test_fallback_palette_is_the_old_one():
    """Sans ttkbootstrap, la palette est celle d'avant le jalon 32 (vues inchangées)."""
    p = theme.FALLBACK
    assert (p.code_bg, p.current, p.changed, p.cov_ok_bg) == ("#ffffff", "#fff2a8", "#d00000", "#d6f2d6")
    assert not p.dark and p.on(p.overflow_bg) == "#000000"
    # jetons ajoutés depuis (coloration, curseur, chaleur) : lisibles eux aussi
    bad = [(n, theme.contrast(ink, bg)) for n, ink, bg in ink_pairs(p)
           if (n.startswith("syn_") or "heat" in n) and theme.contrast(ink, bg) < 4.5]
    assert not bad, bad


@needs_tb
def test_every_view_follows_the_theme(tmp_path):
    """Toutes les vues ouvertes (une flottante), chaque thème clair et sombre : aucune erreur ;
    zones de texte sur le fond des champs du thème, graphiques sur la surface de référence,
    tags recalculés, arbres et onglets thémés, bouton soleil / lune à jour."""
    from gdbtrace.gui.app import App, view_classes
    app = App(layout_file=str(tmp_path / "layout.json"))
    errors = []
    app.report_error = errors.append
    try:
        for kind, cls in view_classes().items():
            if not any(v.kind == kind for v in app.views.views):
                app.views.open(cls, "bottom")
        app.views.move(next(v for v in app.views.views if v.kind == "memory"), None)
        app.root.update()
        views = {v.kind: v for v in app.views.views}
        assert set(views) == set(view_classes())
        st = theme._style()
        for family, dark in themes():
            assert app.set_theme(family, dark)
            app.root.update_idletasks()
            p, ch = app.palette, app.chart
            assert theme.current() == (family, dark) and p.dark == dark and ch.dark == dark
            assert app.theme_family_var.get() == family and app.theme_dark_var.get() == dark
            texts = [w for w in all_widgets(app.root) if isinstance(w, tk.Text)]
            assert len(texts) >= 6
            for w in texts:
                assert str(w.cget("background")).lower() == p.code_bg.lower(), (family, dark, w)
            for canvas in (views["timing"].dist.canvas, views["timing"].chart.canvas,
                           views["tasktime"].canvas, views["vartrace"].canvas):
                assert str(canvas.cget("background")).lower() == ch.surface
            code = views["source"].text
            assert code.tag_cget("current", "background") == p.current
            assert code.tag_cget("current", "foreground") == p.on(p.current)
            assert views["console"].out.tag_cget("err", "foreground") == p.error
            field = st.lookup("Treeview", "fieldbackground")
            tab = st.lookup("TNotebook.Tab", "background")
            assert field and tab, (family, dark)
            assert (theme.luminance(field) < 0.25) == dark, (family, dark, field)
        assert not errors, errors
    finally:
        close_app(app)


@needs_tb
def test_theme_saved_in_layout(tmp_path):
    """Affichage › Thème / Sombre : un thème inconnu ne change rien ; le choix est enregistré
    dans le layout et relu par l'App suivante, bouton soleil / lune compris."""
    from gdbtrace.gui.app import App
    layout = str(tmp_path / "layout.json")
    a = App(layout_file=layout)
    try:
        assert theme.current() == (theme.DEFAULT_FAMILY, False) and not a.palette.dark
        assert not a.set_theme("pas-un-theme", True)
        assert theme.current() == (theme.DEFAULT_FAMILY, False)
        a.theme_button.invoke()                       # lune : passe en sombre
        assert theme.current() == (theme.DEFAULT_FAMILY, True) and a.palette.dark
        assert a.set_theme("nord", None) and theme.current() == ("nord", True)
        a.save_layout()
    finally:
        close_app(a)
    b = App(layout_file=layout)
    try:
        assert theme.current() == ("nord", True) and b.palette.dark and b.chart.dark
        assert b.theme_family_var.get() == "nord" and b.theme_dark_var.get()
        assert b.toggle_dark() and theme.current() == ("nord", False) and not b.palette.dark
    finally:
        close_app(b)


@needs_tb
def test_toolbar_and_status_badges(tmp_path):
    """Barre d'outils à icônes, nommée par commande ; badges d'état aux couleurs du thème."""
    from gdbtrace.gui.app import App
    a = App(layout_file=str(tmp_path / "layout.json"))
    try:
        assert list(a.buttons) == ["Go", "Break", "Step", "Over", "Out", "Asm", "Reset"]
        assert all(b.cget("text") == name for name, b in a.buttons.items())
        assert "success" in a.buttons["Go"].cget("style") and "danger" in a.buttons["Break"].cget("style")
        a.update_status()
        assert a.state_label.cget("text") == "DÉCONNECTÉ" and a.state_label.badge_kind == "secondary"
        assert not a.live_on and a.live_label.badge_kind == "secondary"
        theme.set_badge(a.state_label, "danger", text="ARRÊTÉ")
        assert a.state_label.badge_kind == "danger" and "@danger" in a.state_label.cget("style")
    finally:
        close_app(a)


def drive(root, *actions):
    """Joue `actions` sur les boîtes ouvertes successivement (Dialog.current), par `after`."""
    todo = list(actions)

    def step(last=[None]):
        d = dialogs.Dialog.current
        if d is None or d is last[0] or not d.winfo_viewable():
            root.after(20, step)
            return
        last[0] = d
        todo.pop(0)(d)
        if todo:
            root.after(20, step)
    root.after(50, step)


def test_dialogs(tmp_path):
    """Boîtes thémées : saisie et OK, Échap, entier refusé puis accepté (la boîte reste
    ouverte), oui / non / annuler, message d'erreur, Step.Till refusé puis accepté."""
    from gdbtrace.gui.app import App, StepTillDialog
    a = App(layout_file=str(tmp_path / "layout.json"))
    r = a.root
    try:
        drive(r, lambda d: (d.var.set("main"), d.ok()))
        assert dialogs.ask_string("Go.Till", "Condition :", "x", parent=r) == "main"
        drive(r, lambda d: d.event_generate("<Escape>"))
        assert dialogs.ask_string("Go.Till", "Condition :", parent=r) is None

        def bad_then_good(d):
            d.var.set("douze")
            d.ok()
            assert d.winfo_exists() and d.error.cget("text")
            d.var.set("0x10")
            d.ok()
        drive(r, bad_then_good)
        assert dialogs.ask_integer("SWO", "Hz :", 1, parent=r, minvalue=1) == 16
        for choice, expected in ((0, True), (1, False), (2, None)):
            drive(r, lambda d, c=choice: d.choose(c))
            assert dialogs.ask_yes_no_cancel("Configuration", "Enregistrer ?", parent=r) is expected
        drive(r, lambda d: d.choose(0))
        assert dialogs.ask_yes_no("Option bytes", "Écrire ?", parent=r) is True
        drive(r, lambda d: d.choose(0))
        dialogs.show_error("Erreur", "message", parent=r)

        def till(d):
            d.expr_var.set("")
            d.after(20, lambda: d.ok())             # refusée : message d'erreur par-dessus
        drive(r, till, lambda err: err.choose(0),
              lambda d: (d.expr_var.set("n > 3"), d.max_var.set("50"), d.ok()))
        dlg = StepTillDialog(r, None)
        assert dlg.values == ("n > 3", True, False, 50) and dialogs.Dialog.current is None
    finally:
        close_app(a)


def test_fallback_without_ttkbootstrap(tmp_path):
    """ttkbootstrap absent : thème ttk de base, palette d'avant, toutes les vues, boutons à
    libellés, boîtes de dialogue ; Affichage › Thème inactif."""
    script = textwrap.dedent(f"""
        import sys
        sys.modules["ttkbootstrap"] = None
        from gdbtrace.gui import dialogs, theme
        assert not theme.AVAILABLE and theme.palette() is theme.FALLBACK
        from gdbtrace.gui.app import App, view_classes
        app = App(layout_file={str(tmp_path / "layout.json")!r})
        for kind, cls in view_classes().items():
            if not any(v.kind == kind for v in app.views.views):
                app.views.open(cls, "bottom")
        app.views.move(next(v for v in app.views.views if v.kind == "memory"), None)
        app.root.update()
        assert len(app.views.views) == len(view_classes())
        assert app.buttons["Go"].cget("text") == "▶ Go" and app.theme_button is None
        assert not app.set_theme("nord", True) and not app.toggle_dark()
        app.update_status()
        assert app.state_label.cget("bg") == theme.FALLBACK_BADGES["secondary"]
        def answer():
            d = dialogs.Dialog.current
            if d is None:
                app.root.after(20, answer)
                return
            d.var.set("ok")
            d.ok()
        app.root.after(50, answer)
        assert dialogs.ask_string("T", "x", parent=app.root) == "ok"
        from gdbtrace.gui import filedialog
        def pick():
            d = dialogs.Dialog.current
            if d is None:
                app.root.after(20, pick)
                return
            d.name_var.set("pyproject.toml")
            d.ok()
        app.root.after(50, pick)
        assert filedialog.askopenfilename(parent=app.root, initialdir={os.getcwd()!r}).endswith("pyproject.toml")
        pal = app.open_palette()
        pal.query_var.set("regis")
        app.root.update()
        assert pal.labels()[0] == "Vue : Registres", pal.labels()[:3]
        pal.close()
        def cancel():
            d = dialogs.Dialog.current
            if d is None:
                app.root.after(20, cancel)
                return
            assert d.tree.get_children()
            d.cancel()
        app.root.after(50, cancel)
        assert not app.edit_shortcuts()
        home = app.show_view("home")
        app.root.update()
        assert home.start_buttons and home.canvas.cget("bg")
        src = app.source_view()
        src.show_file({os.path.join(ROOT, "examples", "firmware", "main.c")!r})
        app.root.update()
        assert src.text.tag_ranges("syn_keyword") and src.text.tag_cget("syn_comment", "foreground")
        src.set_cursor(12)
        assert src.build_menu() is not None
        src.hover.tip.show(10, 10, "x = 1", "int")
        assert src.hover.tip.win is not None
        src.hover.cancel()
        app.edit_find()
        app.root.update()
        assert src.findbar.winfo_ismapped()
        app.quit()
        print("repli : ok")
    """)
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert "repli : ok" in out.stdout, out.stdout + out.stderr
