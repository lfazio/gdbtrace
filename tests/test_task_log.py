"""Temps des tâches sans ITM : journal des changements de tâche en RAM (`gdbtrace_task_log`,
examples/freertos/main.c), lu par `TaskLogReader` en marche et à l'arrêt."""
import os
import time

import pytest
from conftest import M0_DIR, needs_qemu

from gdbtrace.trace.tasktrace import TASK_LOG_MAGIC, TaskLogReader, TaskTraceSink

BASE = 0x20000100
SIZE = 8


class Ring:
    """L'anneau du firmware en mémoire factice."""

    def __init__(self):
        self.head = 0
        self.entries = [(0, 0)] * SIZE
        self.magic = TASK_LOG_MAGIC
        self.during_read = None          # écritures du firmware pendant une lecture

    def write(self, ts, tcb):
        self.entries[self.head % SIZE] = (ts & 0xFFFFFFFF, tcb)
        self.head += 1

    def read(self, addr, n):
        if addr != BASE and getattr(self, "during_entries", None):
            pending, self.during_entries = self.during_entries, None
            for ts, tcb in pending:                  # écrasent les plus vieilles, déjà en route
                self.write(ts, tcb)
        if addr == BASE:
            if self.during_read:
                pending, self.during_read = self.during_read, None
                self._snapshot = self._bytes()
                for ts, tcb in pending:
                    self.write(ts, tcb)
                return self._snapshot[:n]
            return self._bytes()[:n]
        data = self._bytes()
        return data[addr - BASE:addr - BASE + n]

    def _bytes(self):
        out = b"".join(v.to_bytes(4, "little") for v in (self.magic, SIZE, self.head))
        return out + b"".join(ts.to_bytes(4, "little") + tcb.to_bytes(4, "little")
                              for ts, tcb in self.entries)


def test_reads_only_new_entries_across_the_ring_edge():
    ring, r = Ring(), TaskLogReader(BASE)
    for i in range(6):
        ring.write(100 * i, 0x2000_0000 + i)
    assert [tcb & 0xFF for _ts, tcb in r.poll(ring.read)] == [0, 1, 2, 3, 4, 5]
    assert r.poll(ring.read) == []
    for i in range(6, 11):                          # franchit la fin de l'anneau
        ring.write(100 * i, 0x2000_0000 + i)
    assert [ts for ts, _tcb in r.poll(ring.read)] == [600, 700, 800, 900, 1000]
    assert r.lost == 0 and r.read_entries == 11


def test_overrun_and_overwrite_during_read_are_lost_not_wrong():
    ring, r = Ring(), TaskLogReader(BASE)
    for i in range(20):                              # 20 écrites, 8 gardées
        ring.write(i, i)
    assert [ts for ts, _ in r.poll(ring.read)] == list(range(12, 20)) and r.lost == 12
    ring.write(20, 20)
    ring.during_read = [(21, 21), (22, 22), (23, 23)]   # le firmware écrit pendant la lecture
    got = [ts for ts, _ in r.poll(ring.read)]
    assert got == [20] and r.lost == 12
    assert [ts for ts, _ in r.poll(ring.read)] == [21, 22, 23]


def test_ring_overwritten_while_read_keeps_entries_aligned():
    """Anneau relu en entier (dépassé entre deux lectures) pendant que le firmware écrit : les
    entrées écrasées sont retirées en tête, **par entrée** (8 octets). Retirées par octet, les
    suivantes glissaient : des TCB faits de moitiés d'horodatage (constaté sur Nucleo-F072RB,
    des milliers de « tâches » et une image de chronologie trop haute pour X)."""
    tcb = lambda i: 0x20001000 + 0x40 * (i % 5)  # noqa: E731
    ring, r = Ring(), TaskLogReader(BASE)
    for i in range(20):
        ring.write(i, tcb(i))
    r.poll(ring.read)
    for i in range(20, 28):                          # l'anneau entier est à relire
        ring.write(i, tcb(i))
    ring.during_entries = [(i, tcb(i)) for i in range(28, 31)]
    got = r.poll(ring.read)
    assert got == [(i, tcb(i)) for i in range(23, 28)], got
    assert r.lost == 12 + 3
    assert r.poll(ring.read) == [(i, tcb(i)) for i in range(28, 31)]


def test_timestamps_unwrapped_and_restart_detected():
    ring, r = Ring(), TaskLogReader(BASE)
    ring.write(0xFFFF_FF00, 1)
    ring.write(0x0000_0100, 2)                       # l'horodatage 32 bits a fait un tour
    assert [ts for ts, _ in r.poll(ring.read)] == [0xFFFF_FF00, 0x1_0000_0100]
    ring.head = 0                                    # cible redémarrée
    ring.write(50, 3)
    assert r.poll(ring.read) == [(50, 3)] and r.restarted
    ring.magic = 0                                   # ordonnanceur pas encore démarré
    assert r.poll(ring.read) == []


def test_journal_left_by_the_previous_run_is_forgotten_after_a_reset():
    """Reset ou programmation : l'anneau en RAM est celui de l'exécution précédente, et ses
    TCB n'en sont plus (RP2350 : la programmation passe l'image par la RAM, des octets du code
    lus comme noms). Rien n'en est rendu ; la nouvelle exécution est vue qu'elle reparte de
    zéro, ou ait déjà dépassé l'ancien compte."""
    ring, r = Ring(), TaskLogReader(BASE)
    for i in range(5):
        ring.write(i, 0x100 + i)
    r.forget(ring.read)
    assert r.poll(ring.read) == [] and not r.restarted          # cible pas encore repartie
    ring.magic = 0                                              # `.bss` remise à zéro
    assert r.poll(ring.read) == []
    ring.magic, ring.head = TASK_LOG_MAGIC, 0
    ring.write(7, 0x200)
    assert r.poll(ring.read) == [(7, 0x200)] and r.restarted and r.lost == 0
    for many in (False, True):                                  # repartie, compte déjà dépassé
        ring, r = Ring(), TaskLogReader(BASE)
        for i in range(5):
            ring.write(i, 0x100 + i)
        r.forget(ring.read)
        ring.head = 0
        n = 6 if not many else SIZE + 3
        for i in range(n):
            ring.write(1000 + i, 0x300 + i)
        got = r.poll(ring.read)
        assert r.restarted and got == [(1000 + i, 0x300 + i) for i in range(max(0, n - SIZE), n)]
        assert r.lost == max(0, n - SIZE)                       # pertes de cette exécution
    ring, r = Ring(), TaskLogReader(BASE)                       # même exécution : la suite
    for i in range(3):
        ring.write(i, 0x100 + i)
    r.forget(ring.read)
    for i in range(3, 3 + SIZE + 1):
        ring.write(i, 0x100 + i)
        assert r.poll(ring.read) == [(i, 0x100 + i)] and not r.restarted, i


def test_reset_or_programming_forgets_the_journal_and_the_names():
    """Le gestionnaire de trace : un arrêt « programmed » ou « reset » rend le journal périmé,
    oublié à la lecture suivante (à l'arrêt, ou à la reprise : resume hook) ; les noms gardés
    par le temps des tâches sont relus après un redémarrage du journal."""
    from gdbtrace.trace.manager import TraceManager
    ring, tm = Ring(), TraceManager()
    tm.task_log = TaskLogReader(BASE)
    for i in range(3):
        ring.write(10 * i, 0x100 + i)
    names = {0x100: "a", 0x101: "b", 0x102: "c"}
    tm.tasktrace.namer = names.get
    assert tm.poll_task_log(ring.read) == 3 and tm.tasktrace.name(0x100) == "a"
    tm.on_target_stopped = lambda: None
    tm._session_event("stopped", {"reason": "programmed"})
    names[0x100] = "\x08K\x1bh"                                # mémoire qui n'est plus un TCB
    assert tm.poll_task_log(ring.read) == 0
    assert list(tm.task_switches) == [] and tm.tasktrace.switches == 0 and not tm.tasktrace.names
    names[0x100] = "a"
    ring.head = 0                                               # le firmware repart
    ring.write(5, 0x100)
    assert tm.poll_task_log(ring.read) == 1 and tm.tasktrace.name(0x100) == "a"

    class Sess:
        read_memory = staticmethod(ring.read)
        add_resume_hook = on_event = staticmethod(lambda fn, first=False: None)
        state, stop_reason = "stopped", {"reason": "programmed"}
    tm.attach_session(Sess())                   # programmée à la connexion : journal périmé
    assert tm._task_log_stale
    tm._task_log_stale = False
    tm._session_event("stopped", {"reason": "reset"})
    tm.on_target_running()                                      # oublié avant la reprise
    assert not tm._task_log_stale and list(tm.task_switches) == []
    ring.head = 0                                               # repart, et dépasse l'ancien
    ring.write(7, 0x101)                                        # compte (1) avant la lecture :
    ring.write(8, 0x102)                                        # la dernière entrée a changé
    assert tm.poll_task_log(ring.read) == 2
    assert list(tm.task_switches) == [(0, 0x101), (1, 0x102)]


def test_sink_from_the_log():
    sink = TaskTraceSink()
    sink.feed([(0, 0xA), (300, 0xB), (400, 0xA), (1000, 0xB)])
    rows = {t.tcb: t for t in sink.rows()}
    assert rows[0xA].gross == 300 + 600 and rows[0xB].gross == 100
    assert sink.timestamps and sink.switches == 4 and sink.exception_cycles == 0


def test_switches_kept_with_their_numbers_even_during_an_swo_capture():
    """Trace par tâche : chaque entrée lue garde son numéro dans le journal (anneau dépassé :
    les plus vieilles manquent, la numérotation reste juste) ; pendant une capture SWO, le
    temps des tâches vient de l'ITM mais la suite des changements est gardée."""
    from gdbtrace.trace.manager import TraceManager
    ring, tm = Ring(), TraceManager()
    tm.task_log = TaskLogReader(BASE)
    for i in range(3):
        ring.write(10 * i, 0x100 + i)
    assert tm.poll_task_log(ring.read) == 3
    assert list(tm.task_switches) == [(0, 0x100), (1, 0x101), (2, 0x102)]
    assert [sl.seq for sl in tm.tasktrace.slices] == [0, 1] and tm.tasktrace._cur.seq == 2
    tm.source = object()                             # capture SWO : l'ITM fait foi
    for i in range(3, 3 + SIZE + 2):                 # anneau dépassé de deux entrées
        ring.write(10 * i, 0x100 + i)
    assert tm.poll_task_log(ring.read) == 0           # rien versé au temps des tâches
    seqs = [q for q, _ in tm.task_switches]
    assert seqs[:3] == [0, 1, 2] and seqs[3] == 5 and seqs[-1] == 3 + SIZE + 1
    assert all(tcb == 0x100 + q for q, tcb in tm.task_switches)
    ring.head = 0                                    # cible redémarrée : la suite repart
    ring.write(0, 0x200)
    tm.poll_task_log(ring.read)
    assert list(tm.task_switches) == [(0, 0x200)]


def test_idle_entries_are_named():
    sink = TaskTraceSink()
    sink.namer = lambda tcb: {0x100: "worker"}.get(tcb)
    sink.feed([(0, 0x100), (50, 0), (80, 0x100)])
    assert {r.name: r.gross for r in sink.rows()} == {"worker": 50, "(inactif)": 30}


def run_demo(elf, machine, script, tmp_path):
    import subprocess
    import sys

    from conftest import ROOT
    path = tmp_path / "s.py"
    path.write_text(script)
    args = [sys.executable, "-m", "gdbtrace", elf, "--batch", "--script", str(path)]
    if machine:
        args[4:4] = ["--machine", machine]
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=120)


SCRIPT = """
import time
gdbtrace.go()
time.sleep(0.4)
live = gdbtrace.task_times()        # en marche : canal live (QMP)
time.sleep(0.4)
gdbtrace.halt(); gdbtrace.wait()
rows = gdbtrace.task_times()        # à l'arrêt : la fin du journal, par gdb
names = {t.name for t in rows}
assert {"worker", "consumer", "producer", "IDLE"} <= names, names
assert gdbtrace.trace.task_log_active and gdbtrace.trace.task_log.read_entries > 50
span = gdbtrace.trace.tasktrace.span
assert sum(t.gross for t in rows) <= span + 1 and sum(t.gross for t in rows) > 0.9 * span
print("OK", len(rows), "tâches")
"""


@needs_qemu
@pytest.mark.parametrize("which", ["m0", "m3"])
def test_task_times_without_itm(which, rtos_elf, m0_elf, tmp_path):
    """Démo FreeRTOS sans capture SWO : le temps des tâches vient du journal en RAM, sur un
    Cortex-M0 (QEMU microbit) comme sur un M3 (mps2-an385)."""
    elf, machine = ((os.path.join(M0_DIR, "freertos.elf"), "microbit") if which == "m0"
                    else (rtos_elf, None))
    r = run_demo(elf, machine, SCRIPT, tmp_path)
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout + r.stderr
    assert "journal des tâches en RAM (SysTick)" in r.stdout


@needs_qemu
def test_task_time_view_from_ram(m0_elf, tmp_path):
    """Vue Temps des tâches sur un Cortex-M0 (QEMU microbit, pas d'ITM) : remplie par le
    journal en RAM, lu en marche puis à l'arrêt."""
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump

    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    from gdbtrace.gui.app import App
    from gdbtrace.views.tasktime import TaskTimeView
    elf = os.path.join(M0_DIR, "freertos.elf")
    a = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(elf, QemuTarget(elf=elf, machine="microbit", gdb_port=free_port()))
        a.attach(s)
        assert a.trace.task_log_active and a.trace.core_name == "Cortex-M0"
        v = a.views.show(TaskTimeView)
        a.go()
        assert pump(a, lambda: a.trace.tasktrace.switches > 20, timeout=10)   # lu en marche
        a.halt()
        assert pump(a, lambda: s.state == "stopped", timeout=10)
        v.render(force=True)
        names = {v.tree.item(i, "text") for i in v.tree.get_children()}
        assert {"worker", "consumer", "IDLE"} <= names, names
        assert "journal en RAM (SysTick)" in v.info.cget("text")
    finally:
        close_app(a)
