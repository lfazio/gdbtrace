"""Test sur carte : RP2350-Zero (RP2350, deux Cortex-M33) derrière une sonde debugprobe
(CMSIS-DAP, une autre RP2350-Zero), par l'OpenOCD de Raspberry Pi (github.com/raspberrypi/openocd,
branche sdk-2.2.0, installé dans `.cache/openocd-rp`). Session de `configs/rp2350-zero.yaml`, en `--batch` : démo FreeRTOS sur
le cœur 0, boucle `core1_step` sur le cœur 1 (examples/rp2350), programmée dans la flash.

- deux cœurs, une session chacun (`--core cpu1=127.0.0.1:3334`) ;
- arrêt croisé par les CTI (un canal par cœur) : Go de tous les cœurs jusqu'à un breakpoint du
  cœur 0, depuis ce breakpoint aussi (gdb ne l'enjambe plus lui-même), le cœur 1 arrêté avec lui ;
- trace des deux cœurs par la FIFO de capture et le DMA (trace/rpfifo.py) : chaque flux décodé
  sans erreur, celui du cœur 0 finit juste avant le breakpoint, celui du cœur 1 dans sa boucle ;
  le flux du cœur 0 décodé par OpenCSD donne le même chemin (si `.cache/opencsd`) ;
- reset : les deux cœurs repartent (le cœur 1 relancé par le cœur 0, voir le `.cfg`) ;
- un cœur seul : ITM et ETM par la FIFO, sans débordement ;
- `-k probe` : port de trace parallèle capturé par la sonde elle-même (firmware de la branche
  feature/tpiu-capture du fork, fils GPIO 1-5 de la cible → GPIO 7-11 de la sonde), session de
  `configs/rp2350-zero-probe.yaml` (démo à 30 MHz, `make -C examples/rp2350 probe`) : la
  première exécution part de la ROM de démarrage (perdue, dite), les suivantes décodées sans
  erreur jusqu'au breakpoint, le flux redonné par OpenCSD, les broches rendues à l'arrêt ; le
  firmware habituel est remis ensuite. Ignoré sans pyusb ni interface de capture sur la sonde ;
  `GDBTRACE_PROBE_WIDTH` : largeur du port câblé (4 par défaut).

Rien n'est écrit dans l'OTP. Reproductible : `make -C examples/rp2350` (Pico SDK :
`tools/fetch_pico_sdk.sh`). Relevé : tests/artifacts/board-rp2350.json.
"""
import json
import os
import subprocess
import sys

import pytest
from conftest import ROOT, board_serial

import boards

ELF = os.path.join(ROOT, "examples", "rp2350", "rp2350.elf")
ELF_PROBE = os.path.join(ROOT, "examples", "rp2350", "rp2350-30mhz.elf")
ARTIFACT = os.path.join(ROOT, "tests", "artifacts", "board-rp2350.json")

SCRIPT = r'''
import json, os, time
from gdbtrace.trace.etm.qemu_log import Step
g = gdbtrace
tm = g.trace
out = {"phases": {}}

def last_step(trace):
    for e in reversed(trace.history):
        if isinstance(e, Step):
            return e.addr
    return None

def where(s, addr):
    return s.cli(f"info symbol {addr:#x}").split(" in section")[0].strip() if addr is not None else ""

def stats(trace):
    return {k: trace.stats[k] for k in ("instructions", "erreurs", "atomes perdus", "trous")}

cores = g.cores(quiet=True)
s0, s1 = cores[0].session, cores[1].session
out["cores"] = [c.name for c in cores]
out["chip"] = getattr(getattr(tm.tmc, "chip", None), "name", None)
out["cti"] = g.cti_sync().summary()
bp = g.break_("vTaskDelay")
bp_addr = int(bp.addr, 16)                  # après le prologue
runs = []
for k in range(4):                          # le premier suit la programmation (reset)
    c1 = int(s1.evaluate("core1_count"))
    t = time.monotonic()
    g.go_all()
    s0.wait_stopped(10)
    end = time.monotonic() + 2
    while s1.state != "stopped" and time.monotonic() < end:
        time.sleep(0.01)
    tm.wait_etm()
    for st in tm.core_streams.values():
        end = time.monotonic() + 10
        while st.pending() and time.monotonic() < end:
            time.sleep(0.02)
    time.sleep(0.2)
    t1 = tm.core_traces["cpu1"]
    a0, a1 = last_step(tm.etm), last_step(t1)
    runs.append({"pc0": s0.register("pc"), "reason": s0.stop_reason.get("reason"),
                 "c1_state": s1.state, "pc1": s1.register("pc") if s1.state == "stopped" else None,
                 "c1_steps": int(s1.evaluate("core1_count")) - c1,
                 "last0": a0, "last0_in": where(s0, a0), "last1": a1, "last1_in": where(s1, a1),
                 "streams": {str(i): len(v) for i, v in tm.tmc.last_streams.items()},
                 "wrapped": tm.tmc.last_wrapped, "words": tm.tmc.last_words, "lost": tm.tmc.lost,
                 "stats0": stats(tm.etm), "stats1": stats(t1)})
    if k == 3:
        with open(os.environ["RP_ETM"], "wb") as fh:
            fh.write(tm.tmc.last_streams.get(2, b""))
out["bp"] = bp_addr
out["runs"] = runs
out["fifo"] = {"overflows": tm.tmc.overflows, "dma_errors": tm.tmc.dma_errors,
               "describe": tm.tmc.describe()}
g.delete(bp.number if hasattr(bp, "number") else bp)
# reset : les deux cœurs repartent
g.s.reset()
g.go_all()
time.sleep(0.5)
g.halt_all()
s0.wait_stopped(10)
end = time.monotonic() + 2
while s1.state != "stopped" and time.monotonic() < end:
    time.sleep(0.01)
out["reset"] = {"started": int(s1.evaluate("core1_started")), "count": int(s1.evaluate("core1_count")),
                "ticks": int(g.eval("xTickCount"))}
g.go_all(); time.sleep(0.3); g.halt_all(); s0.wait_stopped(10)
end = time.monotonic() + 2
while s1.state != "stopped" and time.monotonic() < end:
    time.sleep(0.01)
out["reset"]["count_after"] = int(s1.evaluate("core1_count"))
out["reset"]["ticks_after"] = int(g.eval("xTickCount"))
with open(os.environ["RP_OUT"], "w") as fh:
    json.dump(out, fh, indent=1)
g.go_all()
'''

SCRIPT_ONE = r'''
import json, os, time
g = gdbtrace
tm = g.trace
bp = g.break_("vTaskDelay")
runs = []
for k in range(4):
    g.go(); g.s.wait_stopped(10); tm.wait_etm(); time.sleep(0.3)
    runs.append({"wrapped": tm.tmc.last_wrapped, "itm_errors": tm.session.stats["erreurs"],
                 "itm_bytes": len(tm.tmc.last_streams.get(1, b""))})
g.delete(bp.number)
# trace de données du DWT (ARMv8-M) par l'ITM : arrêt juste après chaque `produced++` (l'anneau
# de 32 Ko garde la fin de l'exécution : l'écriture y est)
g.var_trace("produced")
bp = g.break_("vTaskDelay", task="producer")
for k in range(6):
    g.go(); g.s.wait_stopped(10); tm.wait_etm()
g.delete(bp.number)
values = [smp.raw for smp in g.var_samples("produced", None)]
real = int(g.s.evaluate("produced"))
g.var_trace_stop()
out = {"runs": runs, "itm": tm.session.stats if tm.session else None, "ports": tm.tmc.ports,
       "overflows": tm.tmc.overflows, "errors": tm.etm.stats["erreurs"],
       "instructions": tm.etm.stats["instructions"], "task_port": len(g.itm(31)),
       "task_log": tm.task_log_active, "produced": values, "produced_now": real}
with open(os.environ["RP_OUT"], "w") as fh:
    json.dump(out, fh)
g.go()
'''

SCRIPT_PROBE = r'''
import json, os
from gdbtrace.trace.etm.qemu_log import Step
g = gdbtrace
tm = g.trace
bp = g.break_("vTaskDelay")
runs = []
for k in range(4):                          # le premier part de la ROM de démarrage
    g.go(); g.s.wait_stopped(10); tm.wait_etm(30)
    c = tm.tmc
    last = next((e.addr for e in reversed(tm.etm.history) if isinstance(e, Step)), None)
    runs.append({"pc": g.s.register("pc"), "lost": c.lost, "unaligned": c.unaligned,
                 "overflows": c.overflows, "wrapped": c.last_wrapped,
                 "streams": {str(i): len(v) for i, v in c.last_streams.items()},
                 "errors": tm.etm.stats["erreurs"], "instructions": tm.etm.stats["instructions"],
                 "last": last, "pins": g.s.read_u32(0x4002800c) & 0x1F})
    if k == 3:
        with open(os.environ["RP_ETM"], "wb") as fh:
            fh.write(c.last_streams.get(2, b""))
out = {"bp": int(bp.addr, 16), "runs": runs, "describe": tm.tmc.describe(), "width": tm.tmc.width,
       "calibration": tm.tmc.calibration.describe() if tm.tmc.calibration else None}
with open(os.environ["RP_OUT"], "w") as fh:
    json.dump(out, fh)
g.go()
'''


@pytest.fixture(scope="module")
def probe(request):
    serial = board_serial(request, boards.RP2350_ZERO)
    if not os.path.exists(os.path.join(ROOT, ".cache", "pico-sdk")):
        pytest.skip("Pico SDK absent (tools/fetch_pico_sdk.sh)")
    subprocess.run(["make", "-s", "-C", os.path.join(ROOT, "examples", "rp2350")], check=True)
    return serial


def _run(serial, args, script, tmp_path, timeout=300):
    path = tmp_path / "script.py"
    path.write_text(script)
    out = tmp_path / "out.json"
    env = dict(os.environ, CMSIS_DAP_SERIAL=serial, RP_OUT=str(out), RP_ETM=str(tmp_path / "etm.bin"))
    r = subprocess.run([sys.executable, "-m", "gdbtrace", *args, "--batch", "--script", str(path)],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
    assert out.exists(), (r.stdout + r.stderr)[-4000:]
    return json.loads(out.read_text()), r.stdout + r.stderr


@pytest.fixture(scope="module")
def two_cores(probe, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("rp2350")
    res, log = _run(probe, ["--config", "configs/rp2350-zero.yaml"], SCRIPT, tmp)
    res["etm"] = str(tmp / "etm.bin")
    os.makedirs(os.path.dirname(ARTIFACT), exist_ok=True)
    with open(ARTIFACT, "w") as fh:
        json.dump({k: v for k, v in res.items() if k != "etm"}, fh, indent=1)
    res["log"] = log
    return res


def test_two_sessions_and_cti(two_cores):
    assert two_cores["cores"][1] == "cpu1" and len(two_cores["cores"]) == 2
    assert two_cores["chip"] == "RP2350"
    assert "un canal par cœur" in two_cores["cti"] and two_cores["cti"].count("0xe0042000") == 2
    assert "ETM (ETMv4) vers la FIFO de capture : ID 2" in two_cores["log"]


def test_breakpoint_stops_both_cores(two_cores):
    """Chaque Go de tous les cœurs, le premier depuis un breakpoint, s'arrête au breakpoint du
    cœur 0 ; le cœur 1 est arrêté avec lui, par le CTI (pas après un délai)."""
    for run in two_cores["runs"]:
        assert run["pc0"] == two_cores["bp"] and run["reason"] == "breakpoint-hit", run
        assert run["c1_state"] == "stopped", run
    assert "arrêt croisé interne" not in two_cores["log"]      # aucun arrêt rattrapé


def test_both_traces_decode_cleanly(two_cores):
    """La première exécution suit la programmation : le runtime du Pico SDK remet le DMA à
    zéro, elle est sans trace (dit). Les suivantes : les deux flux de la FIFO décodés sans
    erreur ; le cœur 0 finit juste avant le breakpoint (prologue), le cœur 1 dans sa boucle
    (s'il a tourné : un breakpoint atteint aussitôt l'arrête avant sa reprise)."""
    runs = two_cores["runs"]
    assert runs[0]["lost"] == 1 and "sans trace" in two_cores["fifo"]["describe"]
    for prev, run in zip(runs, runs[1:]):
        assert run["lost"] == 1, run                       # aucune autre perdue
        assert run["streams"].get("2"), run
        for st in ("stats0", "stats1"):
            assert run[st]["erreurs"] == prev[st]["erreurs"], run
        assert 0 < two_cores["bp"] - run["last0"] <= 8 or "vTaskDelay" in run["last0_in"], run
        if run["c1_steps"] > 0:
            assert run["streams"].get("3"), run
            assert run["last1_in"].startswith(("core1_step", "core1_main")), run
    assert runs[-1]["stats0"]["instructions"] > runs[0]["stats0"]["instructions"] + 10_000
    fifo = two_cores["fifo"]
    assert fifo["overflows"] == 0 and fifo["dma_errors"] == 0, fifo


def test_core0_stream_matches_opencsd(two_cores, tmp_path):
    import opencsd
    if opencsd.lister() is None:
        pytest.skip("OpenCSD absent (tools/build_opencsd.sh)")
    from gdbtrace.trace.etm import flow4
    from gdbtrace.trace.etm.image import CodeImage
    from gdbtrace.trace.etm.qemu_log import Step
    from gdbtrace.trace.tpiu import frame_bytes
    data = open(two_cores["etm"], "rb").read()
    assert data
    img = CodeImage(ELF)
    events, _packets, flow = flow4.decode(data, img, max_spec=0, commit_opt1=True)
    ours = [e.addr for e in events if isinstance(e, Step)]
    snap = tmp_path / "ocsd"
    opencsd.make_snapshot_etm4(str(snap), img, frame_bytes(2, data), idr=opencsd.ETM_M33_IDR)
    theirs_ev, errors = opencsd.decode(str(snap), img, etm4=True)
    theirs = [e[1] for e in theirs_ev if e[0] == "step"]
    assert not errors and flow.stats.errors == 0
    assert ours == theirs and len(ours) > 1000


def test_reset_keeps_both_cores_running(two_cores):
    r = two_cores["reset"]
    assert r["started"] == 1
    assert r["count_after"] > r["count"] and r["ticks_after"] > r["ticks"], r


def test_single_core_itm_and_etm(probe, tmp_path):
    """Un cœur : ITM (ID 1) et ETM du cœur 0 par la FIFO, deux entrées du funnel, sans
    débordement ; le temps des tâches reste celui du journal en RAM."""
    args = [ELF, "--openocd", "configs/rp2350-zero.cfg", "--openocd-bin",
            ".cache/openocd-rp/bin/openocd", "--no-load", "--cpu-hz", "150000000",
            "--swo-config", "--etm-config", "--etm-port", "etr"]
    res, log = _run(probe, args, SCRIPT_ONE, tmp_path)
    assert res["ports"] == 0x3 and res["overflows"] == 0, log[-2000:]
    assert res["itm"]["octets"] > 0 and any(r["itm_bytes"] for r in res["runs"])
    # sans paquets de synchronisation (ils font déborder la FIFO), l'ITM d'un anneau qui a tourné
    # commence au milieu d'un paquet : des erreurs là seulement
    errors = 0
    for run in res["runs"]:
        assert run["wrapped"] or run["itm_errors"] == errors, res["runs"]
        errors = run["itm_errors"]
    assert res["errors"] == 0 and res["instructions"] > 10_000
    assert res["task_port"] > 0 and res["task_log"]
    # Var.TRACE de `produced` : chaque écriture de producer, la dernière = la RAM
    vals = res["produced"]
    assert len(vals) >= 5 and vals[-1] == res["produced_now"], vals[-20:]
    assert all(b == a + 1 for a, b in zip(vals, vals[1:])), vals[-20:]


@pytest.fixture(scope="module")
def pin_capture(probe, tmp_path_factory):
    """Session du port de trace capturé par la sonde, puis firmware habituel remis."""
    pytest.importorskip("usb", reason="pyusb absent (pip install -e '.[probe]')")
    from gdbtrace.trace import rpprobe
    try:
        rpprobe.UsbProbe.find(probe).close()
    except rpprobe.ProbeError as exc:
        pytest.skip(f"sonde sans capture du port de trace : {exc}")
    subprocess.run(["make", "-s", "-C", os.path.join(ROOT, "examples", "rp2350"), "probe"], check=True)
    width = os.environ.get("GDBTRACE_PROBE_WIDTH")
    args = ["--config", "configs/rp2350-zero-probe.yaml"] + (["--etm-width", width] if width else [])
    tmp = tmp_path_factory.mktemp("rp2350-probe")
    try:
        res, log = _run(probe, args, SCRIPT_PROBE, tmp)
    finally:                                # le firmware habituel (150 MHz), laissé en marche
        subprocess.run([sys.executable, "-m", "gdbtrace", ELF, "--openocd", "configs/rp2350-zero.cfg",
                        "--openocd-bin", ".cache/openocd-rp/bin/openocd", "--program", "--go",
                        "--batch"], cwd=ROOT, env=dict(os.environ, CMSIS_DAP_SERIAL=probe),
                       capture_output=True, text=True, timeout=300, check=True)
    res["etm"], res["log"] = str(tmp / "etm.bin"), log
    return res


def test_probe_trace_decodes_cleanly(pin_capture):
    """La première exécution suit la programmation : partie de la ROM de démarrage, sans
    capture (dit), le calibrage est fait à la reprise suivante. Les autres : flux de l'ETM du
    cœur 0 seul sur le port, décodé sans erreur jusqu'au breakpoint ; sonde jamais débordée,
    toujours alignée ; broches rendues cible arrêtée."""
    runs, bp = pin_capture["runs"], pin_capture["bp"]
    assert runs[0]["lost"] == 1 and "sans trace" in pin_capture["describe"], pin_capture["log"][-3000:]
    assert pin_capture["calibration"], pin_capture["describe"]
    assert "ETM (ETMv4) vers le port de trace (sonde debugprobe) : ID 2" in pin_capture["log"]
    for prev, run in zip(runs, runs[1:]):
        assert run["pc"] == bp and run["lost"] == 1 and run["unaligned"] == 0, run
        assert run["overflows"] == 0 and set(run["streams"]) == {"2"}, run
        assert run["errors"] == 0 and run["instructions"] > prev["instructions"], run
        assert 0 < bp - run["last"] <= 8, run
    assert all(run["pins"] == 0x1F for run in runs), runs
    assert runs[-1]["instructions"] > 10_000


def test_probe_stream_matches_opencsd(pin_capture, tmp_path):
    import opencsd
    if opencsd.lister() is None:
        pytest.skip("OpenCSD absent (tools/build_opencsd.sh)")
    from gdbtrace.trace.etm import flow4
    from gdbtrace.trace.etm.image import CodeImage
    from gdbtrace.trace.etm.qemu_log import Step
    from gdbtrace.trace.tpiu import frame_bytes
    data = open(pin_capture["etm"], "rb").read()
    assert data
    img = CodeImage(ELF_PROBE)
    events, _packets, flow = flow4.decode(data, img, max_spec=0, commit_opt1=True)
    ours = [e.addr for e in events if isinstance(e, Step)]
    snap = tmp_path / "ocsd"
    opencsd.make_snapshot_etm4(str(snap), img, frame_bytes(2, data), idr=opencsd.ETM_M33_IDR)
    theirs_ev, errors = opencsd.decode(str(snap), img, etm4=True)
    theirs = [e[1] for e in theirs_ev if e[0] == "step"]
    assert not errors and flow.stats.errors == 0
    assert ours == theirs and len(ours) > 1000


# ====================================================================== GUI : les vues sur le M33
def rp2350_passes(app) -> dict:
    """Relevés propres à la RP2350, cible arrêtée : chrono, compteurs du DWT, RTT en marche,
    tables ROM et MPU, état de sécurité et SAU (le Pico SDK tourne en sécurisé), suivi d'une
    tâche FreeRTOS suspendue, et les deux cœurs. Chaque relevé rend son résultat ou son erreur."""
    from gdbtrace.core import rtos
    s, api = app.session, app.api
    out: dict = {}

    def attempt(name, fn):
        try:
            out[name] = fn()
        except Exception as exc:  # noqa: BLE001 - rendu au test
            out[name] = {"erreur": f"{type(exc).__name__}: {exc}"}

    def security():
        st, sau = api.security(quiet=True), api.sau(quiet=True)
        return {"etat": st.label if st else None, "texte": st.text() if st else None,
                "sau": sau.summary(), "regions": [r.row() for r in sau.regions],
                "flash": sau.attribution(0x10000000)}

    def follow():
        layout = api._rtos_layout()
        _regs, frames = rtos.task_context(s, layout, api._find_task("consumer"))
        real = s.read_registers_raw(["pc", "sp"])
        api.follow_task("consumer")
        try:
            followed = [f.func for f in api.focus.frames()]
            pc = s.read_registers_raw(["pc"])["pc"]
        finally:
            api.follow_task(None)
        return {"pile": followed, "contexte": [f.func for f in frames], "pc_tache": pc,
                "pc_reel": real["pc"], "rendus": s.read_registers_raw(["pc", "sp"]) == real}

    def cores():
        return [{"nom": c.name, "etat": c.session.state} for c in app.core_set.cores] \
            if app.core_set is not None else []

    def trace():
        """Un passage par worker_step : le cœur 0 est occupé juste avant l'arrêt (son flux tient
        dans l'anneau de 32 Ko, où la boucle du cœur 1 prend presque toute la place)."""
        from gdbtrace.trace.etm.qemu_log import Step
        tm = app.trace
        bp = s.break_("worker_step")
        try:
            s.go()
            s.wait_stopped(10)
            tm.wait_etm(60)
        finally:
            s.delete_break(bp.number)
        last = next((e.addr for e in reversed(tm.etm.history) if isinstance(e, Step)), None)
        f = app.symbols.function_at(last) if last is not None else None
        c1 = tm.core_traces.get("cpu1")
        return {"cœur0": {k: tm.etm.stats[k] for k in ("instructions", "erreurs")},
                "cpu1": {k: c1.stats[k] for k in ("instructions", "erreurs")} if c1 else None,
                "dernière": f.name if f else None, "état": tm.trace_status()}
    attempt("coeurs", cores)
    attempt("trace", trace)
    attempt("chrono", lambda: boards.chrono_passes(app))
    attempt("compteurs", lambda: boards.counters_passes(app))
    attempt("rtt", lambda: boards.rtt_live(app))
    attempt("systeme", lambda: boards.system_passes(app))
    attempt("securite", security)
    attempt("suivi", follow)
    return out


@pytest.fixture(scope="module")
def gui(probe, tmp_path_factory):
    """La session GUI de configs/rp2350-zero.yaml (deux cœurs, ETM des deux par la FIFO de
    capture, FreeRTOS sur le cœur 0), par le vrai point d'entrée ; relevé de toutes les vues
    (tests/artifacts/board-rp2350-gui.json)."""
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY (xvfb-run)")
    argv = ["--config", os.path.join(ROOT, "configs", "rp2350-zero.yaml"),
            "--layout", str(tmp_path_factory.mktemp("layout") / "layout.json")]
    old = os.environ.get("CMSIS_DAP_SERIAL")
    os.environ["CMSIS_DAP_SERIAL"] = probe
    try:
        return boards.run_gui(argv, "rp2350-gui", ready=lambda app: app.trace.tmc is not None,
                              extra=rp2350_passes)
    finally:
        if old is None:
            os.environ.pop("CMSIS_DAP_SERIAL", None)
        else:
            os.environ["CMSIS_DAP_SERIAL"] = old


def view(gui, phase, kind):
    return gui["phases"][phase][kind]


def test_gui_session_and_no_error(gui):
    assert gui["events"] == {"connecté": True, "mise en route": True, "arrêt": True,
                             "arrêt final": True, "trace décodée": True}
    assert gui["errors"] == []


#: tâches de la démo FreeRTOS des cartes (examples/freertos/main.c), sur le cœur 0
TASKS = {"producer", "consumer", "worker", "sleeper", "hog", "IDLE", "Tmr Svc"}


def test_gui_console_traces_the_setup(gui):
    text = view(gui, "arret", "console")["out"]
    assert "rp2350.elf programmé" in text and "vérifié" in text
    assert "FIFO de capture → DMA canal 15" in text
    assert "ETM (ETMv4) vers la FIFO de capture : ID 2" in text
    assert "cœur cpu1 : trace d'instructions, ID 3" in text


def test_gui_stays_responsive(gui):
    slow = {p: t for p, t in gui["max_update_s"].items() if t > 1.0}
    assert not slow and not gui["stalls"], (gui["max_update_s"], gui["stalls"][:4])


def test_gui_core_restarted_by_the_firmware_is_shown_running(gui):
    """`multicore_launch_core1` (cœur 0) remet le cœur 1 à zéro par le PSM, la demande d'arrêt
    du débogueur avec ; OpenOCD ne le dit pas à son gdb. Sa session est relancée (DHCSR), dit :
    le cœur 1 tourne, sa session le montre en marche."""
    assert "cœur cpu1 relancé hors de sa session" in view(gui, "arret", "console")["out"]
    assert gui["extra"]["coeurs"] == [{"nom": "cœur 0", "etat": "stopped"},
                                      {"nom": "cpu1", "etat": "running"}]


# ====================================================================== à l'arrêt
def test_gui_source_and_disassembly(gui):
    assert "worker_step" in view(gui, "arret", "source")["text"]
    assert "worker_step" in view(gui, "arret", "disasm")["text"]


def test_gui_registers_of_the_m33(gui):
    """Registres d'un M33 avec FPU et TrustZone : bancs sécurisé et non sécurisé."""
    rows = {r["text"].lower(): r["values"] for r in view(gui, "arret", "registers")["tree"]}
    assert {"r0", "r12", "sp", "lr", "pc", "xpsr", "msp", "psp", "control", "fpscr",
            "sécurisé", "non sécurisé"} <= set(rows), rows.keys()
    assert rows["pc"][2].startswith("<worker_step")


def test_gui_stack_shows_file_line_and_world(gui):
    frames = view(gui, "arret", "stack")["frames"]
    assert frames[0]["values"][2] == "worker_step" and frames[0]["values"][3].startswith("main.c:")
    assert frames[0]["values"][4] == "S"                    # le Pico SDK tourne en sécurisé


def test_gui_watch_values_and_live(gui):
    before = {r["text"]: r["values"][0] for r in view(gui, "arret", "watch")["tree"]}
    live = {r["text"]: r["values"][0] for r in view(gui, "marche", "watch")["tree"]}
    assert all(before[n].isdigit() for n in ("produced", "consumed", "worked")), before
    assert int(live["consumed"]) > int(before["consumed"]), (before, live)


def test_gui_rtos_tasks_and_stacks(gui):
    """Contexte des tâches suspendues par le port ARMv8-M (PSPLIM, EXC_RETURN, r4-r11)."""
    tasks = {r["text"]: r["values"] for r in view(gui, "arret", "rtos")["tasks"]}
    assert TASKS <= set(tasks), tasks.keys()
    for name, v in tasks.items():
        used, size = (int(x.lstrip("~")) for x in v[2].split("/"))
        assert 0 < used <= size, (name, v)
    assert tasks["worker"][0] == "Running"
    tick = lambda p: int(view(gui, p, "rtos")["info"].split("tick ")[1].split()[0])  # noqa: E731
    assert tick("marche") > tick("arret")


def test_gui_peripherals_from_the_rp2350_svd(gui):
    per = view(gui, "arret", "peripherals")
    assert "RP2350" in per["dev_label"]
    assert {"CLOCKS", "RESETS", "PSM", "IO_BANK0"} <= {r["text"] for r in per["tree"]}


def test_gui_fault_view_without_fault(gui):
    fault = view(gui, "arret", "fault")
    assert fault["info"] == "pas de faute en cours", fault
    core = next(r for r in fault["tree"] if r["text"] == "Cœur")
    assert core["values"][1].startswith("sécurisé"), core


# ====================================================================== en marche, après l'arrêt
def test_gui_profile_live_by_pcsr(gui):
    """Profil en marche par DWT_PCSR, que le M33 de la RP2350 a."""
    prof = view(gui, "apres", "profile")
    funcs = {r["text"] for r in prof["funcs"]}
    assert "échantillons" in prof["info"] and {"worker_step", "prvIdleTask"} <= funcs, prof["info"]


def test_gui_task_time_from_the_ram_journal(gui):
    """Temps des tâches par le journal en RAM. Les noms sont ceux des tâches à chaque phase :
    le journal laissé par l'exécution précédente (la RAM survit à la programmation, qui y passe
    l'image) était lu, ses TCB n'en étaient plus, et leurs « noms » (des octets du code) restaient."""
    for phase in ("arret", "marche", "apres"):
        names = {r["text"] for r in view(gui, phase, "tasktime")["tree"]}
        assert names and names <= TASKS, (phase, names)
    assert {"worker", "consumer", "IDLE"} <= {r["text"] for r in view(gui, "apres", "tasktime")["tree"]}


def test_gui_trace_of_core_0_by_the_capture_fifo(gui):
    """Le cœur 1 tourne sans arrêt croisé (Go du cœur 0 seul) : hors du funnel pendant ces
    exécutions, dit ; sinon sa boucle remplit l'anneau de 32 Ko et le cœur 0 n'a plus de trace."""
    tr = gui["extra"]["trace"]
    assert "erreur" not in tr, tr
    assert tr["cœur0"]["instructions"] > 10_000 and tr["cœur0"]["erreurs"] == 0, tr
    assert tr["dernière"] == "worker_step", tr
    assert "cpu1 en marche sans arrêt croisé : hors du funnel" in tr["état"], tr["état"]
    rows = view(gui, "apres", "trace")["listing"]
    assert len(rows) > 100 and "FIFO de capture" in view(gui, "apres", "trace")["info"]


def test_gui_timing_and_coverage(gui):
    """Timing de ce que l'anneau garde (les ~2 ms d'avant l'arrêt : leur contenu dépend de
    l'instant de l'arrêt final)."""
    timing = view(gui, "apres", "timing")
    assert "µs analysés" in timing["info"] and timing["table"], timing["info"]
    cov = view(gui, "apres", "coverage")
    rows = {r["text"]: r["values"] for r in cov["tree"]}
    covered, total = (int(x) for x in rows["examples/freertos/main.c"][3].split("/"))
    assert 0 < covered <= total and "FIFO de capture" in cov["info"]


# ====================================================================== relevés du M33
def test_gui_chrono_by_cyccnt(gui):
    boards.chrono_checks(gui["extra"]["chrono"], "DWT_CYCCNT")


def test_gui_counters_of_the_dwt(gui):
    boards.counters_checks(gui["extra"]["compteurs"], "DWT")


def test_gui_rtt_read_live(gui):
    """RTT lu en marche par le port TCL d'OpenOCD (RdOff écrit), sonde CMSIS-DAP."""
    boards.rtt_checks(gui["extra"]["rtt"])


def test_gui_coresight_and_mpu(gui):
    """Tables ROM du M33 (ETMv4, CTI ; pas de TPIU dans le cœur : celui de la puce, hors de sa
    table) ; MPU ARMv8-M lue en entier."""
    boards.system_checks(gui["extra"]["systeme"], {"ROM", "SCS", "DWT", "FPB", "ITM", "ETM", "CTI"},
                         4, "ARMv8-M Mainline")


def test_gui_secure_state_and_sau(gui):
    """Le Pico SDK tourne en sécurisé ; SAU lu depuis le sécurisé (ses régions, la flash hors
    régions : sécurisée)."""
    sec = gui["extra"]["securite"]
    assert "erreur" not in sec, sec
    assert sec["etat"] == "S" and sec["texte"].startswith("sécurisé"), sec
    assert sec["sau"].startswith("SAU 8 régions") and len(sec["regions"]) == 8, sec
    assert sec["flash"] == "S", sec


def test_gui_following_a_suspended_task(gui):
    """Suivi de consumer (bloquée) : sa pile vue par gdb est celle de son contexte (port
    ARMv8-M), et les registres réels du cœur sont remis au retour."""
    f = gui["extra"]["suivi"]
    assert "erreur" not in f, f
    assert f["pile"] == f["contexte"] and "consumer_task" in f["pile"], f
    assert f["pc_tache"] != f["pc_reel"] and f["rendus"], f
