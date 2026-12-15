"""Zephyr (core/rtos/zephyr.py) : mémoire synthétique, puis démo examples/zephyr sous QEMU
mps2-an385 (Cortex-M3). Sources de Zephyr : tools/fetch_zephyr.sh (.cache/zephyr, avec cmake,
ninja, dtc et west) ; sans elles, les tests de la démo sont ignorés."""
import os
import shutil
import subprocess
import time

import pytest
from conftest import ROOT, needs_qemu

from gdbtrace.core import rtos
from gdbtrace.core.rtos import zephyr as zp
from gdbtrace.core.symbols import SymbolTable

Z_DIR = os.path.join(ROOT, "examples", "zephyr")
Z_ELF = os.path.join(Z_DIR, "zephyr.elf")
ZEPHYR_BASE = os.path.join(ROOT, ".cache", "zephyr", "zephyr")
EXPECTED = {"main": 0, "consumer": 3, "producer": 4, "worker": 4, "sleeper": 8, "hog": 9, "idle": 15}
IDS = ["consumer", "producer", "worker", "sleeper", "hog", "main"]      # stack_free[] de la démo


# ====================================================================== mémoire synthétique
class Mem:
    def __init__(self, size=0x4000):
        self.b = bytearray(size)

    def w(self, addr, v, n=4):
        self.b[addr:addr + n] = (v & ((1 << 8 * n) - 1)).to_bytes(n, "little")

    def read(self, addr, n):
        if addr < 0 or addr + n > len(self.b):
            raise IOError(f"hors mémoire {addr:#x}")
        return bytes(self.b[addr:addr + n])


def tiny_layout():
    # k_thread : pended_on 0, thread_state 4, prio 5, callee_saved 8 (v1..v8, psp à 40),
    # next_thread 44, stack start 48, size 52, name 56 (8 car.) : 64 octets ; k_sem : wait_q 0,
    # count 8, limit 12 (16 octets)
    L = zp.ZephyrLayout(tcb_size=64, t_state=4, t_prio=5, t_pended_on=0, t_name=56, name_len=8,
                        t_stack_start=48, t_stack_size=52, t_next=44, t_callee=8, t_psp=40,
                        threads=0x100, current=0x104)
    L.sections = [zp.ObjectSection("sem", "sémaphore", 0x200, 0x210, 16,
                                   {"wait_q": 0, "count": 8, "limit": 12})]
    L.objects_by_addr = {0x200: "sem"}
    return L


A, B = 0x1000, 0x1100


def build(mem, L):
    mem.w(L.threads, A)
    mem.w(L.current, A)
    for t, nxt, name, prio, state, base in ((A, B, b"main", 0, 0, 0x2000), (B, 0, b"rx", 0xFF, zp.PENDING, 0x2400)):
        mem.w(t + L.t_state, state, 1)
        mem.w(t + L.t_prio, prio, 1)                 # rx : -1 (coopératif)
        mem.w(t + L.t_next, nxt)
        mem.w(t + L.t_stack_start, base)
        mem.w(t + L.t_stack_size, 0x200)
        mem.w(t + L.t_psp, base + 0x180)
        mem.b[t + L.t_name:t + L.t_name + len(name)] = name
        mem.b[base:base + 0x100] = b"\xaa" * 0x100
    mem.w(B + L.t_pended_on, 0x200)                  # rx attend le sémaphore
    mem.w(0x200 + 12, 1)
    return mem


def test_snapshot_synthetic():
    L = tiny_layout()
    snap = zp.snapshot(L, build(Mem(), L).read)
    assert snap.incoherent is None and [t.name for t in snap.tasks] == ["rx", "main"]
    rx, main = snap.tasks
    assert rx.priority == -1 and rx.state == "Blocked" and rx.waiting_on == "sem"
    assert main.current and main.state == "Running"
    assert main.stack_size == 0x200 and main.stack_used == 0x80 and main.stack_free_min == 0x100
    (sem,) = snap.objects
    assert (sem.name, sem.kind, sem.length, sem.waiting_receive) == ("sem", "sémaphore", 1, ["rx"])


def test_incoherence_and_missing_monitor():
    L = tiny_layout()
    for addr, value in ((B + L.t_next, A), (L.current, 0x3000), (A + L.t_next, 0x1102)):
        mem = build(Mem(), L)
        mem.w(addr, value)
        assert zp.snapshot(L, mem.read).incoherent, (hex(addr), value)
    mem = build(Mem(), L)
    L.t_next = None                                  # sans CONFIG_THREAD_MONITOR
    assert "CONFIG_THREAD_MONITOR" in zp.snapshot(L, mem.read).incoherent


def test_context_from_callee_saved():
    L = tiny_layout()
    mem = build(Mem(), L)
    for i in range(8):
        mem.w(B + L.t_callee + 4 * i, 0x40 + i)      # r4-r11
        mem.w(0x2400 + 0x180 + 4 * i, 0x1000 + i)    # r0 r1 r2 r3 r12 lr pc xpsr
    snap = zp.snapshot(L, mem.read)
    regs = zp.task_registers(L, snap.task("rx"), mem.read)
    assert (regs["r4"], regs["r11"], regs["pc"], regs["sp"]) == (0x40, 0x47, 0x1006, 0x2400 + 0x1A0)


# ====================================================================== démo sous QEMU
needs_zephyr = pytest.mark.skipif(
    not (os.path.isfile(os.path.join(ZEPHYR_BASE, "VERSION")) and shutil.which("dtc")
         and shutil.which("ninja") and shutil.which("cmake")),
    reason="sources de Zephyr, dtc, ninja ou cmake absents : tools/fetch_zephyr.sh")


@pytest.fixture(scope="session")
def zephyr_elf():
    subprocess.run(["make", "-s", "-C", Z_DIR], check=True, capture_output=True)
    return Z_ELF


@pytest.fixture(scope="module")
def z_session(zephyr_elf):
    """Démo Zephyr arrêtée dans worker_step(), ordonnanceur démarré depuis ~0,3 s."""
    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    s = Session()
    s.connect(zephyr_elf, QemuTarget(elf=zephyr_elf, gdb_port=free_port()))
    s.go()
    time.sleep(0.3)
    s.halt()
    s.wait_stopped(5)
    s.break_("worker_step", temporary=True)
    s.go()
    s.wait_stopped(5)
    yield s
    s.disconnect()


@pytest.fixture
def stopped(z_session):
    s = z_session
    if s.state == "running":
        s.halt()
        s.wait_stopped(5)
    return s, rtos.layout_for(s, SymbolTable(Z_ELF))


@needs_zephyr
@needs_qemu
def test_fpu_context_of_a_suspended_thread(zephyr_elf):
    """Cortex-M4F (QEMU mps2-an386, zephyr-m4f.elf, CONFIG_FPU_SHARING) : s16-s31 dans
    arch.preempt_float, s0-s15 et FPSCR dans le cadre matériel étendu (arch.mode_exc_return)."""
    from conftest import check_fpu_task

    from gdbtrace.core.scripting import ScriptAPI
    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    elf = os.path.join(Z_DIR, "zephyr-m4f.elf")
    s = Session()
    s.connect(elf, QemuTarget(elf=elf, machine="mps2-an386", gdb_port=free_port()))
    try:
        check_fpu_task(s, ScriptAPI(s))
    finally:
        s.disconnect()


@needs_zephyr
@needs_qemu
def test_threads_and_objects(stopped):
    s, L = stopped
    assert rtos.detect(SymbolTable(Z_ELF)) == "zephyr" and L.kind == "zephyr"
    snap = rtos.snapshot(L, s.read_memory, current_sp=s.task_sp())
    assert snap.incoherent is None and snap.overflows == [] and snap.tick > 0
    assert {t.name: t.priority for t in snap.tasks} == EXPECTED
    st = {t.name: (t.state, t.waiting_on) for t in snap.tasks}
    assert st["worker"] == ("Running", None) and st["sleeper"] == ("Suspended", None)
    assert st["consumer"] == ("Blocked", "cmd_q") and st["hog"] == ("Blocked", "done_sem")
    assert st["producer"] == ("Blocked", "délai (k_sleep)")
    objs = {o.name: o for o in snap.objects}
    assert objs["data_mutex"].holder == "worker" and objs["done_sem"].waiting_receive == ["hog"]
    assert objs["cmd_q"].length == 8 and objs["cmd_q"].waiting_receive == ["consumer"]
    assert objs["cmd_q"].count == int(s.evaluate("cmd_q.used_msgs"))


@needs_zephyr
@needs_qemu
def test_stack_marks_match_zephyr(stopped):
    """Pile jamais utilisée (motif 0xAA) : celle que relève chaque thread
    (k_thread_stack_space_get) avant de se bloquer ; le changement de contexte qui suit peut
    descendre un peu plus bas."""
    s, L = stopped
    snap = rtos.snapshot(L, s.read_memory)
    ref = dict(zip(IDS, (int(x) for x in s.evaluate("stack_free").strip("{}").split(","))))
    for name, free in ref.items():
        if name == "worker":
            continue                                 # courant : relevé à sa dernière pause
        assert 0 <= free - snap.task(name).stack_free_min <= 128, (name, free, snap.task(name).stack_free_min)
    assert snap.task("hog").stack_percent > 60


@needs_zephyr
@needs_qemu
def test_task_contexts(stopped):
    s, L = stopped
    snap = rtos.snapshot(L, s.read_memory, current_sp=s.task_sp())
    pc = s.register("pc")
    for name, inner in (("consumer", "k_msgq_get"), ("hog", "k_sem_take"),
                        ("sleeper", "k_thread_suspend"), ("producer", "k_msleep")):
        _regs, frames = rtos.task_context(s, L, snap.task(name))
        funcs = [f.func for f in frames]
        assert funcs[-2:] == [f"{name}_entry", "z_thread_entry"] and inner in funcs, funcs
    assert s.register("pc") == pc
    _regs, frames = rtos.task_context(s, L, snap.current)
    assert [f.func for f in frames] == ["worker_step", "worker_entry", "z_thread_entry"]


@needs_zephyr
@needs_qemu
def test_script_api_live_and_task_breakpoint(z_session, capsys):
    from gdbtrace.core.scripting import ScriptAPI
    s = z_session
    if s.state == "running":
        s.halt()
        s.wait_stopped(5)
    api = ScriptAPI(s, s.target.live_memory())
    try:
        assert {t.name for t in api.tasks()} == set(EXPECTED)
        assert {o.name for o in api.queues()} >= {"cmd_q", "data_mutex", "done_sem"}
        assert "pris par worker" in capsys.readouterr().out
        # producer, worker et main appellent k_msleep : arrêt seulement dans producer
        bp = api.break_("k_msleep", task="producer")
        try:
            for _ in range(3):
                s.go()
                s.wait_stopped(5)
                assert api.rtos().current.name == "producer"
        finally:
            api.delete(bp.number)
        s.go()                                       # en marche : canal live (QMP)
        time.sleep(0.2)
        assert {t.name for t in api.tasks()} == set(EXPECTED)
    finally:
        if s.state == "running":
            s.halt()
            s.wait_stopped(5)
        api.live.close()


@needs_zephyr
@needs_qemu
def test_task_times_from_the_ram_log(zephyr_elf, tmp_path):
    from test_task_log import run_demo
    script = """
import time
gdbtrace.go(); time.sleep(0.6); gdbtrace.halt(); gdbtrace.wait()
rows = gdbtrace.task_times(unit="us")
names = {t.name for t in rows}
assert {"worker", "producer", "consumer", "idle"} <= names, names
assert gdbtrace.trace.task_log.hz == 25000000
span = gdbtrace.trace.tasktrace.span
assert sum(t.gross for t in rows) <= span + 1
print("OK")
"""
    r = run_demo(zephyr_elf, None, script, tmp_path)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout + r.stderr
    assert "journal des tâches en RAM (horloge du firmware, 25 000 000 Hz)" in r.stdout


@needs_zephyr
@needs_qemu
def test_mcp_tools(zephyr_elf):
    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{os.path.relpath(zephyr_elf, ROOT)} --os zephyr")
        c("go", wait=0)                              # tous les threads ont tourné
        time.sleep(0.3)
        c("halt")
        c("break", location="worker_step")
        c("go")
        text = c("rtos")
        assert "*worker" in text and "idle" in text
        assert "done_sem" in c("queues")
        assert "k_msgq_get" in c("task", name="consumer")
    finally:
        c.close()


@needs_zephyr
@needs_qemu
def test_rtos_view(zephyr_elf, tmp_path):
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump, run_to

    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    from gdbtrace.gui.app import App
    from gdbtrace.views.rtos import RtosView
    app = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(zephyr_elf, QemuTarget(elf=zephyr_elf, gdb_port=free_port()))
        app.attach(s)
        v = app.views.show(RtosView)
        run_to(app, "worker_step")                   # 1er passage : hog n'a pas encore tourné
        stops = s.stop_count                         # 2e (un nouvel arrêt) : tous bloqués
        s.break_("worker_step", temporary=True)
        app.go()
        assert pump(app, lambda: s.stop_count > stops and s.state == "stopped"
                    and app.current_frame is not None and app.current_frame.func == "worker_step")
        assert v.info.cget("text").startswith("Zephyr")
        rows = {v.tasks.item(i, "text"): v.tasks.item(i, "values") for i in v.tasks.get_children()}
        assert set(rows) == set(EXPECTED) and rows["worker"][0] == "Running"
        assert rows["hog"][6] == "done_sem"
        objs = {v.objects.item(i, "text"): v.objects.item(i, "values") for i in v.objects.get_children()}
        assert objs["data_mutex"][1] == "pris par worker"
    finally:
        close_app(app)
