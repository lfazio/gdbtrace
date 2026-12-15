"""« OS awareness » RIOT : threads, piles, files de messages, contexte des threads.

Comme pour FreeRTOS (freertos.py) : la disposition de `thread_t` et les adresses du noyau sont
demandées une fois à gdb (DWARF), cible arrêtée ; `snapshot()` lit ensuite par `read(addr, n)`
(gdb à l'arrêt, canal live en marche).

Le noyau de RIOT n'a pas de listes à parcourir : `sched_threads[pid]` pointe sur le `thread_t` de
chaque thread (`pid` vérifié dans chaque bloc), `sched_active_thread` sur celui qui tourne (NULL
quand le cœur dort dans `sched_arch_idle` : RIOT n'a pas de thread idle sur Cortex-M). Le
`thread_t` est placé en haut de la mémoire de pile du thread : la pile utilisable va de
`stack_start` au `thread_t`. Avec DEVELHELP, `thread_create` écrit dans chaque mot de la pile sa
propre adresse (le motif de `thread_measure_stack_free`) ; noms (`CONFIG_THREAD_NAMES`) et
`stack_start` / `stack_size` n'existent qu'avec lui.

Contexte d'un thread suspendu (`cpu/cortexm_common/thread_arch.c`, sous `thread_t.sp`, adresses
croissantes) : ARMv7-M/v8-M Mainline : r4-r11, EXC_RETURN, s16-s31 si le contexte a la FPU, puis
le cadre matériel ; ARMv6-M (M0/M0+/M23) : r8-r11, r4-r7, EXC_RETURN, puis le cadre matériel.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..gdb_backend import GdbError
from .freertos import CM3_SOFT, HW_FRAME, _armv6m, fpu_registers, task_backtrace
from .freertos import context_registers as _cm_context_registers
from .model import Incoherent, KernelObject, Reader, RtosSnapshot, Task, read_cstr, stack_overflow, u

NAME = "riot"
LABEL = "RIOT"
#: la démo (examples/riot) écrit le thread entrant (sched_register_cb) : vue Temps des tâches
TASK_SWITCH_HOOK = True
#: sources du noyau : toute la racine de RIOT (core/, cpu/, sys/ : ztimer, msg…)
KERNEL_SOURCES = (("sched_run", 1),)

MAX_THREADS = 64
MUTEX_LOCKED = 0xFFFFFFFF                 # queue.next d'un mutex pris sans attente
SCAN_CHUNK = 256
#: frame factice de fin de thread : LR initial de chaque thread (gdb la nomme d'après la
#: fonction qui précède, sched_switch)
TASK_EXIT = "sched_task_exit"
M0_SOFT = ["r8", "r9", "r10", "r11", "r4", "r5", "r6", "r7"]

#: thread_status_t → (état affiché, objet attendu)
STATUS = {
    "STATUS_STOPPED": ("Deleted", None),
    "STATUS_ZOMBIE": ("Deleted", None),
    "STATUS_SLEEPING": ("Suspended", "réveil (thread_wakeup)"),
    "STATUS_MUTEX_BLOCKED": ("Blocked", "mutex"),
    "STATUS_RECEIVE_BLOCKED": ("Blocked", "message (réception)"),
    "STATUS_SEND_BLOCKED": ("Blocked", "message (envoi)"),
    "STATUS_REPLY_BLOCKED": ("Blocked", "réponse à un message"),
    "STATUS_FLAG_BLOCKED_ANY": ("Blocked", "drapeaux (un)"),
    "STATUS_FLAG_BLOCKED_ALL": ("Blocked", "drapeaux (tous)"),
    "STATUS_MBOX_BLOCKED": ("Blocked", "mbox"),
    "STATUS_COND_BLOCKED": ("Blocked", "variable de condition"),
    "STATUS_RUNNING": ("Running", None),
    "STATUS_PENDING": ("Ready", None),
}


def detect(symbols) -> bool:
    return (symbols is not None and "sched_threads" in symbols.objects
            and "sched_active_thread" in symbols.objects
            and symbols.function("sched_run") is not None)


@dataclass
class RiotLayout:
    kind: str = NAME
    ptr: int = 4
    # thread_t
    tcb_size: int = 0
    t_sp: int = 0
    t_status: int = 0
    status_size: int = 1
    t_priority: int = 0
    t_pid: int = 0
    pid_size: int = 2
    t_wait_data: int | None = None
    t_rq_entry: int = 0                   # maillon des files d'attente (mutex)
    t_msg_queue: int | None = None        # cib_t
    t_msg_array: int | None = None
    t_stack_start: int | None = None
    t_name: int | None = None
    t_stack_size: int | None = None
    t_tls: int | None = None
    # cib_t
    cib_read: int = 0
    cib_write: int = 4
    cib_mask: int = 8
    msg_size: int = 8
    # mutex_t globaux (gdb : info variables -t ^mutex_t$) : [(nom, adresse)]
    mutexes: list[tuple[str, int]] = field(default_factory=list)
    m_queue: int = 0
    m_owner: int | None = None            # core_mutex_priority_inheritance / core_mutex_debug
    # noyau
    threads: int = 0                      # &sched_threads[0]
    threads_len: int = 0
    num_threads: int | None = None
    active_thread: int = 0
    #: valeur de thread_status_t → nom (STATUS_…)
    status_names: dict[int, str] = field(default_factory=dict)
    armv6m: bool = False
    names: dict[int, str] = field(default_factory=dict, repr=False)

    @classmethod
    def from_session(cls, session, symbols=None) -> "RiotLayout":
        def ev(expr: str) -> int:
            return int(session.evaluate(expr).split()[0], 0)

        def off(typ: str, fld: str) -> int:
            return ev(f"(unsigned long)&(({typ} *)0)->{fld}")

        def opt(fn, *a):
            try:
                return fn(*a)
            except (GdbError, ValueError):
                return None

        L = cls()
        L.ptr = ev("sizeof(void *)")
        L.tcb_size = ev("sizeof(thread_t)")
        L.t_sp = off("thread_t", "sp")
        L.t_status = off("thread_t", "status")
        L.status_size = ev("sizeof(((thread_t *)0)->status)")
        L.t_priority = off("thread_t", "priority")
        L.t_pid = off("thread_t", "pid")
        L.pid_size = ev("sizeof(((thread_t *)0)->pid)")
        L.t_wait_data = opt(off, "thread_t", "wait_data")
        L.t_rq_entry = off("thread_t", "rq_entry")
        L.t_msg_queue = opt(off, "thread_t", "msg_queue")
        L.t_msg_array = opt(off, "thread_t", "msg_array")
        if L.t_msg_queue is not None:
            L.cib_read = off("cib_t", "read_count")
            L.cib_write = off("cib_t", "write_count")
            L.cib_mask = off("cib_t", "mask")
            L.msg_size = opt(ev, "sizeof(msg_t)") or 8
        L.t_stack_start = opt(off, "thread_t", "stack_start")
        L.t_name = opt(off, "thread_t", "name")
        L.t_stack_size = opt(off, "thread_t", "stack_size")
        L.t_tls = opt(off, "thread_t", "tls")
        addr = session.address_of_expr
        L.threads = addr("sched_threads")
        L.threads_len = ev("sizeof(sched_threads) / sizeof(sched_threads[0])")
        L.num_threads = opt(addr, "sched_num_threads")
        L.active_thread = addr("sched_active_thread")
        for name in STATUS:
            value = opt(ev, f"(int){name}")
            if value is not None:
                L.status_names[value] = name
        L.armv6m = _armv6m(session)
        L.m_queue = off("mutex_t", "queue")
        L.m_owner = opt(off, "mutex_t", "owner")
        L.mutexes = _global_mutexes(session)
        return L


_VAR = re.compile(r"^\s*\d+:\s+(?:static\s+)?(?:volatile\s+)?mutex_t\s+(\w+);", re.M)
_FILE = re.compile(r"^File (.+):$", re.M)


def _global_mutexes(session) -> list[tuple[str, int]]:
    """Variables globales et statiques de type mutex_t, d'après gdb, avec leur adresse."""
    try:
        text = session.cli("info variables -t ^mutex_t$")
    except GdbError:
        return []
    out = []
    for block in re.split(r"(?=^File )", text, flags=re.M):
        m = _FILE.search(block)
        base = m.group(1).rsplit("/", 1)[-1] if m else None
        for name in _VAR.findall(block):
            for expr in (name, f"'{base}'::{name}" if base else None):
                if expr is None:
                    continue
                try:
                    out.append((name, session.address_of_expr(expr)))
                    break
                except GdbError:
                    continue
    return out


def layout_from_session(session, symbols=None) -> RiotLayout:
    return RiotLayout.from_session(session, symbols)


def _name(L: RiotLayout, read: Reader, tcb: bytes) -> str:
    if L.t_name is None:
        return f"pid {u(tcb, L.t_pid, L.pid_size)}"
    ptr = u(tcb, L.t_name, L.ptr)
    if not ptr:
        return f"pid {u(tcb, L.t_pid, L.pid_size)}"
    name = L.names.get(ptr)
    if name is None:                      # noms en flash : lus une seule fois
        name = L.names[ptr] = read_cstr(read, ptr)
    return name


def _free_stack(read: Reader, base: int, limit: int) -> int:
    """Octets du fond de la pile encore au motif de DEVELHELP (chaque mot = son adresse)."""
    free = 0
    while free < limit:
        n = min(SCAN_CHUNK, limit - free) & ~3
        if n <= 0:
            break
        chunk = read(base + free, n)
        for i in range(0, n, 4):
            if u(chunk, i) != base + free + i:
                return free + i
        free += n
    return free


def snapshot(L: RiotLayout, read: Reader, prev: RtosSnapshot | None = None,
             current_sp: int | None = None, scan_stacks: bool = True,
             attempts: int = 1) -> RtosSnapshot:
    """État du noyau. `current_sp` : SP réel du thread courant (cible arrêtée). `attempts` > 1 :
    nouvel essai si un bloc lu ne correspond plus à son pid (en marche)."""
    result = None
    for _ in range(max(1, attempts)):
        try:
            return _snapshot(L, read, current_sp, scan_stacks)
        except Incoherent as exc:
            result = RtosSnapshot([], [], 0, None, None, incoherent=str(exc))
    return result


def _snapshot(L: RiotLayout, read: Reader, current_sp, scan_stacks) -> RtosSnapshot:
    # --- phase critique : le tableau des threads, puis chaque thread_t d'un bloc
    active = u(read(L.active_thread, L.ptr), 0, L.ptr)
    table = read(L.threads, L.threads_len * L.ptr)
    blocks: list[tuple[int, int, bytes]] = []
    for pid in range(L.threads_len):
        tcb = u(table, pid * L.ptr, L.ptr)
        if not tcb:
            continue
        if tcb % 4:
            raise Incoherent(f"sched_threads[{pid}] = {tcb:#x} : non aligné")
        blocks.append((pid, tcb, read(tcb, L.tcb_size)))
    if len(blocks) > MAX_THREADS:
        raise Incoherent("trop de threads")
    for pid, tcb, data in blocks:
        if u(data, L.t_pid, L.pid_size) != pid:
            raise Incoherent(f"thread_t {tcb:#x} : pid {u(data, L.t_pid, L.pid_size)} au lieu de {pid}")
    if L.num_threads is not None:
        n = u(read(L.num_threads, 4), 0)
        if n != len(blocks):
            raise Incoherent(f"{n} threads au lieu de {len(blocks)}")
    if not blocks:
        return RtosSnapshot([], [], 0, None, False)
    if active and active not in {t for _, t, _ in blocks}:
        raise Incoherent(f"thread courant {active:#x} inconnu")
    known = {t for _, t, _ in blocks}
    mutexes = []                          # (nom, adresse, file brute, threads en attente)
    for name, addr in L.mutexes:
        raw = read(addr, max(L.m_queue, L.m_owner or 0) + 4)
        node, waiters, seen = u(raw, L.m_queue, L.ptr), [], set()
        if node != MUTEX_LOCKED:
            while node:
                tcb = node - L.t_rq_entry
                if tcb not in known or node in seen or len(waiters) > MAX_THREADS:
                    raise Incoherent(f"mutex {name} : file d'attente invalide")
                seen.add(node)
                waiters.append(tcb)
                node = u(read(node, L.ptr), 0, L.ptr)
        mutexes.append((name, addr, raw, waiters))

    # --- hors phase critique : noms, piles, files de messages
    tasks, objects = [], []
    for pid, tcb, data in blocks:
        status = L.status_names.get(u(data, L.t_status, L.status_size), "")
        state, waiting = STATUS.get(status, (status.removeprefix("STATUS_").lower() or "?", None))
        current = tcb == active
        if current:
            state, waiting = "Running", None
        if status == "STATUS_MUTEX_BLOCKED":
            waiting = next((n for n, _a, _r, w in mutexes if tcb in w),
                           "mutex local (ztimer_sleep…)")
        base = u(data, L.t_stack_start, L.ptr) if L.t_stack_start is not None else 0
        top_limit = (u(data, L.t_tls, L.ptr) if L.t_tls is not None else 0) or tcb
        end = top_limit - 4 if base else None
        size = end + 4 - base if end is not None and end >= base else None
        sp = u(data, L.t_sp, L.ptr)
        if current and current_sp is not None:
            sp = current_sp
        used = end + 4 - sp if size and base <= sp <= end + 4 else None
        free = _free_stack(read, base, size) if scan_stacks and size else None
        t = Task(tcb=tcb, name=_name(L, read, data), state=state,
                 priority=u(data, L.t_priority, 1), base_priority=None, number=pid,
                 stack_base=base, stack_end=end, stack_top=sp, stack_size=size,
                 stack_used=used, stack_free_min=free, runtime=None, waiting_on=waiting,
                 list_name=status, current=current)
        t.stack_overflow = stack_overflow(t, check_sp=not current or current_sp is not None)
        tasks.append(t)
        if L.t_msg_queue is not None:
            q = L.t_msg_queue
            mask = u(data, q + L.cib_mask)
            array = u(data, L.t_msg_array, L.ptr) if L.t_msg_array is not None else 1
            if array and mask != 0xFFFFFFFF:   # msg_init_queue : taille mask + 1 (cib_init(…, 0) sinon)
                count = (u(data, q + L.cib_write) - u(data, q + L.cib_read)) & 0xFFFFFFFF
                obj = KernelObject(tcb, f"{t.name} (file)", "file de messages", count=count,
                                   length=mask + 1, item_size=L.msg_size)
                if status == "STATUS_RECEIVE_BLOCKED":       # son propriétaire l'attend
                    obj.waiting_receive = [t.name]
                objects.append(obj)
    names = {t.tcb: t.name for t in tasks}
    by_pid = {t.number: t.name for t in tasks}
    for name, addr, raw, waiters in mutexes:
        q = u(raw, L.m_queue, L.ptr)
        obj = KernelObject(addr, name, "mutex", count=0 if q else 1, length=1, item_size=0)
        if q and L.m_owner is not None:
            obj.holder = by_pid.get(u(raw, L.m_owner, L.pid_size), "détenteur inconnu")
        elif q:
            obj.holder = "pris"
        obj.waiting_receive = [names[t] for t in waiters]
        objects.append(obj)
    ordered = sorted(tasks, key=lambda t: (t.priority, t.number or 0))   # 0 : la plus haute
    return RtosSnapshot(ordered, objects, active, None, True)


# ====================================================================== tâche courante, noms
class CurrentTaskReader:
    """Nom du thread courant (`sched_active_thread`), pour le profilage par tâche ; None quand
    le cœur dort (sched_arch_idle)."""

    def __init__(self, layout: RiotLayout):
        self.L = layout
        self.names: dict[int, str] = {}

    def __call__(self, read: Reader) -> str | None:
        L = self.L
        tcb = u(read(L.active_thread, L.ptr), 0, L.ptr)
        if not tcb:
            return None
        name = self.names.get(tcb)
        if name is None:
            name = self.names[tcb] = _name(L, read, read(tcb, L.tcb_size))
        return name


def current_task_reader(layout: RiotLayout) -> CurrentTaskReader:
    return CurrentTaskReader(layout)


def namer(layout: RiotLayout, read: Reader):
    def name_of(tcb: int) -> str | None:
        return _name(layout, read, read(tcb, layout.tcb_size)) or None
    return name_of


def current_expr(layout: RiotLayout) -> str:
    return "sched_active_thread"


# ====================================================================== contexte des threads
def task_registers(L: RiotLayout, task: Task, read: Reader) -> dict[str, int]:
    """Registres sauvés sous `thread_t.sp` d'un thread **non courant**."""
    top = task.stack_top
    soft = read(top, 9 * 4)
    order = M0_SOFT if L.armv6m else CM3_SOFT
    regs = {n: u(soft, i * 4) for i, n in enumerate(order)}
    exc_return = u(soft, 32)
    fp_ctx = not L.armv6m and not exc_return & 0x10       # contexte FPU : s16-s31 sauvés
    pos = top + 36 + (16 * 4 if fp_ctx else 0)
    hw = read(pos, 8 * 4)
    regs.update({n: u(hw, i * 4) for i, n in enumerate(HW_FRAME)})
    if fp_ctx:                             # s16-s31 sous r4-r11 et EXC_RETURN
        regs.update(fpu_registers(read, top + 36, pos))
    sp = pos + 32 + (18 * 4 if fp_ctx else 0)
    if regs["xpsr"] & (1 << 9):            # alignement 8 octets ajouté par le matériel
        sp += 4
    regs["sp"] = sp
    return regs


def drop_exit_frames(session, frames: list) -> list:
    """Retire la frame factice de fin de thread (adresse de retour = sched_task_exit)."""
    try:
        exit_pc = session.address_of_expr(TASK_EXIT) & ~1
    except Exception:  # noqa: BLE001 - symbole absent
        exit_pc = None
    while frames and (frames[-1].pc == 0 or (exit_pc is not None and frames[-1].pc == exit_pc)):
        frames.pop()
    return frames


def context_registers(layout: RiotLayout | None) -> list[str]:
    return _cm_context_registers(None)


def task_context(session, layout: RiotLayout, task: Task) -> tuple[dict[str, int], list]:
    """(registres, frames) d'un thread, cible arrêtée : le thread courant par les registres du
    cœur ; avec OpenOCD `--rtos`, par son thread gdb ; sinon relu sur sa pile."""
    if task.current:
        return dict(session.registers()), drop_exit_frames(session, session.backtrace())
    thread = session.thread_for(task.name)
    if thread is not None:
        return session.thread_context(thread)
    regs = task_registers(layout, task, session.read_memory)
    return regs, task_backtrace(session, regs, drop=drop_exit_frames)
