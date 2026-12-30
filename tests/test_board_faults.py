"""Fautes réelles et semihosting sur carte (jalon 19) : Nucleo-F746ZG (Cortex-M7), F446RE
(Cortex-M4) et F072RB (Cortex-M0) par OpenOCD, Nucleo-N657X0-Q (Cortex-M55, image en RAM) par
ST-LINK_gdbserver, RP2350-Zero (Cortex-M33, jalon 23) par l'OpenOCD de Raspberry Pi et une sonde
debugprobe.

Les démos `examples/faults` et `examples/terminal` sont construites pour chaque carte
(`make cartes` ; RP2350 : par le Pico SDK, `make -C examples/rp2350`, gestionnaires aux noms
du SDK) ; la carte retrouve à la fin son firmware de test.

- vue Faute dans le GUI, sur une faute atteinte par Break puis par l'arrêt sur faute ;
- arrêt sur faute, chaque faute de la démo, après un reset : vector catch (accès direct au DAP,
  `STLINK_DAP=1` ; ST-LINK_gdbserver), ou breakpoints sur les gestionnaires par le pilote HLA,
  qui efface DEMCR à chaque reprise ;
- faute dans une tâche FreeRTOS (cadre sur la PSP), avec le firmware de test ;
- semihosting servi par OpenOCD, cible en marche, dans les deux modes."""
import json
import os
import subprocess
import sys
import time

import boards
import pytest
from conftest import ROOT, board_serial

pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="pas de DISPLAY (xvfb-run)")

#: faute → (gestionnaire, bits de cause attendus, fonction fautive, adresse)
V7M = {
    1: ("BusFault", {"PRECISERR", "BFARVALID"}, "read_at", 0x30000000),
    2: ("UsageFault", {"DIVBYZERO"}, "divide", None),
    3: ("UsageFault", {"UNALIGNED"}, "trigger", None),
    4: ("UsageFault", {"UNDEFINSTR"}, "undefined_instruction", None),
    5: ("HardFault", {"FORCED", "UNDEFINSTR"}, "undefined_instruction", None),
    6: ("UsageFault", {"INVSTATE"}, None, None),
    7: ("MemManage", {"DACCVIOL", "MMARVALID", "MPU"}, "trigger", "mpu_guard+4"),
    8: ("BusFault", {"IMPRECISERR"}, "write_at", None),      # écriture tamponnée : pas de BFAR
}
#: 0x100 est sans mémoire exécutable sur la N6 : le saut échoue à la lecture de l'instruction
N6 = {**V7M, 1: ("BusFault", {"PRECISERR", "BFARVALID"}, "read_at", 0x34800000),
      6: ("BusFault", {"IBUSERR"}, None, None)}
#: Cortex-M33 du RP2350 : l'écriture sans mémoire n'y est pas tamponnée (mesuré : PRECISERR, BFAR)
M33 = {**V7M, 8: ("BusFault", {"PRECISERR", "BFARVALID"}, "write_at", 0x30000000)}
V6M = {
    1: ("HardFault", {"ACCÈS"}, "read_at", 0x30000000),
    3: ("HardFault", {"NON ALIGNÉ"}, "trigger", None),
    4: ("HardFault", {"UDF"}, "undefined_instruction", None),
    6: ("HardFault", {"T=0"}, None, None),
    8: ("HardFault", {"ACCÈS"}, "write_at", 0x30000000),
}
#: carte → (description, suffixe des démos, firmware de test, fautes, adresse sans mémoire)
CARDS = {
    "f746": (boards.NUCLEO_F746, "f746", "nucleo-f746", V7M, 0x30000000),
    "f446": (boards.NUCLEO_F446, "f446", "nucleo-f446", V7M, 0x30000000),
    "l476": (boards.NUCLEO_L476, "l476", "nucleo-l476", V7M, 0x30000000),
    "f072": (boards.NUCLEO_F072, "f072", "nucleo-f072", V6M, 0x30000000),
    # le Cortex-M3 du F100 n'a pas de MPU
    "f100": (boards.VLDISCOVERY, "f100", "vldiscovery-f100", {k: v for k, v in V7M.items() if k != 7},
             0x30000000),
    "l031": (boards.NUCLEO_L031, "l031", "nucleo-l031", V6M, 0x30000000),
    "n6": (boards.NUCLEO_N6, "n6", "nucleo-n6", N6, 0x34800000),
    "rp2350": (boards.RP2350_ZERO, "rp2350", "rp2350", M33, 0x30000000),
}
#: démos construites avec le firmware de test (Pico SDK) plutôt que dans examples/<démo>
SDK_DEMOS = {"rp2350"}

FAULTS = """
import json, time
from gdbtrace.core import fault
g, s = gdbtrace, gdbtrace.s
out = {"message": g.break_on_fault(), "methode": g.fault_catch_method(), "fautes": {}}
for kind in KINDS:
    s.reset()                                   # l'arrêt sur faute doit y survivre
    s.break_("main", temporary=True); s.go(); s.wait_stopped(10)
    s.set_var("fault_kind", str(kind)); s.go()
    try:
        s.wait_stopped(5)
        stopped = True
    except TimeoutError:
        stopped = False
        s.halt(); s.wait_stopped(5)
    r = fault.analyze(s)
    out["fautes"][kind] = {
        "arret": stopped, "frame": s.frame().func, "exception": r.exception,
        "bits": [n for n, _ in r.causes], "fonction": r.fault_func, "ligne": r.fault_line,
        "adresse": r.address, "pile": r.frame.stack if r.frame else None,
        "exact": bool(r.frame and r.frame.exact), "resume": r.summary(),
        "garde": s.address_of_expr("mpu_guard[4]"), "notes": r.notes}
g.break_on_fault(False)
out["apres"] = [s.read_u32(fault.DEMCR) & fault.VC_ALL_V7, len(s.breakpoints())]
print("RESULT " + json.dumps(out))
"""

TASK = """
import json
from gdbtrace.core import fault
g, s = gdbtrace, gdbtrace.s
s.break_("worker_step", temporary=True); s.go(); s.wait_stopped(10)
g.break_on_fault()
s.write_register("pc", BAD)                     # saut sans mémoire, dans la tâche worker
s.go(); s.wait_stopped(5)
r = fault.analyze(s)
out = {"exception": r.exception, "bits": [n for n, _ in r.causes], "pile": r.frame.stack,
       "thread": r.frame.thread_mode, "pc": r.fault_pc, "texte": r.text()}
g.break_on_fault(False)
s.reset()
print("RESULT " + json.dumps(out))
"""

SEMIHOSTING = """
import json, time
g, s = gdbtrace, gdbtrace.s
g.go(until="main"); g.wait(10)
g.set("semihosting_on", 1)
counts = []
for _ in range(2):                              # en marche : aucun arrêt visible
    stops = s.stop_count
    g.go(); time.sleep(1.5)
    counts.append([s.state, s.stop_count - stops, g.term.text("semihosting").count("\\n")])
    g.halt(); g.wait(10)
time.sleep(0.3)
print("RESULT " + json.dumps({"marche": counts, "texte": g.term.text("semihosting"),
                              "lines": int(s.evaluate("lines"))}))
"""


class Card:
    def __init__(self, key, serial):
        self.key, self.serial = key, serial
        self.spec, self.suffix, self.firmware, self.faults, self.bad = CARDS[key]
        self.openocd = self.spec.openocd_cfg is not None
        #: OpenOCD par le pilote HLA de la ST-LINK : DEMCR réécrit à chaque reprise
        self.hla = self.openocd and self.spec.probe == "stlink"

    def elf(self, demo):
        folder = self.firmware if self.key in SDK_DEMOS else demo
        return os.path.join(ROOT, "examples", folder, f"{demo}-{self.suffix}.elf")

    def handler(self, exc):
        """Nom du gestionnaire de l'exception (`HardFault` …) dans la démo des fautes."""
        return f"isr_{exc.lower()}" if self.key in SDK_DEMOS else f"{exc}_Handler"

    @property
    def usual(self):
        return os.path.join(ROOT, "examples", self.firmware, f"{self.firmware}.elf")

    def argv(self, elf):
        if self.openocd:
            exe = ["--openocd-bin", os.path.join(ROOT, self.spec.openocd_bin)] if self.spec.openocd_bin else []
            return [elf, "--openocd", os.path.join(ROOT, self.spec.openocd_cfg), *exe, "--program"]
        return [elf, "--stlink", self.serial, "--stlink-ap", str(self.spec.apid), "--ram-boot", "--program"]

    def batch(self, elf, code, tmp_path, *opts, dap=False):
        """Session --batch ; rend le RESULT du script."""
        script = tmp_path / "s.py"
        script.write_text(code, encoding="utf-8")
        r = subprocess.run([sys.executable, "-m", "gdbtrace", *self.argv(elf), "--batch", *opts,
                            "--script", str(script)], capture_output=True, text=True, cwd=ROOT,
                           timeout=120, env={**os.environ, **self.env, "STLINK_DAP": "1" if dap else "0"})
        line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")), None)
        assert line, r.stdout[-2000:] + r.stderr[-2000:]
        return json.loads(line[7:]), r.stdout

    @property
    def env(self):
        """Choix de la sonde : ST-LINK par STLINK_SERIAL, debugprobe par CMSIS_DAP_SERIAL."""
        return {"CMSIS_DAP_SERIAL" if self.spec.probe == "cmsis-dap" else "STLINK_SERIAL": self.serial}


@pytest.fixture(scope="module", params=list(CARDS))
def card(request):
    serial = board_serial(request, CARDS[request.param][0])
    c = Card(request.param, serial)
    if c.key in SDK_DEMOS and not os.path.exists(os.path.join(ROOT, ".cache", "pico-sdk")):
        pytest.skip("Pico SDK absent (tools/fetch_pico_sdk.sh)")
    if c.key not in SDK_DEMOS:
        for folder in ("faults", "terminal"):
            subprocess.run(["make", "-s", "-C", os.path.join(ROOT, "examples", folder), "cartes"], check=True)
    subprocess.run(["make", "-s", "-C", os.path.join(ROOT, "examples", c.firmware)], check=True)
    yield c
    if c.openocd:
        boards.reflash(c.spec, c.firmware, serial)


# ====================================================================== arrêt sur faute
@pytest.mark.parametrize("dap", [False, True], ids=["defaut", "dapdirect"])
def test_break_on_real_faults(card, dap, tmp_path):
    """Chaque faute de la démo arrête la cible à l'entrée de son gestionnaire, après un reset ;
    cause, fonction, ligne et adresse justes."""
    if dap and not card.hla:
        pytest.skip("un seul mode (ST-LINK_gdbserver, sonde CMSIS-DAP)")
    out, _ = card.batch(card.elf("faults"), f"KINDS = {list(card.faults)}\n" + FAULTS, tmp_path, dap=dap)
    # OpenOCD par hla_swd réécrit DEMCR à chaque reprise : breakpoints, et c'est dit
    hla = card.hla and not dap
    assert out["methode"] == ("breakpoints" if hla else "vector catch"), out["message"]
    assert ("hla_swd" in out["message"]) == hla, out["message"]
    for kind, (exc, bits, func, addr) in card.faults.items():
        f = out["fautes"][str(kind)]
        assert f["arret"] and f["exception"] == exc and f["frame"] == card.handler(exc), (kind, f)
        assert bits <= set(f["bits"]) and f["exact"] and f["pile"].startswith("MSP"), (kind, f)
        if "IMPRECISERR" in bits:
            # l'écriture échoue après coup : le PC empilé est plus loin, parfois déjà dans une
            # appelante (F746 : main, revenue de write_at et trigger) ; la vue doit le dire
            assert f["fonction"] in (func, "trigger", "main") and f["ligne"], (kind, f)
            assert any("imprécise" in n for n in f["notes"]), (kind, f)
        elif func:
            assert f["fonction"] == func and f["ligne"], (kind, f)
        else:                                   # saut : la cible n'est pas dans le programme
            assert any("jump_even" in n for n in f["notes"]), (kind, f)
        if addr is not None:
            assert f["adresse"] == (f["garde"] if addr == "mpu_guard+4" else addr), (kind, f)
    assert out["apres"] == [0, 0], out["apres"]     # ni vector catch ni breakpoint laissé


def test_fault_in_a_task(card, tmp_path):
    """Faute dans une tâche FreeRTOS du firmware de test : cadre empilé sur la PSP."""
    out, _ = card.batch(card.usual, f"BAD = {card.bad:#x}\n" + TASK, tmp_path)
    assert out["exception"] == "HardFault" and out["pile"].startswith("PSP") and out["thread"], out["texte"]
    assert out["pc"] == card.bad, out["texte"]
    # BusFault non activée : escalade ; Cortex-M0 : cause déduite
    assert ({"SAUT"} if card.faults is V6M else {"FORCED", "IBUSERR"}) <= set(out["bits"]), out["texte"]
    assert "worker_task" in out["texte"], out["texte"]          # d'où vient le saut (lr)


# ====================================================================== vue Faute
def gui_scenario(out):
    """Première faute : Break dans le gestionnaire ; seconde : arrêt sur faute (menu Run)."""
    def scenario(app):
        from gdbtrace.views.fault import FaultView
        errors, statuses = out.setdefault("erreurs", []), []
        report, set_status = app.report_error, app.status.set
        app.report_error = lambda msg: (errors.append(msg.strip()), report(msg))
        app.status.set = lambda text: (statuses.append(text), set_status(text))

        def pump(until=None, timeout=15.0, seconds=0.0):
            end = time.monotonic() + (timeout if until else seconds)
            while time.monotonic() < end:
                app.root.update()
                if until is not None and until():
                    return True
                time.sleep(0.02)
            return until is None

        def stopped():
            return app.session.state == "stopped" and app.current_frame is not None

        def to_main():
            stops = app.session.stop_count
            app.reset()
            assert pump(lambda: app.session.stop_count > stops and stopped()), "reset"
            stops = app.session.stop_count
            app.session.break_("main", temporary=True)
            app.go()
            assert pump(lambda: app.session.stop_count > stops and stopped()
                        and app.current_frame.func == "main"), "main"

        def seen():
            v = app.views.find(FaultView)
            return {"statut": next((t for t in statuses if t.startswith("Faute :")), None),
                    "devant": app.views.notebooks["data"].select() == str(v),
                    "fonction": v.report.fault_func if v.report else None,
                    "lignes": [v.tree.item(i, "text") for p in v.tree.get_children()
                               for i in v.tree.get_children(p)],
                    "source": str(v.goto.cget("state"))}
        try:
            assert pump(lambda: app.session is not None and stopped() and app.busy is None
                        and app.api is not None and app._connecting is None, timeout=60), "connexion"
            pump(seconds=1.0)
            to_main()
            app.session.set_var("fault_kind", "1")
            app.go()
            pump(seconds=0.5)
            app.halt()
            assert pump(lambda: any(t.startswith("Faute :") for t in statuses)), statuses
            pump(seconds=0.5)
            out["break"] = seen()
            to_main()
            app.fault_catch_var.set(True)
            app.toggle_fault_catch()
            out["methode"], out["coche"] = app.api.fault_catch_method(), app.fault_catch_var.get()
            app.session.set_var("fault_kind", "4")
            statuses.clear()
            app.go()
            assert pump(lambda: any(t.startswith("Faute :") for t in statuses)), statuses
            pump(seconds=0.5)
            out["arret"] = seen()
            app.fault_catch_var.set(False)
            app.toggle_fault_catch()
            out["retire"] = app.api.fault_catch_method() is None and not app.session.breakpoints()
        except Exception as exc:  # noqa: BLE001 - rendu au test, l'App fermée
            out["echec"] = f"{type(exc).__name__}: {exc}"
        finally:
            app.quit()
    return scenario


def test_fault_view(card, tmp_path, monkeypatch):
    """Vue Faute sur une vraie faute : barre d'état, vue au premier plan, causes et cadre."""
    for name, value in card.env.items():
        monkeypatch.setenv(name, value)
    out = {}
    boards.run_main([*card.argv(card.elf("faults")), "--layout", str(tmp_path / "layout.json")],
                    gui_scenario(out))
    assert "echec" not in out and not out["erreurs"], out
    for step, kind in (("break", 1), ("arret", 4)):
        exc, bits, func, addr = card.faults[kind]
        v = out[step]
        assert v["statut"].startswith(f"Faute : {exc}") and func in v["statut"], v
        if addr:
            assert f"{addr:#x}" in v["statut"], v
        assert v["devant"] and v["fonction"] == func and v["source"] == "normal", v
        assert bits | {"pc", "lr", "r0", "xpsr"} <= set(v["lignes"]), v
    assert out["methode"] == ("breakpoints" if card.hla else "vector catch") and out["coche"], out
    assert out["retire"], out


# ====================================================================== semihosting
@pytest.mark.parametrize("dap", [False, True], ids=["defaut", "dapdirect"])
def test_semihosting_served_by_openocd(card, dap, tmp_path):
    """BKPT 0xAB servi par OpenOCD, texte lu sur sa socket : toutes les lignes, dans l'ordre,
    sans arrêt visible, aussi après une reprise."""
    if not card.openocd:
        pytest.skip("ST-LINK_gdbserver ne sert pas le semihosting sur une socket")
    if dap and not card.hla:
        pytest.skip("sonde CMSIS-DAP : un seul mode")
    out, stdout = card.batch(card.elf("terminal"), SEMIHOSTING, tmp_path, "--semihosting", dap=dap)
    assert "semihosting : servi par OpenOCD" in stdout, stdout
    for state, stops, _ in out["marche"]:
        assert state == "running" and stops == 0, out
    assert 0 < out["marche"][0][2] < out["marche"][1][2], out
    lines = out["texte"].splitlines()
    assert lines == [f"ligne {i}" for i in range(len(lines))] and len(lines) in (out["lines"], out["lines"] + 1), out
