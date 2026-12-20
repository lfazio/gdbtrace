"""RIOT (core/rtos/riot.py) : mémoire synthétique, puis démo examples/riot sous QEMU microbit
(nRF51, Cortex-M0). Sources de RIOT : tools/fetch_riot.sh (.cache/riot) ; sans elles, les tests
de la démo sont ignorés."""
import os
import subprocess
import time

import pytest
from conftest import ROOT, needs_qemu

from gdbtrace.core import rtos
from gdbtrace.core.rtos import riot
from gdbtrace.core.symbols import SymbolTable

RIOT_DIR = os.path.join(ROOT, "examples", "riot")
RIOT_ELF = os.path.join(RIOT_DIR, "riot.elf")
RIOTBASE = os.path.join(ROOT, ".cache", "riot")
EXPECTED = {"consumer": 5, "producer": 6, "worker": 6, "main": 7, "sleeper": 8, "hog": 9}


# ====================================================================== mémoire synthétique
class Mem:
    def __init__(self, size=0x3000):
        self.b = bytearray(size)

    def w(self, addr, v, n=4):
        self.b[addr:addr + n] = (v & ((1 << 8 * n) - 1)).to_bytes(n, "little")

    def read(self, addr, n):
        if addr < 0 or addr + n > len(self.b):
            raise IOError(f"hors mémoire {addr:#x}")
        return bytes(self.b[addr:addr + n])


def tiny_layout():
    # thread_t : sp 0, status 4 (1 octet), priority 5, pid 6 (2 octets), rq_entry 8, msg_queue
    # 12 (cib : read 0, write 4, mask 8), msg_array 24, stack_start 28, name 32, taille 36
    return riot.RiotLayout(
        tcb_size=36, t_sp=0, t_status=4, status_size=1, t_priority=5, t_pid=6, pid_size=2,
        t_rq_entry=8, t_msg_queue=12, t_msg_array=24, t_stack_start=28, t_name=32,
        threads=0x100, threads_len=4, num_threads=0x120, active_thread=0x124,
        status_names={3: "STATUS_MUTEX_BLOCKED", 4: "STATUS_RECEIVE_BLOCKED", 11: "STATUS_RUNNING",
                      12: "STATUS_PENDING"},
        mutexes=[("lock", 0x140)])


A, B = 0x1400, 0x1800               # thread_t en haut de leur pile


def build(mem, L):
    mem.w(L.threads + 4, A)          # pid 1
    mem.w(L.threads + 8, B)          # pid 2
    mem.w(L.num_threads, 2)
    mem.w(L.active_thread, A)
    for pid, t, name, prio, status in ((1, A, b"main", 7, 11), (2, B, b"rx", 5, 4)):
        base = t - 0x200             # 512 octets de pile sous le thread_t
        mem.w(t + L.t_pid, pid, 2)
        mem.w(t + L.t_priority, prio, 1)
        mem.w(t + L.t_status, status, 1)
        mem.w(t + L.t_stack_start, base)
        mem.w(t + L.t_sp, t - 0x40)
        mem.w(t + L.t_name, 0x200 + 0x10 * pid)
        mem.b[0x200 + 0x10 * pid:0x200 + 0x10 * pid + len(name)] = name
        for a in range(base, base + 0x100, 4):       # motif de DEVELHELP : 256 octets libres
            mem.w(a, a)
        mem.w(t + L.t_msg_queue + 8, 0xFFFFFFFF)     # pas de file (cib_init(…, 0))
    mem.w(B + L.t_msg_array, 0x300)                  # rx : file de 8 messages, 3 en attente
    mem.w(B + L.t_msg_queue + 8, 7)
    mem.w(B + L.t_msg_queue + 4, 5)
    mem.w(B + L.t_msg_queue, 2)
    return mem


def test_snapshot_synthetic():
    L = tiny_layout()
    snap = riot.snapshot(L, build(Mem(), L).read)
    assert snap.incoherent is None and [t.name for t in snap.tasks] == ["rx", "main"]   # prio 5, 7
    rx, main = snap.tasks
    assert main.current and main.state == "Running" and main.number == 1
    assert rx.state == "Blocked" and rx.waiting_on == "message (réception)"
    assert main.stack_size == 0x200 and main.stack_used == 0x40 and main.stack_free_min == 0x100
    (q,) = [o for o in snap.objects if o.kind == "file de messages"]
    assert (q.name, q.count, q.length, q.waiting_receive) == ("rx (file)", 3, 8, ["rx"])
    (m,) = [o for o in snap.objects if o.kind == "mutex"]
    assert m.name == "lock" and m.holder is None and m.count == 1           # libre


def test_constant_names_come_from_the_elf():
    """Un nom en flash se prend dans l'ELF : la sonde peut lire la flash de travers en marche
    (STM32F446 à 180 MHz), et le nom, gardé, resterait faux. Hors de l'ELF : lu sur la cible."""
    L = tiny_layout()
    mem = build(Mem(), L)
    mem.b[0x210:0x214] = b"\xf0ai\x02"               # « main » mal lu
    L.const = {0x210: "main"}.get
    assert [t.name for t in riot.snapshot(L, mem.read).tasks] == ["rx", "main"]


def test_mutex_waiters_and_incoherence():
    L = tiny_layout()
    mem = build(Mem(), L)
    mem.w(B + L.t_status, 3, 1)                      # rx attend le mutex « lock »
    mem.w(0x140, B + L.t_rq_entry)                   # file d'attente du mutex : rx
    snap = riot.snapshot(L, mem.read)
    assert snap.task("rx").waiting_on == "lock"
    (m,) = [o for o in snap.objects if o.kind == "mutex"]
    assert m.waiting_receive == ["rx"] and m.holder == "pris"
    mem.w(L.active_thread, 0)                        # cœur endormi (sched_arch_idle)
    assert riot.snapshot(L, mem.read).current is None
    for bad in ((B + L.t_pid, 3, 2), (L.num_threads, 3, 4), (L.active_thread, 0x1000, 4)):
        m2 = build(Mem(), L)
        m2.w(*bad)
        assert riot.snapshot(L, m2.read).incoherent, bad


def test_context_layouts():
    """Registres d'un thread suspendu : ordre ARMv6-M (r8-r11, r4-r7) ou ARMv7-M (r4-r11),
    EXC_RETURN, s16-s31 si le contexte a la FPU, puis le cadre matériel."""
    mem = Mem(0x400)
    top = 0x100
    words = list(range(0x10, 0x19))                  # 8 registres logiciels, puis EXC_RETURN
    for i, v in enumerate(words):
        mem.w(top + 4 * i, v)
    mem.w(top + 32, 0xFFFFFFFD)                      # EXC_RETURN : thread, PSP, sans FPU
    for i in range(8):
        mem.w(top + 36 + 4 * i, 0x100 + i)           # r0 r1 r2 r3 r12 lr pc xpsr
    t = rtos.Task(tcb=0, name="t", state="Blocked", priority=1, base_priority=None, number=1,
                  stack_base=0, stack_end=None, stack_top=top, stack_size=None, stack_used=None,
                  stack_free_min=None, runtime=None)
    m0 = riot.task_registers(riot.RiotLayout(armv6m=True), t, mem.read)
    assert (m0["r8"], m0["r4"], m0["r7"], m0["pc"]) == (0x10, 0x14, 0x17, 0x106)
    assert m0["sp"] == top + 36 + 32
    m3 = riot.task_registers(riot.RiotLayout(armv6m=False), t, mem.read)
    assert (m3["r4"], m3["r11"], m3["xpsr"]) == (0x10, 0x17, 0x107)
    mem.w(top + 32, 0xFFFFFFED)                      # EXC_RETURN avec contexte FPU
    for i in range(8):
        mem.w(top + 36 + 64 + 4 * i, 0x1000 + i)     # xPSR sans le bit 9 (pas de mot d'alignement)
    hw = top + 36 + 64
    for i in range(16):
        mem.w(top + 36 + 4 * i, 0x3F800000 + i)      # s16-s31 (après EXC_RETURN)
        mem.w(hw + 32 + 4 * i, 0x40000000 + i)       # s0-s15 du cadre matériel étendu
    mem.w(hw + 32 + 64, 0x03000000)                  # FPSCR
    fp = riot.task_registers(riot.RiotLayout(armv6m=False), t, mem.read)
    assert fp["pc"] == 0x1006 and fp["sp"] == top + 36 + 64 + 32 + 72
    assert (fp["s16"], fp["s31"], fp["s0"], fp["s15"]) == (0x3F800000, 0x3F80000F, 0x40000000, 0x4000000F)
    assert fp["fpscr"] == 0x03000000 and "s0" not in m3


# ====================================================================== démo sous QEMU
needs_riot = pytest.mark.skipif(not os.path.isfile(os.path.join(RIOTBASE, "Makefile.include")),
                                reason="sources de RIOT absentes : tools/fetch_riot.sh")


@pytest.fixture(scope="session")
def riot_elf():
    subprocess.run(["make", "-s", "-C", RIOT_DIR, "-j8"], check=True, capture_output=True)
    return RIOT_ELF


@pytest.fixture(scope="module")
def riot_session(riot_elf):
    """Démo RIOT arrêtée dans worker_step(), ordonnanceur démarré depuis ~0,3 s."""
    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    s = Session()
    s.connect(riot_elf, QemuTarget(elf=riot_elf, machine="microbit", gdb_port=free_port()))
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
def stopped(riot_session):
    """Session arrêtée (un test précédent a pu la laisser en marche) et disposition."""
    s = riot_session
    if s.state == "running":
        s.halt()
        s.wait_stopped(5)
    return s, rtos.layout_for(s, SymbolTable(RIOT_ELF))


@needs_riot
@needs_qemu
def test_detection_and_threads(stopped):
    s, L = stopped
    assert rtos.detect(SymbolTable(RIOT_ELF)) == "riot" and L.kind == "riot" and L.armv6m
    snap = rtos.snapshot(L, s.read_memory, current_sp=s.task_sp())
    assert snap.incoherent is None and snap.overflows == []
    assert {t.name: t.priority for t in snap.tasks} == EXPECTED
    st = {t.name: (t.state, t.waiting_on) for t in snap.tasks}
    assert st["consumer"] == ("Blocked", "message (réception)")
    assert st["sleeper"] == ("Suspended", "réveil (thread_wakeup)")
    assert st["hog"] == ("Blocked", "hog_lock")
    objs = {o.name: o for o in snap.objects}
    assert objs["hog_lock"].holder == "main" and objs["hog_lock"].waiting_receive == ["hog"]
    assert objs["consumer (file)"].length == 8


@needs_riot
@needs_qemu
def test_stack_marks_match_riot(stopped):
    """Pile jamais utilisée : celle que relève chaque thread (thread_measure_stack_free) avant
    de se bloquer ; le changement de contexte qui suit (cadre d'exception et registres sauvés)
    peut descendre un peu plus bas."""
    s, L = stopped
    snap = rtos.snapshot(L, s.read_memory)
    ref = [int(x) for x in s.evaluate("stack_free").strip("{}").split(",")]
    for t in snap.tasks:
        if t.name == "worker":
            continue                                 # courant : relevé à sa dernière pause
        assert 0 <= ref[t.number] - t.stack_free_min <= 96, (t.name, ref[t.number], t.stack_free_min)
    assert snap.task("hog").stack_percent > 60       # pile volontairement très utilisée


@needs_riot
@needs_qemu
def test_task_contexts_and_current_in_interrupt(stopped):
    s, L = stopped
    snap = rtos.snapshot(L, s.read_memory, current_sp=s.task_sp())
    pc = s.register("pc")
    # fonction d'entrée en bas de la pile, et une fonction du noyau où le thread attend (les
    # noms intermédiaires dépendent de l'inlining : une fonction retirée par --gc-sections garde
    # sa DWARF à l'adresse 0, et gdb la donne parfois pour un code voisin)
    for name, inner in (("consumer", "msg_receive"), ("hog", "mutex_lock_internal"),
                        ("sleeper", "thread_sleep"), ("producer", "ztimer_sleep")):
        _regs, frames = rtos.task_context(s, L, snap.task(name))
        funcs = [f.func for f in frames]
        assert funcs[-1] == name and inner in funcs, (name, funcs)
    assert s.register("pc") == pc                    # registres rendus
    _regs, frames = rtos.task_context(s, L, snap.current)
    assert [f.func for f in frames] == ["worker_step", "worker"]       # sans sched_task_exit
    # arrêt dans PendSV : sp est le MSP, le thread interrompu sur PSP
    bp = s.break_("isr_pendsv")
    s.go()
    s.wait_stopped(5)
    s.delete_break(bp.number)
    assert s.register("sp") != s.task_sp()
    cur = rtos.snapshot(L, s.read_memory, current_sp=s.task_sp()).current
    assert cur is not None and 0 < cur.stack_used <= cur.stack_size


@needs_riot
@needs_qemu
def test_script_api_live_and_task_breakpoint(riot_session, capsys):
    from gdbtrace.core.scripting import ScriptAPI
    s = riot_session
    if s.state == "running":
        s.halt()
        s.wait_stopped(5)
    api = ScriptAPI(s, s.target.live_memory())
    try:
        assert {t.name for t in api.tasks()} == set(EXPECTED)
        assert "*" in capsys.readouterr().out
        assert {o.name for o in api.queues()} >= {"hog_lock", "data_mutex", "consumer (file)"}
        # producer, worker et main appellent ztimer_sleep : arrêt seulement dans producer
        bp = api.break_("ztimer_sleep", task="producer")
        try:
            for _ in range(3):
                s.go()
                s.wait_stopped(5)
                assert s.frame().func == "ztimer_sleep" and api.rtos().current.name == "producer"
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


@needs_riot
@needs_qemu
def test_task_times_from_the_ram_log(riot_elf, tmp_path):
    """Temps des threads par le journal en RAM du crochet sched_cb, horodaté en µs
    (gdbtrace_task_log_hz) : la somme des temps couvre la durée mesurée, celle des horodatages du
    firmware. Pas comparée au temps réel : le timer du nRF51 émulé par QEMU s'emballe (sa valeur
    double d'un coup, jusqu'à 16 s ; constaté avec newlib comme avec picolibc, jamais sur la F072)."""
    from test_task_log import run_demo
    script = """
import time
gdbtrace.go(); time.sleep(0.6); gdbtrace.halt(); gdbtrace.wait()
rows = gdbtrace.task_times(unit="us")
names = {t.name for t in rows}
assert {"worker", "producer", "consumer"} <= names, names
idle = [t for t in rows if t.name == "(inactif)"]   # journalisé à part (sched_arch_idle), plus compté
assert idle and idle[0].tcb == 0 and idle[0].gross > 0, rows   # au thread sortant
assert gdbtrace.trace.task_log.hz == 1000000
span = gdbtrace.trace.tasktrace.span
assert sum(t.gross for t in rows) <= span + 1
# l'anneau, relu à part : {magic, size, head, {ts, tcb}[size]}
a = gdbtrace.s.address_of_expr("gdbtrace_task_log")
word = lambda k: int.from_bytes(gdbtrace.s.read_memory(a + 4 * k, 4), "little")
size, head = word(1), word(2)
kept = [word(3 + 2 * (i % size)) for i in range(max(0, head - size), head)]
print("OK", span, (kept[-1] - kept[0]) & 0xFFFFFFFF)
"""
    r = run_demo(riot_elf, "microbit", script, tmp_path)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout + r.stderr
    assert "journal des tâches en RAM (horloge du firmware, 1 000 000 Hz)" in r.stdout
    span_us, ring_us = (float(x) for x in r.stdout.split("OK", 1)[1].split()[:2])
    assert span_us > 100_000 and abs(span_us - ring_us) <= 1, (span_us, ring_us)


@needs_riot
@needs_qemu
def test_mcp_tools(riot_elf):
    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{os.path.relpath(riot_elf, ROOT)} --machine microbit --os riot")
        c("go", wait=0)                              # tous les threads créés
        time.sleep(0.3)
        c("halt")
        c("break", location="worker_step")
        c("go")
        text = c("rtos")
        assert "*worker" in text and "hog" in text
        assert "hog_lock" in c("queues")
        assert "msg_receive" in c("task", name="consumer")
    finally:
        c.close()


@needs_riot
@needs_qemu
def test_rtos_view(riot_elf, tmp_path):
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
        s.connect(riot_elf, QemuTarget(elf=riot_elf, machine="microbit", gdb_port=free_port()))
        app.attach(s)
        v = app.views.show(RtosView)
        run_to(app, "worker_step")                   # 1er passage : main n'a pas fini de créer
        stops = s.stop_count                         # 2e (un nouvel arrêt) : tous les threads
        s.break_("worker_step", temporary=True)
        app.go()
        assert pump(app, lambda: s.stop_count > stops and s.state == "stopped"
                    and app.current_frame is not None and app.current_frame.func == "worker_step")
        assert v.info.cget("text").startswith("RIOT")
        rows = {v.tasks.item(i, "text"): v.tasks.item(i, "values") for i in v.tasks.get_children()}
        assert set(rows) == set(EXPECTED) and rows["worker"][0] == "Running"
        assert app.task_label.cget("text") == "tâche : worker"
        objs = {v.objects.item(i, "text"): v.objects.item(i, "values") for i in v.objects.get_children()}
        assert objs["hog_lock"][1] == "pris par main"
    finally:
        close_app(app)
