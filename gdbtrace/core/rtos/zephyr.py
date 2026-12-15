"""« OS awareness » Zephyr : threads, piles, objets du noyau, contexte des threads.

Comme pour FreeRTOS (freertos.py) : la disposition de `struct k_thread` et de `_kernel` est
demandée une fois à gdb (DWARF), cible arrêtée ; `snapshot()` lit ensuite par `read(addr, n)`.

Il faut CONFIG_THREAD_MONITOR : `_kernel.threads` chaîne tous les threads par `next_thread` ;
sans lui, la liste est indisponible (dit). `_kernel.cpus[0].current` est le thread courant (le
thread idle quand le cœur dort). Noms par CONFIG_THREAD_NAME, bornes des piles par
CONFIG_THREAD_STACK_INFO (`stack_info.start` / `size`), piles remplies de 0xAA par
CONFIG_INIT_STACKS (marque de pile). États : bits de `base.thread_state` (kernel_structs.h) ;
un thread en attente désigne la file d'attente de l'objet (`base.pended_on`). Objets définis
statiquement (K_SEM_DEFINE, K_MUTEX_DEFINE, K_MSGQ_DEFINE) : sections itérables
(`_k_sem_list_start` … `_end`), nommés d'après leur symbole.

Contexte d'un thread suspendu (Cortex-M) : r4-r11 et psp dans `callee_saved` (v1..v8, psp), le
cadre matériel sur sa pile à psp (étendu si le thread utilisait la FPU : EXC_RETURN bit 4 à 0,
`arch.mode_exc_return`) ; s16-s31 alors rangés dans `arch.preempt_float` (CONFIG_FPU_SHARING,
swap_helper.S).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..gdb_backend import GdbError
from .freertos import CM3_SOFT, HW_FRAME, fpu_registers, task_backtrace
from .freertos import context_registers as _cm_context_registers
from .model import Incoherent, KernelObject, Reader, RtosSnapshot, Task, stack_overflow, u

NAME = "zephyr"
LABEL = "Zephyr"
#: la démo (examples/zephyr) écrit le thread entrant (CONFIG_TRACING_USER)
TASK_SWITCH_HOOK = True
#: sources du noyau : la racine de Zephyr (kernel/, arch/, lib/…)
KERNEL_SOURCES = (("z_thread_entry", 2),)

MAX_THREADS = 256
FILL_BYTE = 0xAA                          # CONFIG_INIT_STACKS
SCAN_CHUNK = 256
# base.thread_state (kernel_structs.h)
DUMMY, PENDING, SLEEPING, DEAD, SUSPENDED, ABORTING, SUSPENDING, QUEUED = (1 << i for i in range(8))

#: sortes d'objets définis statiquement : (sorte, type C, libellé, champs)
OBJECT_KINDS = [
    ("sem", "struct k_sem", "sémaphore", ["wait_q", "count", "limit"]),
    ("mutex", "struct k_mutex", "mutex", ["wait_q", "owner", "lock_count"]),
    ("msgq", "struct k_msgq", "file de messages", ["wait_q", "msg_size", "max_msgs", "used_msgs"]),
]


def detect(symbols) -> bool:
    return (symbols is not None and "_kernel" in symbols.objects
            and symbols.function("z_thread_entry") is not None)


@dataclass
class ObjectSection:
    kind: str
    label: str
    start: int
    end: int
    size: int
    fields: dict[str, int] = field(default_factory=dict)


@dataclass
class ZephyrLayout:
    kind: str = NAME
    ptr: int = 4
    tcb_size: int = 0
    # struct k_thread
    t_state: int = 0
    t_prio: int = 0
    t_pended_on: int = 0
    t_name: int | None = None
    name_len: int = 0
    t_stack_start: int | None = None
    t_stack_size: int | None = None
    t_next: int | None = None             # next_thread (CONFIG_THREAD_MONITOR)
    t_callee: int = 0                     # callee_saved.v1
    t_psp: int = 0                        # callee_saved.psp
    t_exc_return: int | None = None       # arch.mode_exc_return (FPU)
    t_preempt_float: int | None = None    # arch.preempt_float : s16-s31 (CONFIG_FPU_SHARING)
    # _kernel
    threads: int | None = None            # &_kernel.threads
    current: int = 0                      # &_kernel.cpus[0].current
    tick: int | None = None               # curr_tick (kernel/timeout.c)
    tick_size: int = 8
    sections: list[ObjectSection] = field(default_factory=list)
    objects_by_addr: dict[int, str] = field(default_factory=dict, repr=False)

    @classmethod
    def from_session(cls, session, symbols=None) -> "ZephyrLayout":
        def ev(expr: str) -> int:
            return int(session.evaluate(expr).split()[0], 0)

        def off(typ: str, fld: str) -> int:
            return ev(f"(unsigned long)&(({typ} *)0)->{fld}")

        def opt(fn, *a):
            try:
                return fn(*a)
            except (GdbError, ValueError):
                return None

        T = "struct k_thread"
        L = cls()
        L.ptr = ev("sizeof(void *)")
        L.tcb_size = ev(f"sizeof({T})")
        L.t_state = off(T, "base.thread_state")
        L.t_prio = off(T, "base.prio")
        L.t_pended_on = off(T, "base.pended_on")
        L.t_name = opt(off, T, "name")
        if L.t_name is not None:
            L.name_len = ev(f"sizeof((({T} *)0)->name)")
        L.t_stack_start = opt(off, T, "stack_info.start")
        L.t_stack_size = opt(off, T, "stack_info.size")
        L.t_next = opt(off, T, "next_thread")
        L.t_callee = off(T, "callee_saved.v1")
        L.t_psp = off(T, "callee_saved.psp")
        L.t_exc_return = opt(off, T, "arch.mode_exc_return")
        L.t_preempt_float = opt(off, T, "arch.preempt_float")
        addr = session.address_of_expr
        L.threads = opt(addr, "_kernel.threads")
        L.current = addr("_kernel.cpus[0].current")
        L.tick = opt(addr, "curr_tick")
        if L.tick is not None:
            L.tick_size = opt(ev, "sizeof(curr_tick)") or 8
        for kind, typ, label, fields in OBJECT_KINDS:
            start = opt(addr, f"_k_{kind}_list_start")
            end = opt(addr, f"_k_{kind}_list_end")
            size = opt(ev, f"sizeof({typ})")
            if start is None or end is None or not size:
                continue
            sec = ObjectSection(kind, label, start, end, size)
            for name in fields:
                sec.fields[name] = off(typ, name)
            L.sections.append(sec)
        if symbols is not None:
            L.objects_by_addr = {a: n for n, (a, _size) in symbols.objects.items()}
        return L


def layout_from_session(session, symbols=None) -> ZephyrLayout:
    return ZephyrLayout.from_session(session, symbols)


def _name(L: ZephyrLayout, tcb_addr: int, tcb: bytes) -> str:
    if L.t_name is not None:
        name = tcb[L.t_name:L.t_name + L.name_len].split(b"\0", 1)[0].decode("latin-1")
        if name:
            return name
    return f"{tcb_addr:#x}"


def _free_stack(read: Reader, base: int, limit: int) -> int:
    """Octets encore à 0xAA au fond de la pile (croissance vers le bas)."""
    free = 0
    while free < limit:
        n = min(SCAN_CHUNK, limit - free)
        for b in read(base + free, n):
            if b != FILL_BYTE:
                return free
            free += 1
    return free


def snapshot(L: ZephyrLayout, read: Reader, prev: RtosSnapshot | None = None,
             current_sp: int | None = None, scan_stacks: bool = True,
             attempts: int = 1) -> RtosSnapshot:
    if L.threads is None or L.t_next is None:
        return RtosSnapshot([], [], 0, None, None,
                            incoherent="CONFIG_THREAD_MONITOR absent : liste des threads indisponible")
    result = None
    for _ in range(max(1, attempts)):
        try:
            return _snapshot(L, read, current_sp, scan_stacks)
        except Incoherent as exc:
            result = RtosSnapshot([], [], 0, None, None, incoherent=str(exc))
    return result


def _state(state: int) -> tuple[str, str | None]:
    if state & (DEAD | ABORTING):
        return "Deleted", None
    if state & (SUSPENDED | SUSPENDING):
        return "Suspended", None
    if state & PENDING:
        return "Blocked", "file d'attente"
    if state & SLEEPING:
        return "Blocked", "délai (k_sleep)"
    if state & DUMMY:
        return "Dummy", None
    return "Ready", None


def _snapshot(L: ZephyrLayout, read: Reader, current_sp, scan_stacks) -> RtosSnapshot:
    # --- phase critique : la liste des threads, chaque k_thread lu d'un bloc, puis les objets
    current = u(read(L.current, L.ptr), 0, L.ptr)
    node = u(read(L.threads, L.ptr), 0, L.ptr)
    threads, seen = [], set()
    while node:
        if node % 4 or node in seen or len(threads) >= MAX_THREADS:
            raise Incoherent("liste des threads : chaînage invalide")
        seen.add(node)
        tcb = read(node, L.tcb_size)
        threads.append((node, tcb))
        node = u(tcb, L.t_next, L.ptr)
    if current and current not in seen:
        raise Incoherent(f"thread courant {current:#x} hors de la liste")
    raw_objects = []
    for sec in L.sections:
        n = (sec.end - sec.start) // sec.size if sec.end > sec.start else 0
        if n:
            data = read(sec.start, n * sec.size)
            raw_objects += [(sec, sec.start + i * sec.size, data[i * sec.size:(i + 1) * sec.size])
                            for i in range(n)]
    if not threads:
        return RtosSnapshot([], [], 0, None, False)

    # --- hors phase critique : noms, piles, objets attendus
    tick = u(read(L.tick, L.tick_size), 0, L.tick_size) if L.tick is not None else None
    queues = {addr + sec.fields["wait_q"]: L.objects_by_addr.get(addr, f"{sec.label} {addr:#x}")
              for sec, addr, _raw in raw_objects}
    names = {a: _name(L, a, t) for a, t in threads}
    tasks, waiters = [], {}
    for addr, tcb in threads:
        state_bits = u(tcb, L.t_state, 1)
        state, waiting = _state(state_bits)
        is_current = addr == current
        if is_current:
            state, waiting = "Running", None
        pended = u(tcb, L.t_pended_on, L.ptr)
        if state_bits & PENDING and pended:
            waiting = queues.get(pended, f"file d'attente {pended:#x}")
            waiters.setdefault(pended, []).append(names[addr])
        base = u(tcb, L.t_stack_start, L.ptr) if L.t_stack_start is not None else 0
        size = u(tcb, L.t_stack_size, L.ptr) if L.t_stack_size is not None else 0
        end = base + size - 4 if base and size else None
        psp = u(tcb, L.t_psp, L.ptr)
        sp = current_sp if is_current and current_sp is not None else psp
        used = end + 4 - sp if end is not None and base <= sp <= end + 4 else None
        free = _free_stack(read, base, size) if scan_stacks and base and size else None
        prio = u(tcb, L.t_prio, 1)
        t = Task(tcb=addr, name=names[addr], state=state, priority=prio - 256 if prio > 127 else prio,
                 base_priority=None, number=None, stack_base=base, stack_end=end, stack_top=sp,
                 stack_size=size or None, stack_used=used, stack_free_min=free, runtime=None,
                 waiting_on=waiting, list_name=f"{state_bits:#04x}", current=is_current)
        t.stack_overflow = stack_overflow(t, check_sp=not is_current or current_sp is not None)
        tasks.append(t)

    objects = []
    for sec, addr, raw in raw_objects:
        f = sec.fields
        name = L.objects_by_addr.get(addr, f"{sec.label} {addr:#x}")
        waiting = waiters.get(addr + f["wait_q"], [])
        if sec.kind == "sem":
            o = KernelObject(addr, name, sec.label, u(raw, f["count"]), u(raw, f["limit"]), 0,
                             waiting_receive=waiting)
        elif sec.kind == "mutex":
            owner = u(raw, f["owner"], L.ptr)
            o = KernelObject(addr, name, sec.label, u(raw, f["lock_count"]), 1, 0,
                             holder=names.get(owner, f"{owner:#x}") if owner else None,
                             waiting_receive=waiting)
        else:
            used, cap = u(raw, f["used_msgs"]), u(raw, f["max_msgs"])
            o = KernelObject(addr, name, sec.label, used, cap, u(raw, f["msg_size"]))
            if used >= cap:
                o.waiting_send = waiting
            else:
                o.waiting_receive = waiting
        objects.append(o)
    ordered = sorted(tasks, key=lambda t: (t.priority, t.name))   # 0 : plus haute que 15
    return RtosSnapshot(ordered, objects, current, tick, True)


# ====================================================================== tâche courante, noms
class CurrentTaskReader:
    """Nom du thread courant (`_kernel.cpus[0].current`), pour le profilage par tâche."""

    def __init__(self, layout: ZephyrLayout):
        self.L = layout
        self.names: dict[int, str] = {}

    def __call__(self, read: Reader) -> str | None:
        L = self.L
        tcb = u(read(L.current, L.ptr), 0, L.ptr)
        if not tcb:
            return None
        name = self.names.get(tcb)
        if name is None:
            name = self.names[tcb] = _name(L, tcb, read(tcb, L.tcb_size))
        return name


def current_task_reader(layout: ZephyrLayout) -> CurrentTaskReader:
    return CurrentTaskReader(layout)


def namer(layout: ZephyrLayout, read: Reader):
    def name_of(tcb: int) -> str | None:
        return _name(layout, tcb, read(tcb, layout.tcb_size)) or None
    return name_of


def current_expr(layout: ZephyrLayout) -> str:
    return "_kernel.cpus[0].current"


# ====================================================================== contexte des threads
def task_registers(L: ZephyrLayout, task: Task, read: Reader) -> dict[str, int]:
    """Registres d'un thread **non courant** : r4-r11 et psp dans son k_thread, cadre
    matériel à psp."""
    tcb = read(task.tcb, L.tcb_size)
    regs = {n: u(tcb, L.t_callee + 4 * i) for i, n in enumerate(CM3_SOFT)}
    psp = u(tcb, L.t_psp)
    hw = read(psp, 8 * 4)
    regs.update({n: u(hw, i * 4) for i, n in enumerate(HW_FRAME)})
    fp_ctx = L.t_exc_return is not None and not tcb[L.t_exc_return] & 0x10
    if fp_ctx:                                        # s16-s31 dans arch.preempt_float
        s16 = task.tcb + L.t_preempt_float if L.t_preempt_float is not None else None
        regs.update(fpu_registers(read, s16, psp))
    sp = psp + 32 + (18 * 4 if fp_ctx else 0)
    if regs["xpsr"] & (1 << 9):                       # alignement 8 octets ajouté par le matériel
        sp += 4
    regs["sp"] = sp
    return regs


def drop_exit_frames(session, frames: list) -> list:
    """Rien sous `z_thread_entry` (point d'entrée de tout thread)."""
    while len(frames) > 1 and frames[-2].func == "z_thread_entry":
        frames.pop()
    while frames and frames[-1].pc == 0:
        frames.pop()
    return frames


def context_registers(layout: ZephyrLayout | None) -> list[str]:
    return _cm_context_registers(None)


def task_context(session, layout: ZephyrLayout, task: Task) -> tuple[dict[str, int], list]:
    """(registres, frames) d'un thread, cible arrêtée : le courant par les registres du cœur ;
    avec OpenOCD `--rtos`, par son thread gdb ; sinon relu dans son k_thread et sur sa pile."""
    if task.current:
        return dict(session.registers()), drop_exit_frames(session, session.backtrace())
    thread = session.thread_for(task.name)
    if thread is not None:
        return session.thread_context(thread)
    regs = task_registers(layout, task, session.read_memory)
    return regs, task_backtrace(session, regs, drop=drop_exit_frames)
