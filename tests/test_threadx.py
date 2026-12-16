"""ThreadX (core/rtos/threadx.py) : mémoire synthétique, puis démo examples/threadx sous QEMU
mps2-an385 (Cortex-M3). Le noyau est dans le dépôt (examples/threadx/threadx, MIT)."""
import os
import subprocess
import time

import pytest
from conftest import ROOT, needs_qemu

from gdbtrace.core import rtos
from gdbtrace.core.rtos import threadx as tx
from gdbtrace.core.symbols import SymbolTable

TX_DIR = os.path.join(ROOT, "examples", "threadx")
TX_ELF = os.path.join(TX_DIR, "threadx.elf")
EXPECTED = {"System Timer Thread": 0, "consumer": 3, "producer": 4, "worker": 4, "waiter": 6,
            "sleeper": 8, "hog": 9}


# ====================================================================== mémoire synthétique
class Mem:
    def __init__(self, size=0x4000):
        self.b = bytearray(size)

    def w(self, addr, v):
        self.b[addr:addr + 4] = (v & 0xFFFFFFFF).to_bytes(4, "little")

    def read(self, addr, n):
        if addr < 0 or addr + n > len(self.b):
            raise IOError(f"hors mémoire {addr:#x}")
        return bytes(self.b[addr:addr + n])


def tiny_layout():
    # TX_THREAD : id 0, stack_ptr 4, start 8, end 12, name 16, priority 20, state 24,
    # suspend_control_block 28, created_next 32 (36 octets) ; TX_SEMAPHORE : id 0, name 4,
    # count 8, created_next 12 (16 octets)
    L = tx.ThreadXLayout(tcb_size=36, t_id=0, t_stack_ptr=4, t_stack_start=8, t_stack_end=12,
                         t_name=16, t_priority=20, t_state=24, t_suspend_block=28,
                         t_created_next=32, created_ptr=0x100, created_count=0x104,
                         current_ptr=0x108)
    L.objects = [tx.ObjectList("semaphore", "sémaphore", 0x53454D41, 16, 0x110, 0x114,
                               {"id": 0, "name": 4, "count": 8, "created_next": 12})]
    return L


A, B, SEM = 0x1000, 0x1100, 0x1200


def build(mem, L):
    mem.w(L.created_ptr, A)
    mem.w(L.created_count, 2)
    mem.w(L.current_ptr, A)
    for t, nxt, name, prio, state in ((A, B, b"main", 4, 0), (B, A, b"rx", 2, 6)):
        base = 0x2000 if t == A else 0x2400          # 512 octets de pile chacune
        mem.w(t, tx.THREAD_ID)
        mem.w(t + 4, base + 0x180)
        mem.w(t + 8, base)
        mem.w(t + 12, base + 0x1FF)                  # dernier octet
        name_at = 0x300 + (t & 0xF00) // 0x10
        mem.w(t + 16, name_at)
        mem.b[name_at:name_at + len(name)] = name
        mem.w(t + 20, prio)
        mem.w(t + 24, state)
        mem.w(t + 32, nxt)
        mem.b[base:base + 0x100] = b"\xef" * 0x100   # 256 octets jamais utilisés
    mem.w(B + 28, SEM)                               # rx attend le sémaphore
    mem.w(L.objects[0].head, SEM)
    mem.w(L.objects[0].count, 1)
    mem.w(SEM, 0x53454D41)
    mem.w(SEM + 4, 0x380)
    mem.b[0x380:0x384] = b"sem\0"
    mem.w(SEM + 12, SEM)
    return mem


def test_snapshot_synthetic():
    L = tiny_layout()
    snap = tx.snapshot(L, build(Mem(), L).read)
    assert snap.incoherent is None and [t.name for t in snap.tasks] == ["rx", "main"]
    rx, main = snap.tasks
    assert main.current and main.state == "Running"
    assert rx.state == "Blocked" and rx.waiting_on == "sem"
    assert main.stack_size == 0x200 and main.stack_used == 0x80 and main.stack_free_min == 0x100
    (sem,) = snap.objects
    assert sem.name == "sem" and sem.kind == "sémaphore" and sem.waiting_receive == ["rx"]


def test_incoherences():
    L = tiny_layout()
    for addr, value in ((B, 0x1234), (L.created_count, 3), (A + 32, B + 4), (L.current_ptr, 0x2000)):
        mem = build(Mem(), L)
        mem.w(addr, value)
        assert tx.snapshot(L, mem.read).incoherent, (hex(addr), value)


def test_context_layout():
    """EXC_RETURN, s16-s31 si contexte FPU, r4-r11, puis le cadre matériel."""
    mem = Mem(0x400)
    top = 0x100
    mem.w(top, 0xFFFFFFFD)
    for i in range(8):
        mem.w(top + 4 + 4 * i, 0x40 + i)             # r4-r11
        mem.w(top + 36 + 4 * i, 0x1000 + i)          # r0 r1 r2 r3 r12 lr pc xpsr
    t = rtos.Task(tcb=0, name="t", state="Blocked", priority=1, base_priority=None, number=None,
                  stack_base=0, stack_end=None, stack_top=top, stack_size=None, stack_used=None,
                  stack_free_min=None, runtime=None)
    regs = tx.task_registers(tx.ThreadXLayout(), t, mem.read)
    assert (regs["r4"], regs["r11"], regs["pc"], regs["sp"]) == (0x40, 0x47, 0x1006, top + 68)
    mem.w(top, 0xFFFFFFED)                           # contexte FPU : s16-s31 avant r4-r11
    for i in range(8):
        mem.w(top + 4 + 64 + 4 * i, 0x50 + i)
        mem.w(top + 4 + 64 + 32 + 4 * i, 0x2000 + i)
    regs = tx.task_registers(tx.ThreadXLayout(), t, mem.read)
    assert (regs["r4"], regs["pc"], regs["sp"]) == (0x50, 0x2006, top + 4 + 64 + 32 + 32 + 72)


# ====================================================================== démo sous QEMU
@pytest.fixture(scope="session")
def threadx_elf():
    subprocess.run(["make", "-s", "-C", TX_DIR], check=True, capture_output=True)
    return TX_ELF


@pytest.fixture(scope="module")
def tx_session(threadx_elf):
    """Démo ThreadX arrêtée dans worker_step(), ordonnanceur démarré depuis ~0,3 s."""
    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    s = Session()
    s.connect(threadx_elf, QemuTarget(elf=threadx_elf, gdb_port=free_port()))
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
def stopped(tx_session):
    s = tx_session
    if s.state == "running":
        s.halt()
        s.wait_stopped(5)
    return s, rtos.layout_for(s, SymbolTable(TX_ELF))


@needs_qemu
def test_threads_and_objects(stopped):
    s, L = stopped
    assert rtos.detect(SymbolTable(TX_ELF)) == "threadx" and L.kind == "threadx"
    snap = rtos.snapshot(L, s.read_memory, current_sp=s.task_sp())
    assert snap.incoherent is None and snap.overflows == [] and snap.tick > 0
    assert {t.name: t.priority for t in snap.tasks} == EXPECTED
    st = {t.name: (t.state, t.waiting_on) for t in snap.tasks}
    assert st["worker"] == ("Running", None) and st["sleeper"] == ("Suspended", None)
    assert st["consumer"] == ("Blocked", "cmd_queue") and st["hog"] == ("Blocked", "done_sem")
    assert st["waiter"] == ("Blocked", "events")
    assert st["producer"] == ("Blocked", "délai (tx_thread_sleep)")
    objs = {o.name: o for o in snap.objects}
    assert objs["data_mutex"].holder == "worker" and objs["done_sem"].waiting_receive == ["hog"]
    assert objs["cmd_queue"].length == 8 and objs["cmd_queue"].waiting_receive == ["consumer"]
    assert objs["cmd_queue"].count == int(s.evaluate("cmd_queue.tx_queue_enqueued"))
    assert objs["stack_pool"].count == int(s.evaluate("stack_pool.tx_byte_pool_available"))


@needs_qemu
def test_stack_marks(stopped):
    """Pile jamais utilisée (motif 0xEF) : au plus jusqu'au SP sauvé, et au plus le relevé de
    ThreadX (tx_thread_stack_highest_ptr, SP le plus bas vu avant les sauvegardes de PendSV)."""
    s, L = stopped
    snap = rtos.snapshot(L, s.read_memory)
    for t in snap.tasks:
        highest = int(s.evaluate(f"(unsigned long)((TX_THREAD *){t.tcb:#x})->tx_thread_stack_highest_ptr")
                      .split()[0], 0)
        assert 0 < t.stack_free_min <= highest - t.stack_base, t.name
        if not t.current:
            assert t.stack_free_min <= t.stack_top - t.stack_base, t.name
    assert snap.task("hog").stack_percent > 60


@needs_qemu
def test_task_contexts(stopped):
    s, L = stopped
    snap = rtos.snapshot(L, s.read_memory, current_sp=s.task_sp())
    pc = s.register("pc")
    for name, inner in (("consumer", "_tx_queue_receive"), ("hog", "_tx_semaphore_get"),
                        ("waiter", "_tx_event_flags_get"), ("producer", "_tx_thread_sleep"),
                        ("sleeper", "_tx_thread_suspend")):
        _regs, frames = rtos.task_context(s, L, snap.task(name))
        funcs = [f.func for f in frames]
        assert funcs[-2:] == [f"{name}_entry", "_tx_thread_shell_entry"] and inner in funcs, funcs
    assert s.register("pc") == pc
    _regs, frames = rtos.task_context(s, L, snap.current)
    assert [f.func for f in frames] == ["worker_step", "worker_entry", "_tx_thread_shell_entry"]


@needs_qemu
def test_fpu_context_of_a_suspended_thread(threadx_elf):
    """Cortex-M4F (QEMU mps2-an386, threadx-m4f.elf) : EXC_RETURN, s16-s31, r4-r11 sauvés par le
    port, s0-s15 et FPSCR dans le cadre matériel étendu."""
    from conftest import check_fpu_task

    from gdbtrace.core.scripting import ScriptAPI
    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    elf = os.path.join(TX_DIR, "threadx-m4f.elf")
    s = Session()
    s.connect(elf, QemuTarget(elf=elf, machine="mps2-an386", gdb_port=free_port()))
    try:
        check_fpu_task(s, ScriptAPI(s))
    finally:
        s.disconnect()


@needs_qemu
def test_script_api_live_and_task_breakpoint(tx_session, capsys):
    from gdbtrace.core.scripting import ScriptAPI
    s = tx_session
    if s.state == "running":
        s.halt()
        s.wait_stopped(5)
    api = ScriptAPI(s, s.target.live_memory())
    try:
        assert {t.name for t in api.tasks()} == set(EXPECTED)
        assert {o.name for o in api.queues()} >= {"cmd_queue", "data_mutex", "done_sem", "events"}
        assert "pris par worker" in capsys.readouterr().out
        # producer et worker appellent tx_thread_sleep : arrêt seulement dans producer
        bp = api.break_("_tx_thread_sleep", task="producer")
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


@needs_qemu
def test_task_times_from_the_ram_log(threadx_elf, tmp_path):
    from test_task_log import run_demo
    script = """
import time
gdbtrace.go(); time.sleep(0.6); gdbtrace.halt(); gdbtrace.wait()
rows = gdbtrace.task_times(unit="us")
names = {t.name for t in rows}
assert {"worker", "producer", "consumer"} <= names, names
idle = [t for t in rows if t.name == "(inactif)"]   # journalisé à part (attente de l'ordonnanceur), plus compté
assert idle and idle[0].tcb == 0 and idle[0].gross > 0, rows   # au thread sortant
assert gdbtrace.trace.task_log.hz == 25000000
span = gdbtrace.trace.tasktrace.span
assert sum(t.gross for t in rows) <= span + 1
print("OK")
"""
    r = run_demo(threadx_elf, None, script, tmp_path)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout + r.stderr
    assert "journal des tâches en RAM (horloge du firmware, 25 000 000 Hz)" in r.stdout


@needs_qemu
def test_mcp_tools(threadx_elf):
    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{os.path.relpath(threadx_elf, ROOT)} --os threadx")
        c("break", location="worker_step")
        c("go")
        text = c("rtos")
        assert "*worker" in text and "System Timer Thread" in text
        assert "done_sem" in c("queues")
        assert "_tx_queue_receive" in c("task", name="consumer")
    finally:
        c.close()


@needs_qemu
def test_rtos_view(threadx_elf, tmp_path):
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
        s.connect(threadx_elf, QemuTarget(elf=threadx_elf, gdb_port=free_port()))
        app.attach(s)
        v = app.views.show(RtosView)
        run_to(app, "worker_step")                   # 1er passage : hog n'a pas encore tourné
        stops = s.stop_count                         # 2e (un nouvel arrêt) : tous bloqués
        s.break_("worker_step", temporary=True)
        app.go()
        assert pump(app, lambda: s.stop_count > stops and s.state == "stopped"
                    and app.current_frame is not None and app.current_frame.func == "worker_step")
        assert v.info.cget("text").startswith("ThreadX")
        rows = {v.tasks.item(i, "text"): v.tasks.item(i, "values") for i in v.tasks.get_children()}
        assert set(rows) == set(EXPECTED) and rows["worker"][0] == "Running"
        assert rows["hog"][6] == "done_sem"
        objs = {v.objects.item(i, "text"): v.objects.item(i, "values") for i in v.objects.get_children()}
        assert objs["data_mutex"][1] == "pris par worker"
    finally:
        close_app(app)
