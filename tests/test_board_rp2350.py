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
out = {"runs": runs, "itm": tm.session.stats if tm.session else None, "ports": tm.tmc.ports,
       "overflows": tm.tmc.overflows, "errors": tm.etm.stats["erreurs"],
       "instructions": tm.etm.stats["instructions"], "task_port": len(g.itm(31)),
       "task_log": tm.task_log_active}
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
