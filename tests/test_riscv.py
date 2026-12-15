"""RISC-V sous QEMU (jalon 27) : démo `examples/riscv` (rv32imac, machine `virt`).

Architecture lue dans l'ELF (cible, options refusées), run-control et chrono par mtime, CSR,
fautes (instruction illégale, AMO mal alignée, faute d'accès) avec l'arrêt sur faute, trace
simulée depuis le journal de QEMU (Trace.List, couverture, timing, noms des traps), outils MCP,
vues du GUI. Ignorés sans `qemu-system-riscv32` ou sans `riscv64-unknown-elf-gcc`."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest
from conftest import ROOT

from gdbtrace.core.session import Session
from gdbtrace.core.target import QemuTarget, free_port

DIR = os.path.join(ROOT, "examples", "riscv")
ELF = os.path.join(DIR, "demo.elf")

needs_riscv_qemu = pytest.mark.skipif(
    not (shutil.which("qemu-system-riscv32") and shutil.which("gdb-multiarch")),
    reason="qemu-system-riscv32 / gdb-multiarch absents (apt : qemu-system-misc)")


def line_of(text: str, file: str = "main.c") -> int:
    with open(os.path.join(DIR, file), encoding="utf-8") as fh:
        for i, line in enumerate(fh, 1):
            if text in line:
                return i
    raise LookupError(text)


@pytest.fixture(scope="module")
def rv_elf():
    if not shutil.which("riscv64-unknown-elf-gcc"):
        pytest.skip("riscv64-unknown-elf-gcc absent (apt : gcc-riscv64-unknown-elf)")
    subprocess.run(["make", "-s", "-C", DIR], check=True)
    return ELF


@pytest.fixture
def rv(rv_elf):
    """Session et ScriptAPI sur la démo, arrêtées au début de main."""
    from gdbtrace.core.scripting import ScriptAPI
    s = Session()
    s.connect(rv_elf, QemuTarget(elf=rv_elf, gdb_port=free_port()))
    api = ScriptAPI(s)
    s.break_("main", temporary=True)
    s.go()
    s.wait_stopped(10)
    yield s, api
    s.disconnect()


# ====================================================================== sans QEMU
def test_arch_target_and_refused_options(rv_elf):
    from gdbtrace.__main__ import build_parser, build_target, is_native_elf, validate
    from gdbtrace.core import arch
    assert arch.elf_arch(rv_elf) == arch.RISCV32 and arch.elf_is_riscv(rv_elf)
    assert not is_native_elf(rv_elf)                        # pas un programme de l'hôte
    t = build_target(build_parser().parse_args([rv_elf]), rv_elf)
    cmd = t.command_line()
    assert (t.qemu, t.machine, t.arch) == ("qemu-system-riscv32", "virt", "riscv32")
    assert cmd[0] == "qemu-system-riscv32" and cmd[cmd.index("-M") + 1] == "virt"
    assert cmd[cmd.index("-bios") + 1] == "none"
    t = QemuTarget(elf=rv_elf)                              # construit directement : pareil
    assert (t.qemu, t.machine) == ("qemu-system-riscv32", "virt")
    errors = validate(build_parser().parse_args([rv_elf, "--swo-config", "--replay", "--etm-sim"]))
    assert any(e.startswith("--swo-config, --replay : Cortex-M seulement") for e in errors), errors
    assert validate(build_parser().parse_args([rv_elf, "--etm-sim", "--coverage", "c.json"])) == []
    assert arch.cause_name(0x80000007) == "minuterie M" and arch.cause_name(2) == "instruction illégale"
    assert arch.decode_misa(0x40101105) == "RV32 ACIMU"
    assert arch.decode_mstatus(0x1888) == "MIE MPIE MPP=M"
    from gdbtrace.mcp import environment_report            # bilan (outil check) : outils RISC-V
    text = "\n".join(environment_report()[0])
    assert "qemu-system-riscv32" in text and "riscv64-unknown-elf-gcc" in text


def test_image_classification_and_log_parsing(rv_elf):
    pytest.importorskip("capstone")
    from gdbtrace.core.symbols import SymbolTable
    from gdbtrace.trace.etm.qemu_log import ExcEntry, ExcReturn, Step
    from gdbtrace.trace.itm import exception_name
    from gdbtrace.trace.riscv_trace import RiscvImage, annotate, parse, trap_number
    img, sym = RiscvImage(rv_elf), SymbolTable(rv_elf)
    main, fib, trap = (sym.function(n).start for n in ("main", "fib", "trap_handler"))

    def walk(func, pred):
        f = sym.function_at(func)
        a = f.start
        while a < f.start + f.size:
            ins = img.instr(a)
            if pred(ins):
                return ins
            a += ins.size
        raise LookupError(func)
    call = walk(main, lambda i: i.call)
    assert call.target == sym.function("timer_init").start and call.op in ("jal", "call")
    ret = walk(fib, lambda i: i.ret)
    assert ret.op in ("ret", "jr", "jalr") and not ret.call
    loop = walk(fib, lambda i: i.cond)
    assert loop.target is not None and sym.function_at(loop.target).name == "fib"
    mret = walk(trap, lambda i: i.op == "mret")
    assert not mret.call and not mret.ret

    # interruption prise avant l'instruction annoncée, retour par mret
    a, b = call.addr, call.addr + call.size
    log = [f"Trace 0: 0x7f00 [00000000/{a:016x}/07014003/ff020201] main",
           f"Trace 0: 0x7f01 [00000000/{b:016x}/07014003/ff020201] main",
           f"Stopped execution of TB chain before 0x7f01 [{b:016x}] main",
           f"riscv_cpu_do_interrupt: hart:0, async:1, cause:00000007, epc:0x{b:x}, tval:0x0, desc=m_timer",
           f"Trace 0: 0x7f02 [00000000/{trap:016x}/07014003/ff020201] trap_handler",
           f"Trace 0: 0x7f03 [00000000/{mret.addr:016x}/07014003/ff020201] trap_handler",
           f"Trace 0: 0x7f01 [00000000/{b:016x}/07014003/ff020201] main"]
    events = list(parse(log, img))
    assert events == [Step(a), ExcEntry(trap_number(7, True), trap), Step(trap), Step(mret.addr),
                      ExcReturn(), Step(b)]
    assert events[1].ret == b and exception_name(events[1].number) == "minuterie M"
    # exception synchrone : l'instruction fautive est atteinte, le gestionnaire suit
    sync = list(parse([f"Trace 0: 0x1 [00000000/{a:016x}/0/0] main",
                       "riscv_cpu_do_interrupt: hart:0, async:0, cause:00000002, epc:0x0, tval:0x0",
                       f"Trace 0: 0x2 [00000000/{trap:016x}/0/0] trap_handler"], img))
    assert sync == [Step(a), ExcEntry(trap_number(2, False), trap), Step(trap)]
    assert exception_name(sync[1].number) == "instruction illégale"
    assert all(e.cycles >= 1 for e in annotate(events, img))


# ====================================================================== QEMU
@needs_riscv_qemu
def test_run_control_registers_chrono_and_reset(rv):
    s, api = rv
    assert s.riscv and s.arch == "riscv32"
    assert s.frame().func == "main"
    names = {n for n, _ in s.registers()}
    assert {"ra", "sp", "a0", "pc", "mstatus", "mcause", "mtvec", "mepc"} <= names
    assert s.register("mtvec") == s.address_of("trap_handler")
    s.break_("fib")
    api.go()
    api.wait(10)
    assert s.frame().func == "fib" and [f.func for f in s.backtrace()][:3] == ["fib", "update_sensor", "main"]
    m = api.chrono()
    assert m is not None and m["cycles"] > 0 and m["source"].startswith("mtime")
    assert 0 < m["secondes"] < 1                           # ticks de mtime à 10 MHz
    with pytest.raises(RuntimeError, match="Cortex-M seulement"):
        api.mpu()
    assert api.security(quiet=True) is None
    api.reset()
    assert s.register("pc") == s.address_of("_start")       # entrée de l'ELF


@needs_riscv_qemu
@pytest.mark.parametrize("kind,cause,address,text", [
    (1, 2, None, ".word 0xFFFFFFFF"),
    (2, (4, 6), True, "amoswap.w"),
    (3, 5, 0x80000, "0x00080000u"),
])
def test_faults_and_break_on_fault(rv, kind, cause, address, text):
    s, api = rv
    from gdbtrace.core import fault
    assert not fault.in_fault(s) and not api.fault(quiet=True)["en_faute"]
    assert "gestionnaire de traps trap_handler" in api.break_on_fault()
    api.set("fault_kind", kind)
    api.go()
    api.wait(10)
    assert s.frame().func == "trap_handler"                # arrêt sur faute, pas sur la minuterie
    assert fault.in_fault(s)
    r = api.fault(quiet=True)
    assert r["en_faute"] and r["architecture"] == "RISC-V"
    assert r["registres"]["mcause"] in (cause if isinstance(cause, tuple) else (cause,))
    # le `.word` d'un asm n'a pas toujours sa ligne dans le DWARF : celle du `if` qui le garde
    assert r["fonction"] == "provoke" and r["ligne"] in (line_of(text), line_of(text) - 1)
    assert r["fichier"] == "main.c" and r["pc"] == r["registres"]["mepc"]
    if address is True:
        assert r["adresse"] == r["registres"]["mtval"] and r["adresse"] & 3
    elif address is not None:
        assert r["adresse"] == address
    api.break_on_fault(False)


@needs_riscv_qemu
def test_simulated_trace_batch(rv_elf, tmp_path):
    """--etm-sim : Trace.List, couverture, timing et arbre d'appels sur le journal de QEMU."""
    pytest.importorskip("capstone")
    out_json = tmp_path / "r.json"
    script = tmp_path / "t.py"
    script.write_text(
        "import json\n"
        "g = gdbtrace\n"
        "g.break_('update_sensor', count=6)\n"
        "g.go(); g.wait(30); g.trace.wait_etm()\n"
        "g.trace_list(40)\n"
        # les 40 dernières lignes peuvent toutes être dans le gestionnaire d'un trap de minuterie
        # pris juste avant l'arrêt : les instructions compressées cherchées dans toute la trace
        "jal = g.trace_find('c.jal', show=1)\n"
        "cov = {f.name: [f.percent, f.entries] for f in g.coverage(None)}\n"
        "t = g.timing(None)\n"
        "g.call_tree(depth=4, min_pct=0)\n"
        "d = g.distribution('fib')\n"
        f"json.dump({{'source': g.trace.source_label(), 'cov': cov, 'calls': {{k: v.calls for k, v in t.stats.items()}},"
        f" 'fib': d.count if d else 0, 'jal': len(jal)}}, open({str(out_json)!r}, 'w'))\n")
    res = subprocess.run([sys.executable, "-m", "gdbtrace", rv_elf, "--etm-sim", "--batch",
                          "--script", str(script)], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr
    import json
    r = json.loads(out_json.read_text())
    assert r["source"] == "trace simulée (QEMU, RISC-V)"
    assert r["cov"]["fib"][0] == 100.0 and r["cov"]["provoke"][1] == 0
    assert "update_sensor" in res.stdout and r["jal"] > 0             # Trace.List : RV32C
    calls = r["calls"]
    assert calls["fib"] >= 5 and calls["delay"] >= 5
    assert calls.get("[minuterie M]", 0) >= 1, list(calls)        # trap nommé d'après mcause
    assert r["fib"] >= 5


@needs_riscv_qemu
def test_mcp_tools(rv_elf):
    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{rv_elf} --etm-sim")
        c("break", location="fib")
        c("go")
        regs = c("registers")
        assert "mcause" in regs and "mstatus" in regs
        assert "pas de faute en cours" in c("fault")
        assert "fib" in c("trace_list", n=20)
        assert "Cortex-M seulement" in c("mpu", ok=False)
    finally:
        c.close()


@needs_riscv_qemu
def test_gui_views(rv_elf, tmp_path):
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump

    from gdbtrace.gui.app import App
    from gdbtrace.views.fault import FaultView
    from gdbtrace.views.registers import RegistersView
    from gdbtrace.views.system import SystemView
    from gdbtrace.views.trace import TraceView
    app = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(rv_elf, QemuTarget(elf=rv_elf, gdb_port=free_port(), etm_sim=True))
        app.attach(s)
        assert app.riscv and app.trace.riscv
        s.break_("fib")
        app.go()
        assert pump(app, lambda: app.current_frame is not None and app.current_frame.func == "fib")
        assert app.security is None and not app.secure_label.winfo_ismapped()
        rv = app.views.show(RegistersView)
        rv.refresh()
        tree = rv.tree
        assert tree.get_children("")[0] == "pc" and "ra" in tree.get_children("")
        assert set(tree.get_children("#CSR")) >= {"mstatus", "mcause", "mtvec", "misa"}
        assert tree.set("misa", "info").startswith("RV32 ") and "IMAC" not in ""
        assert tree.set("mtvec", "info").startswith("direct, gestionnaire à")
        assert pump(app, lambda: app.trace.etm.stats["instructions"] > 100 and not app.trace.etm_busy)
        app.views.show(TraceView)
        assert app.trace.source_label() == "trace simulée (QEMU, RISC-V)"
        assert "RISC-V : ni ITM" in app.trace.no_trace_reason()
        sv = app.views.show(SystemView)
        sv.refresh()
        assert sv.cs_info.cget("text") == "RISC-V : pas de CoreSight"
        # faute : arrêt dans fault_handler, vue Faute renseignée, cause dans la barre d'état
        s.delete_break(s.breakpoints()[0].number)
        s.write_memory(s.address_of("fault_kind"), (1).to_bytes(4, "little"))
        s.break_("fault_handler")
        app.go()
        assert pump(app, lambda: app.current_frame is not None
                    and app.current_frame.func == "fault_handler")
        fv = app.views.show(FaultView)
        fv.refresh(force=True)
        assert fv.report.in_fault and fv.info.cget("text").startswith("instruction illégale")
        assert fv.tree.item(fv.tree.get_children("")[-1], "text") == "CSR"
        assert "instruction illégale" in app.status.get()
    finally:
        close_app(app)


# ====================================================================== FreeRTOS (port GCC/RISC-V)
RTOS_ELF = os.path.join(DIR, "freertos.elf")
EXPECTED = {"producer": 2, "consumer": 3, "worker": 2, "sleeper": 1, "hog": 1, "IDLE": 0, "Tmr Svc": 4}


@pytest.fixture
def rv_rtos(rv_elf):
    """Démo FreeRTOS RISC-V (main.c de examples/freertos) arrêtée dans worker_step(),
    ordonnanceur démarré depuis ~0,3 s."""
    import time

    from gdbtrace.core.rtos import freertos as fr
    from gdbtrace.core.symbols import SymbolTable
    s = Session()
    s.connect(RTOS_ELF, QemuTarget(elf=RTOS_ELF, gdb_port=free_port()))
    s.go()
    time.sleep(0.3)
    s.halt()
    s.break_("worker_step", temporary=True)
    s.go()
    s.wait_stopped(10)
    sym = SymbolTable(RTOS_ELF)
    assert fr.detect(sym)
    yield s, fr.FreeRtosLayout.from_session(s, sym)
    s.disconnect()


@needs_riscv_qemu
def test_freertos_tasks_use_the_riscv_frame(rv_rtos):
    from gdbtrace.core.rtos import freertos as fr
    s, L = rv_rtos
    assert L.port == "RISCV"
    snap = fr.snapshot(L, s.read_memory, current_sp=s.register("sp"))
    assert snap.incoherent is None and snap.scheduler_running
    assert {t.name: t.priority for t in snap.tasks} == EXPECTED
    assert snap.current.name == "worker" and snap.task("sleeper").state == "Suspended"
    assert snap.task("consumer").state == "Blocked"


@needs_riscv_qemu
@pytest.mark.parametrize("name,top", [("consumer", "consumer_task"), ("hog", "hog_task"),
                                      ("producer", "producer_task"), ("sleeper", "sleeper_task")])
def test_freertos_task_context_and_backtrace(rv_rtos, name, top):
    """Cadre de portContext.h relu sur la pile d'une tâche non courante (mepc, mstatus, ra,
    t0-t6…) : pile d'appels jusqu'à sa fonction, sans la frame factice (ra initial à 0),
    registres du cœur restaurés ensuite."""
    from gdbtrace.core.rtos import freertos as fr
    s, L = rv_rtos
    snap = fr.snapshot(L, s.read_memory)
    before = {r: s.register(r) for r in fr.RISCV_CORE_REGS}
    task = snap.task(name)
    regs = fr.task_registers(L, task, s.read_memory)
    assert task.stack_base <= regs["sp"] <= task.stack_end + 4
    assert regs["mstatus"] & 0x1800 == 0x1800              # MPP = M : tâches en mode machine
    # rendu la main dans une section critique (xQueueSend) : MPIE à 0 et imbrication 1
    assert regs["critical_nesting"] == (0 if regs["mstatus"] & 0x80 else 1)
    funcs = [f.func for f in fr.task_backtrace(s, regs)]
    assert funcs[-1] == top, funcs
    assert {r: s.register(r) for r in fr.RISCV_CORE_REGS} == before
    assert s.frame().func == "worker_step"
    regs, frames = fr.task_context(s, L, snap.current)    # tâche courante : registres du cœur
    assert [f.func for f in frames][-1] == "worker_task" and frames[-1].pc != 0


@needs_riscv_qemu
def test_freertos_task_times_by_mtime(rv_rtos):
    """Pas d'ITM : temps des tâches par le journal en RAM, horodaté par mtime (10 MHz)."""
    from gdbtrace.core.scripting import ScriptAPI
    from gdbtrace.trace.manager import TraceManager
    s, _L = rv_rtos
    api = ScriptAPI(s)
    api.trace = tm = TraceManager()
    from gdbtrace.core.symbols import SymbolTable
    api.symbols = sym = SymbolTable(RTOS_ELF)
    tm.setup_etm(RTOS_ELF, sym)
    assert tm.riscv and tm.task_log_active and tm.task_clock_hz(25_000_000) == 10_000_000
    api.go()
    import time
    time.sleep(0.2)
    api.halt()
    rows = api.task_times()
    names = {r.name for r in rows}
    assert {"worker", "producer", "consumer"} <= names
    assert tm.tasktrace.span > 0


@needs_riscv_qemu
def test_gui_rtos_view(rv_elf, tmp_path):
    """Vue RTOS d'un RISC-V : tâches, contexte d'une tâche bloquée (ra, sp, mstatus, pile)."""
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump

    from gdbtrace.gui.app import App
    from gdbtrace.views.rtos import RtosView
    app = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(RTOS_ELF, QemuTarget(elf=RTOS_ELF, gdb_port=free_port()))
        app.attach(s)
        s.break_("worker_step")
        app.go()
        assert pump(app, lambda: app.current_frame is not None and app.current_frame.func == "worker_step")
        v = app.views.show(RtosView)
        v.refresh()
        names = {v.tasks.item(i, "text"): v.tasks.item(i, "values") for i in v.tasks.get_children()}
        assert set(names) == set(EXPECTED) and names["worker"][0] == "Running"
        cons = next(i for i in v.tasks.get_children() if v.tasks.item(i, "text") == "consumer")
        task = next(t for t in v.snap.tasks if t.name == "consumer")
        win = v.show_context(task)
        regs = [win.regs.item(i, "text") for i in win.regs.get_children()]
        assert regs[:3] == ["pc", "ra", "sp"] and "mstatus" in regs and "xpsr" not in regs
        funcs = [win.frames_tv.item(i, "values")[0] for i in win.frames_tv.get_children()]
        assert funcs[-1] == "consumer_task", funcs
        assert cons and s.frame().func == "worker_step"
        win.destroy()
    finally:
        close_app(app)
