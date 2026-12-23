"""TrustZone sur carte (jalon 23) : Nucleo-N657X0-Q (Cortex-M55), démo examples/tz-n6 en RAM par
ST-LINK_gdbserver, session de configs/nucleo-n657x0-q-tz.yaml.

- état de sécurité dans les deux mondes ; pile à travers les deux mondes : fonction d'entrée
  appelée par le non sécurisé (SG), non sécurisé appelé par le sécurisé (BLXNS en ligne de
  l'ARMv8.1-M, r4-r11 repris dans la pile sécurisée), rappel NS → S → NS ;
- SAU lu dans les deux états : depuis le non sécurisé, par le banc sécurisé du SCS
  (DSCSR.SBRSEL : la sonde accède sinon dans l'état du cœur, SAU lu à 0) ;
- registres bancaires du SCS par DSCSR.SBRSEL (VTOR_NS comparé à celui que relit le firmware ;
  l'alias 0xE002xxxx est lu à 0 par la sonde), MPU des deux mondes ;
- mémoire non sécurisée lue et écrite par la sonde une fois RISAF3 configuré ; la moitié
  non sécurisée lue à 0 par l'alias sécurisé (pare-feu) ;
- SecureFault INVEP et AUVIOL : cause, adresse, cadre sur la pile non sécurisée ;
- pas à pas à travers la séquence d'appel du non sécurisé (CLRM, BLXNS de l'ARMv8.1-M) : par le
  serveur (pas matériel annoncé par le relais), le décodeur de gdb ne connaît pas CLRM ;
- Step, Step.Over et Finish aux changements de monde, là où gdb se trompe : Step dans une
  fonction d'entrée et dans le rappel non sécurisé, Step.Over d'un BLXNS, Finish du rappel ;
- vues Registres, Pile et Système du GUI ;
puis la carte retrouve son firmware de test (session habituelle, vérifiée)."""
import json
import os
import subprocess
import sys
import time

import boards
import pytest
from conftest import ROOT, board_serial

pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="pas de DISPLAY (xvfb-run)")

TZ = os.path.join(ROOT, "examples", "tz-n6")
CONFIG = os.path.join(ROOT, "configs", "nucleo-n657x0-q-tz.yaml")


def tz_line(text: str, name: str = "secure.c") -> int:
    with open(os.path.join(TZ, name), encoding="utf-8") as fh:
        return next(i for i, line in enumerate(fh, 1) if text in line)


COMMON = """
import json
from gdbtrace.core import fault, mpu, security
g, s = gdbtrace, gdbtrace.s
out = {}

def stop(loc):
    for b in s.breakpoints():
        s.delete_break(b.number)
    s.break_(loc)
    s.go()
    s.wait_stopped(10)

def where():
    st = security.security_state(s)
    before = s.registers()
    frames = security.world_backtrace(s, st)
    return {"etat": st.label, "pile": st.sp_name, "comment": st.how,
            "frames": [[w.world, w.frame.func, w.note] for w in frames],
            "gdb": [f.func for f in s.backtrace()], "remis": s.registers() == before}

def sau(st=None):
    sa = security.session_sau(s, st)
    return {"lisible": sa.readable, "actif": sa.enabled, "regions": sa.sregion,
            "lues": [[r.number, r.base, r.limit, r.attribute] for r in sa.regions if r.enabled],
            "note": sa.note}
"""

WORLDS = COMMON + """
stop("ns_step")
out["ns"] = where()
out["ns"]["sau"] = sau()
out["ns"]["dscsr"] = s.read_u32(security.DSCSR)
out["ns"]["ns_loops"] = int(s.evaluate("ns_loops"))
out["ns"]["alias_s"] = s.read_u32(0x34100000)          # moitié NS par l'alias sécurisé
out["ns"]["vecteur_ns"] = s.read_u32(0x24100000)
s.set_var("ns_fault_kind", "5")
out["ns"]["ecrit"] = int(s.evaluate("ns_fault_kind"))
s.set_var("ns_fault_kind", "0")
out["ns"]["mpu"] = mpu.session_mpu(s).world
stop("secure.c:LINE")
st = security.security_state(s)
out["s"] = where()
out["s"]["sau"] = sau(st)
with security.banked_scs(s, "NS", st) as off:
    out["s"]["vtor_ns"] = [off, s.read_u32(0xE000ED08 + off)]
out["s"]["vtor_ns_firmware"] = int(s.evaluate("secure_ns_vtor"))
out["s"]["alias"] = s.read_u32(0xE002ED08)
out["s"]["dscsr"] = s.read_u32(security.DSCSR)
out["s"]["mpu"] = [mpu.session_mpu(s).world, mpu.session_mpu(s, nonsecure=True).world]
out["s"]["calls"] = int(s.evaluate("secure_calls"))
stop("ns_callback")
out["cb"] = where()
out["cb"]["visits"] = int(s.evaluate("secure_visits"))
print("RESULT " + json.dumps(out))
"""

FAULTS = COMMON + """
for kind in (1, 2):
    s.reset()
    stop("ns_main")
    s.set_var("ns_fault_kind", str(kind))
    stop("SecureFault_Handler")
    r = fault.analyze(s)
    f = r.frame
    out[kind] = {"exception": r.exception, "bits": [n for n, _ in r.causes], "adresse": r.address,
                 "monde": f.world, "pile": f.stack, "base": f.base, "msp_ns": s.register("msp_ns"),
                 "pc": f.regs["pc"], "fonction": r.fault_func, "notes": r.notes,
                 "securite": r.security, "texte": r.text()}
s.reset()
print("RESULT " + json.dumps(out))
"""

STEPS = """
import json
s = gdbtrace.s
out = {}
start = int(s.evaluate("(int)&start_nonsecure"))
code = s.disassemble(start & ~1, (start & ~1) + 0x200)
clrm = next(i["address"] for i in code if i["inst"].startswith("clrm"))
s.break_(f"*{clrm:#x}"); s.go(); s.wait_stopped(10)
for b in s.breakpoints():
    s.delete_break(b.number)
out["pas"] = []
for _ in range(3):
    s.step_asm()
    out["pas"].append([s.register("pc"), s.frame().func])
s.step_over()
f = s.frame()
out["ligne"] = [f.func, f.line]
out["clrm"] = clrm
print("RESULT " + json.dumps(out))
"""

WORLD_STEPS = COMMON + """
import time
events = []
s.on_event(lambda k, d: events.append([k, d.get("reason")]) if k in ("running", "stopped") else None)

def step(name, fn):
    events.clear()
    t0 = time.monotonic()
    fn()
    f = s.frame()
    out[name] = {"lieu": [f.func, f.line], "evenements": list(events),
                 "raison": s.stop_reason.get("reason"), "duree": time.monotonic() - t0,
                 "masques": len(s.gdb.command("-break-list")["BreakpointTable"].get("body", []))}

stop("nonsecure.c:ADD"); s.delete_break(s.breakpoints()[0].number)
step("entree", s.step)
step("retour", s.step_out)
stop("nonsecure.c:VISIT"); s.delete_break(s.breakpoints()[0].number)
step("visite", s.step)
stop("secure.c:BACK"); s.delete_break(s.breakpoints()[0].number)
before = int(s.evaluate("ns_callbacks"))
step("par_dessus", s.step_over)
out["rappels"] = int(s.evaluate("ns_callbacks")) - before
stop("secure.c:BACK"); s.delete_break(s.breakpoints()[0].number)
step("rappel", s.step)
step("fin_rappel", s.step_out)
step("suite", s.step_over)
stop("nonsecure.c:ADD"); s.delete_break(s.breakpoints()[0].number)
step("enjambe", s.step_over)
stop("nonsecure.c:INDIRECT"); s.delete_break(s.breakpoints()[0].number)
step("pointeur", s.step)
step("fin_pointeur", s.step_out)
print("RESULT " + json.dumps(out))
"""

USUAL = """
import json
s = gdbtrace.s
s.break_("worker_step"); s.go(); s.wait_stopped(10)
print("RESULT " + json.dumps({"frame": s.frame().func}))
"""


def batch(serial, code, tmp_path, *argv):
    script = tmp_path / "s.py"
    for key, text, name in (("LINE", "secure_calls++", "secure.c"), ("BACK", "    back();", "secure.c"),
                            ("ADD", "ns_result = secure_add", "nonsecure.c"),
                            ("VISIT", "secure_visit(ns_callback)", "nonsecure.c"),
                            ("INDIRECT", "ns_indirect = ns_add", "nonsecure.c")):
        code = code.replace(key, str(tz_line(text, name)))
    script.write_text(code, encoding="utf-8")
    r = subprocess.run([sys.executable, "-m", "gdbtrace", *(argv or ("--config", CONFIG)),
                        "--stlink", serial, "--batch", "--script", str(script)],
                       capture_output=True, text=True, cwd=ROOT, timeout=180)
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line, r.stdout[-3000:] + r.stderr[-3000:]
    return json.loads(line[7:])


@pytest.fixture(scope="module")
def serial(request):
    s = board_serial(request, boards.NUCLEO_N6)
    subprocess.run(["make", "-s", "-C", TZ], check=True)
    subprocess.run(["make", "-s", "-C", os.path.join(ROOT, "examples", "nucleo-n6")], check=True)
    yield s


@pytest.fixture(scope="module")
def worlds(serial, tmp_path_factory):
    return batch(serial, WORLDS, tmp_path_factory.mktemp("tz"))


def test_stop_in_the_nonsecure_world(worlds):
    """Arrêt dans le non sécurisé : NS d'après la pile ; pile NS, pseudo-cadre FNC_RETURN, puis
    l'appelant sécurisé, déroulé jusqu'à main (BLXNS en ligne : r7 repris dans la pile)."""
    ns = worlds["ns"]
    assert ns["etat"] == "NS" and ns["pile"] == "msp_ns" and ns["remis"], ns
    names = [[w, f] for w, f, _ in ns["frames"]]
    assert names[:3] == [["NS", "ns_step"], ["NS", "ns_main"], ["NS", "NS_Reset_Handler"]], ns
    assert "FNC_RETURN" in ns["frames"][3][2], ns
    assert names[4:6] == [["S", "start_nonsecure"], ["S", "main"]], ns
    assert ns["ns_loops"] == 0 and ns["mpu"] == "non sécurisée", ns


def test_nonsecure_memory_through_the_firewall(worlds):
    """RISAF3 configuré : la sonde lit et écrit la moitié non sécurisée par son alias non
    sécurisé ; par l'alias sécurisé, le pare-feu rend 0."""
    ns = worlds["ns"]
    assert ns["vecteur_ns"] == 0x24180000 and ns["ecrit"] == 5, ns
    assert ns["alias_s"] == 0, ns


def test_stop_in_the_secure_entry(worlds):
    """Fonction d'entrée appelée par le non sécurisé : gdb s'arrête au premier cadre NS ; la
    pile se poursuit par le non sécurisé jusqu'au main sécurisé."""
    sec = worlds["s"]
    assert sec["etat"] == "S" and sec["pile"] == "msp_s" and sec["remis"], sec
    assert sec["gdb"][:2] == ["secure_add", "ns_step"], sec
    names = [[w, f] for w, f, n in sec["frames"] if f != "<signal handler called>"]
    assert names[:6] == [["S", "secure_add"], ["NS", "ns_step"], ["NS", "ns_main"],
                         ["NS", "NS_Reset_Handler"], ["S", "start_nonsecure"], ["S", "main"]], sec
    assert "SG" in sec["frames"][1][2], sec
    assert sec["calls"] == 0, sec


def test_sau_read_in_both_states(worlds):
    """SAU lu cœur arrêté dans les deux mondes (depuis le non sécurisé : DSCSR.SBRSEL), les
    régions de la démo seules actives (celles de la ROM de démarrage coupées)."""
    regions = [[0, 0x341FF000, 0x341FF3FF, "NSC"], [1, 0x24100000, 0x2417FFFF, "NS"],
               [2, 0x40000000, 0x4FFFFFFF, "NS"]]
    for world in ("ns", "s"):
        sau = worlds[world]["sau"]
        assert sau["lisible"] and sau["actif"] and sau["regions"] == 8, (world, sau)
        assert sau["lues"] == regions and not sau["note"], (world, sau)
    assert worlds["ns"]["dscsr"] == 0x20000, worlds["ns"]           # DSCSR remis


def test_banked_scs_registers(worlds):
    """VTOR_NS vu par la sonde = celui que relit le firmware : DSCSR.SBRSEL (l'alias non
    sécurisé du SCS est lu à 0) ; MPU des deux mondes."""
    sec = worlds["s"]
    assert sec["vtor_ns"] == [0, 0x24100000] == [0, sec["vtor_ns_firmware"]], sec
    assert sec["dscsr"] & 3 == 0, sec                       # DSCSR remis
    assert sec["mpu"] == ["sécurisée", "non sécurisée"], sec


def test_nonsecure_callback_from_the_secure_world(worlds):
    """Rappel NS → S → NS : le rappel, FNC_RETURN, la fonction d'entrée, puis le non sécurisé
    appelant et, par le second FNC_RETURN, le sécurisé jusqu'à main."""
    cb = worlds["cb"]
    assert cb["etat"] == "NS" and cb["remis"] and cb["visits"] == 1, cb       # compté avant le rappel
    names = [[w, f] for w, f, n in cb["frames"] if f != "<signal handler called>"]
    assert names[:7] == [["NS", "ns_callback"], ["S", "secure_visit"], ["NS", "ns_step"],
                         ["NS", "ns_main"], ["NS", "NS_Reset_Handler"], ["S", "start_nonsecure"],
                         ["S", "main"]], cb


def test_secure_faults(serial, tmp_path):
    """SecureFault du non sécurisé : INVEP (appel d'une adresse sécurisée qui n'est pas une
    entrée), AUVIOL (lecture de la mémoire sécurisée, adresse dans SFAR) ; cadre empilé sur la
    pile non sécurisée (EXC_RETURN.S = 0), origine de l'appel."""
    out = batch(serial, FAULTS, tmp_path)
    invep, auviol = out["1"], out["2"]
    for f in (invep, auviol):
        assert f["exception"] == "SecureFault" and f["monde"] == "NS", f["texte"]
        assert f["pile"] == "MSP_NS" and f["base"] == f["msp_ns"], f["texte"]
        assert "sécurisé, Handler" in f["securite"], f["texte"]
    assert "INVEP" in invep["bits"] and invep["pc"] == 0x34180400, invep["texte"]
    assert any("ns_main" in n for n in invep["notes"]), invep["texte"]
    assert {"AUVIOL", "SFARVALID"} <= set(auviol["bits"]), auviol["texte"]
    assert auviol["adresse"] == 0x34180400 and auviol["fonction"] == "ns_main", auviol["texte"]


def test_step_through_the_nonsecure_call(serial, tmp_path):
    """Pas à pas sur CLRM puis BLXNS : le cœur passe au non sécurisé (NS_Reset_Handler) ; un pas
    de ligne y continue. Sans le pas matériel du serveur, gdb posait son breakpoint d'après CLRM
    lu comme un LDM qui charge le pc : le cœur partait et ne s'arrêtait plus."""
    out = batch(serial, STEPS, tmp_path)
    (pc1, f1), (pc2, f2), (pc3, f3) = out["pas"]
    assert pc1 == out["clrm"] + 4 and f1 == "start_nonsecure", out        # blxns
    assert f2 == f3 == "NS_Reset_Handler" and pc3 > pc2 >= 0x24100000, out
    assert out["ligne"][0] in ("NS_Reset_Handler", "ns_main"), out


def test_steps_across_the_worlds(serial, tmp_path):
    """Step, Step.Over et Finish aux changements de monde (appel direct ou par pointeur d'une
    fonction d'entrée), chacun une seule reprise vue de l'extérieur, sans breakpoint masqué
    laissé chez gdb. Sans GdbTrace, gdb enjambe la fonction
    d'entrée (Step), s'arrête dans le rappel non sécurisé (Step.Over d'un BLXNS) et ne revient
    jamais du rappel (Finish : la cible repart sans fin)."""
    out = batch(serial, WORLD_STEPS, tmp_path)
    for name, r in out.items():
        if isinstance(r, dict):
            assert [k for k, _ in r["evenements"]] == ["running", "stopped"], (name, r)
            assert r["masques"] == 0 and r["duree"] < 10, (name, r)
    def at(name):
        return out[name]["lieu"], out[name]["raison"]
    body = lambda text, f="secure.c": tz_line(text, f)                     # noqa: E731
    assert at("entree") == (["secure_add", body("secure_calls++")], "end-stepping-range"), out
    assert at("retour") == (["ns_step", body("ns_result = secure_add", "nonsecure.c")],
                            "function-finished"), out
    assert at("visite") == (["secure_visit", body("cmse_nsfptr_create")], "end-stepping-range"), out
    assert at("par_dessus") == (["secure_visit", body("    back();") + 1], "end-stepping-range"), out
    assert out["rappels"] == 1, out
    assert at("rappel") == (["ns_callback", body("ns_callbacks++;", "nonsecure.c")],
                            "end-stepping-range"), out
    # BLXNS en ligne : le retour est au milieu de la ligne de l'appel, Step.Over la finit
    assert at("fin_rappel") == (["secure_visit", body("    back();")], "function-finished"), out
    assert at("suite") == (["secure_visit", body("    back();") + 1], "end-stepping-range"), out
    assert at("enjambe") == (["ns_step", body("if ((ns_loops & 7u)", "nonsecure.c")],
                             "end-stepping-range"), out
    # appel par pointeur (blx r3) d'une fonction d'entrée
    assert at("pointeur") == (["secure_add", body("secure_calls++")], "end-stepping-range"), out
    assert at("fin_pointeur") == (["ns_main", body("ns_indirect = ns_add", "nonsecure.c")],
                                  "function-finished"), out


def gui_scenario(out):
    """Arrêt dans la fonction d'entrée : barre d'état S, vues Registres, Pile, Système (SAU)."""
    def scenario(app):
        from gdbtrace.views.data import StackView
        from gdbtrace.views.registers import RegistersView
        from gdbtrace.views.system import SystemView
        errors = out.setdefault("erreurs", [])
        report = app.report_error
        app.report_error = lambda msg: (errors.append(msg.strip()), report(msg))

        def pump(until, timeout=15.0):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                app.root.update()
                if until():
                    return True
                time.sleep(0.02)
            return False
        try:
            assert pump(lambda: app.session is not None and app.session.state == "stopped"
                        and app.api is not None and app._connecting is None, timeout=60), "connexion"
            s = app.session
            # programmation de la connexion (Go refusé tant qu'elle dure)
            assert pump(lambda: app.busy is None and s.state == "stopped", timeout=90), "programmation"
            pump(lambda: False, timeout=1.0)
            s.break_(f"secure.c:{tz_line('secure_calls++')}")
            stops = s.stop_count
            app.go()
            assert pump(lambda: s.stop_count > stops and s.state == "stopped" and app.current_frame
                        is not None and app.current_frame.func == "secure_add"), "arrêt"
            out["barre"] = app.secure_label.cget("text")
            rv = app.views.show(RegistersView)
            sv = app.views.show(StackView)
            sys_view = app.views.show(SystemView)
            for i in range(sys_view.nb.index("end")):
                if sys_view.nb.tab(i, "text") == "SAU":
                    sys_view.nb.select(i)
            pump(lambda: False, timeout=1.0)
            for v in (rv, sv, sys_view):
                v.refresh()
            out["etat"] = rv.tree.set("#state", "hex")
            out["pile"] = [list(sv.frames.item(i, "values")) for i in sv.frames.get_children()]
            out["sau"] = sys_view.sau_info.cget("text")
            out["sau_lignes"] = len(sys_view.sau_tree.get_children())
        except Exception as exc:  # noqa: BLE001 - rendu au test, l'App fermée
            out["echec"] = f"{type(exc).__name__}: {exc}"
            s = app.session
            fr = app.current_frame
            out["vu"] = {"état": getattr(s, "state", None), "arrêts": getattr(s, "stop_count", None),
                         "frame": getattr(fr, "func", None), "barre": app.status.get(),
                         "breakpoints": [(b.func, b.line, b.addr, b.hits) for b in s.breakpoints()] if s else None}
        finally:
            app.quit()
    return scenario


def test_gui_views(serial, tmp_path, monkeypatch):
    out = {}
    boards.run_main(["--config", CONFIG, "--stlink", serial, "--layout", str(tmp_path / "layout.json")],
                    gui_scenario(out))
    assert "echec" not in out and not out["erreurs"], out
    assert out["barre"] == "S" and out["etat"] == "S", out
    assert [r[4] for r in out["pile"]][:2] == ["S", "NS"] and out["pile"][1][2] == "ns_step", out
    assert out["sau"].startswith("SAU 8 régions, activé") and out["sau_lignes"] == 8, out


def test_usual_firmware_afterwards(serial, tmp_path):
    """La carte reprend sa session habituelle (firmware de test, tout sécurisé) : le reset du
    chargement remet RISAF3 et le SAU."""
    out = batch(serial, USUAL, tmp_path, "--config", os.path.join(ROOT, "configs", "nucleo-n657x0-q.yaml"))
    assert out["frame"] == "worker_step", out
