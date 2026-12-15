"""« OS awareness » ThreadX (Eclipse ThreadX) : threads, piles, objets du noyau, contexte.

Comme pour FreeRTOS (freertos.py) : la disposition des structures (TX_THREAD, TX_QUEUE…) est
demandée une fois à gdb (DWARF), cible arrêtée ; `snapshot()` lit ensuite par `read(addr, n)`.

ThreadX tient la liste circulaire de tous les threads créés (`_tx_thread_created_ptr`,
`_tx_thread_created_count`, chaînage `tx_thread_created_next`), et une liste par sorte d'objet
(`_tx_queue_created_ptr`…) ; chaque bloc porte un identifiant (`tx_thread_id` = « THRD »…),
contrôlé. Le thread qui attend désigne l'objet attendu (`tx_thread_suspend_control_block`).
`_tx_thread_current_ptr` est NULL quand le cœur attend dans l'ordonnanceur (pas de thread idle).
Piles remplies de 0xEF à la création (sauf TX_DISABLE_STACK_FILLING) : marque de pile.

Contexte d'un thread suspendu (port cortex_m3/gnu, `tx_thread_schedule.S`), sous
`tx_thread_stack_ptr`, adresses croissantes : EXC_RETURN, s16-s31 si le contexte a la FPU
(EXC_RETURN bit 4 à 0), r4-r11, puis le cadre matériel.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..gdb_backend import GdbError
from .freertos import CM3_SOFT, HW_FRAME, fpu_registers, task_backtrace
from .freertos import context_registers as _cm_context_registers
from .model import Incoherent, KernelObject, Reader, RtosSnapshot, Task, read_cstr, stack_overflow, u

NAME = "threadx"
LABEL = "ThreadX"
#: la démo (examples/threadx) écrit le thread entrant (_tx_execution_thread_enter)
TASK_SWITCH_HOOK = True
#: sources du noyau : la racine de ThreadX (common/src, ports/…)
KERNEL_SOURCES = (("_tx_thread_system_suspend", 2),)

MAX_THREADS = 256
MAX_OBJECTS = 256
FILL_BYTE = 0xEF                          # TX_STACK_FILL
SCAN_CHUNK = 256
THREAD_ID = 0x54485244                    # « THRD »

#: tx_thread_state (tx_api.h) → (état affiché, sorte d'objet attendu)
STATES = {0: ("Ready", None), 1: ("Deleted", None), 2: ("Deleted", None),
          3: ("Suspended", None), 4: ("Blocked", "délai (tx_thread_sleep)"),
          5: ("Blocked", "queue"), 6: ("Blocked", "sémaphore"), 7: ("Blocked", "drapeaux"),
          8: ("Blocked", "pool de blocs"), 9: ("Blocked", "pool d'octets"),
          10: ("Blocked", "pilote d'E/S"), 11: ("Blocked", "fichier"), 12: ("Blocked", "TCP/IP"),
          13: ("Blocked", "mutex"), 14: ("Blocked", "changement de priorité")}
SUSPENDED_ON_OBJECT = {5, 6, 7, 8, 9, 13}

#: sortes d'objets : (type C, liste créée, compte créé, identifiant, sorte affichée)
OBJECT_KINDS = [
    ("TX_QUEUE", "queue", 0x51554555, "queue"),
    ("TX_SEMAPHORE", "semaphore", 0x53454D41, "sémaphore"),
    ("TX_MUTEX", "mutex", 0x4D555445, "mutex"),
    ("TX_EVENT_FLAGS_GROUP", "event_flags", 0x4456444E, "drapeaux"),
    ("TX_BYTE_POOL", "byte_pool", 0x42595445, "pool d'octets"),
    ("TX_BLOCK_POOL", "block_pool", 0x424C4F43, "pool de blocs"),
]
#: champs lus pour chaque sorte (préfixe tx_<sorte>_, tx_event_flags_group_ pour les drapeaux) :
#: ce qui fait le « remplissage »
OBJECT_FIELDS = {
    "queue": ["id", "name", "enqueued", "capacity", "message_size", "created_next"],
    "semaphore": ["id", "name", "count", "created_next"],
    "mutex": ["id", "name", "ownership_count", "owner", "created_next"],
    "event_flags": ["id", "name", "current", "created_next"],
    "byte_pool": ["id", "name", "available", "size", "created_next"],
    "block_pool": ["id", "name", "available", "total", "block_size", "created_next"],
}
FIELD_PREFIX = {"event_flags": "tx_event_flags_group_"}


def detect(symbols) -> bool:
    return (symbols is not None and "_tx_thread_created_ptr" in symbols.objects
            and "_tx_thread_current_ptr" in symbols.objects)


@dataclass
class ObjectList:
    kind: str                             # queue, semaphore…
    label: str
    ident: int
    size: int
    head: int                             # &_tx_<sorte>_created_ptr
    count: int                            # &_tx_<sorte>_created_count
    fields: dict[str, int] = field(default_factory=dict)


@dataclass
class ThreadXLayout:
    kind: str = NAME
    ptr: int = 4
    # TX_THREAD
    tcb_size: int = 0
    t_id: int = 0
    t_stack_ptr: int = 0
    t_stack_start: int = 0
    t_stack_end: int = 0
    t_name: int = 0
    t_priority: int = 0
    t_user_priority: int | None = None
    t_state: int = 0
    t_suspend_block: int = 0
    t_created_next: int = 0
    t_run_count: int | None = None
    t_highest: int | None = None          # tx_thread_stack_highest_ptr (TX_ENABLE_STACK_CHECKING)
    # noyau
    created_ptr: int = 0
    created_count: int = 0
    current_ptr: int = 0
    clock: int | None = None              # _tx_timer_system_clock
    objects: list[ObjectList] = field(default_factory=list)
    names: dict[int, str] = field(default_factory=dict, repr=False)

    @classmethod
    def from_session(cls, session, symbols=None) -> "ThreadXLayout":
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
        L.tcb_size = ev("sizeof(TX_THREAD)")
        for attr, fld in (("t_id", "id"), ("t_stack_ptr", "stack_ptr"), ("t_stack_start", "stack_start"),
                          ("t_stack_end", "stack_end"), ("t_name", "name"), ("t_priority", "priority"),
                          ("t_state", "state"), ("t_suspend_block", "suspend_control_block"),
                          ("t_created_next", "created_next")):
            setattr(L, attr, off("TX_THREAD", f"tx_thread_{fld}"))
        L.t_user_priority = opt(off, "TX_THREAD", "tx_thread_user_priority")
        L.t_run_count = opt(off, "TX_THREAD", "tx_thread_run_count")
        L.t_highest = opt(off, "TX_THREAD", "tx_thread_stack_highest_ptr")
        addr = session.address_of_expr
        L.created_ptr = addr("_tx_thread_created_ptr")
        L.created_count = addr("_tx_thread_created_count")
        L.current_ptr = addr("_tx_thread_current_ptr")
        L.clock = opt(addr, "_tx_timer_system_clock")
        for typ, kind, ident, label in OBJECT_KINDS:
            head = opt(addr, f"_tx_{kind}_created_ptr")
            count = opt(addr, f"_tx_{kind}_created_count")
            size = opt(ev, f"sizeof({typ})")
            if head is None or count is None or not size:
                continue                  # objets de cette sorte jamais liés (--gc-sections)
            ol = ObjectList(kind, label, ident, size, head, count)
            prefix = FIELD_PREFIX.get(kind, f"tx_{kind}_")
            for name in OBJECT_FIELDS[kind]:
                ol.fields[name] = off(typ, prefix + name)
            L.objects.append(ol)
        return L


def layout_from_session(session, symbols=None) -> ThreadXLayout:
    return ThreadXLayout.from_session(session, symbols)


def _cstr(L: ThreadXLayout, read: Reader, ptr: int) -> str:
    if not ptr:
        return ""
    name = L.names.get(ptr)
    if name is None:                      # noms en flash : lus une seule fois
        name = L.names[ptr] = read_cstr(read, ptr)
    return name


def _walk(read: Reader, head_addr: int, count_addr: int, size: int, next_off: int, id_off: int,
          ident: int, what: str, limit: int) -> list[tuple[int, bytes]]:
    """Liste circulaire de blocs créés : [(adresse, bloc)] ; identifiant et nombre contrôlés."""
    first = u(read(head_addr, 4), 0)
    count = u(read(count_addr, 4), 0)
    if count > limit:
        raise Incoherent(f"{what} : {count} créés")
    out, node, seen = [], first, set()
    for _ in range(count):
        if not node or node % 4 or node in seen:
            raise Incoherent(f"{what} : chaînage invalide")
        seen.add(node)
        block = read(node, size)
        if u(block, id_off) != ident:
            raise Incoherent(f"{what} {node:#x} : identifiant {u(block, id_off):#x}")
        out.append((node, block))
        node = u(block, next_off)
    if count and node != first:
        raise Incoherent(f"{what} : liste non refermée")
    return out


def _free_stack(read: Reader, base: int, limit: int) -> int:
    """Octets encore à 0xEF au fond de la pile (croissance vers le bas)."""
    free = 0
    while free < limit:
        n = min(SCAN_CHUNK, limit - free)
        for b in read(base + free, n):
            if b != FILL_BYTE:
                return free
            free += 1
    return free


def snapshot(L: ThreadXLayout, read: Reader, prev: RtosSnapshot | None = None,
             current_sp: int | None = None, scan_stacks: bool = True,
             attempts: int = 1) -> RtosSnapshot:
    result = None
    for _ in range(max(1, attempts)):
        try:
            return _snapshot(L, read, current_sp, scan_stacks)
        except Incoherent as exc:
            result = RtosSnapshot([], [], 0, None, None, incoherent=str(exc))
    return result


def _snapshot(L: ThreadXLayout, read: Reader, current_sp, scan_stacks) -> RtosSnapshot:
    # --- phase critique : listes des threads et des objets, blocs lus d'un coup
    current = u(read(L.current_ptr, L.ptr), 0, L.ptr)
    threads = _walk(read, L.created_ptr, L.created_count, L.tcb_size, L.t_created_next, L.t_id,
                    THREAD_ID, "threads", MAX_THREADS)
    if current and current not in {a for a, _ in threads}:
        raise Incoherent(f"thread courant {current:#x} inconnu")
    raw_objects = []
    for ol in L.objects:
        f = ol.fields
        raw_objects.append((ol, _walk(read, ol.head, ol.count, ol.size, f["created_next"], f["id"],
                                      ol.ident, ol.label, MAX_OBJECTS)))
    if not threads:
        return RtosSnapshot([], [], 0, None, False)

    # --- hors phase critique : noms, piles, objets attendus
    tick = u(read(L.clock, 4), 0) if L.clock else None
    names_of: dict[int, str] = {}
    obj_names: dict[int, str] = {}
    for ol, blocks in raw_objects:
        for addr, block in blocks:
            obj_names[addr] = _cstr(L, read, u(block, ol.fields["name"]))
    tasks = []
    for addr, tcb in threads:
        name = _cstr(L, read, u(tcb, L.t_name)) or f"{addr:#x}"
        names_of[addr] = name
        state_no = u(tcb, L.t_state)
        state, waiting = STATES.get(state_no, (f"état {state_no}", None))
        is_current = addr == current
        if is_current:
            state, waiting = "Running", None
        block = u(tcb, L.t_suspend_block)
        if state_no in SUSPENDED_ON_OBJECT and block in obj_names:
            waiting = obj_names[block]
        base = u(tcb, L.t_stack_start)
        end = (u(tcb, L.t_stack_end) + 1) - 4             # tx_thread_stack_end : dernier octet
        size = end + 4 - base if end >= base else None
        sp = current_sp if is_current and current_sp is not None else u(tcb, L.t_stack_ptr)
        used = end + 4 - sp if size and base <= sp <= end + 4 else None
        free = _free_stack(read, base, size) if scan_stacks and size else None
        t = Task(tcb=addr, name=name, state=state, priority=u(tcb, L.t_priority),
                 base_priority=u(tcb, L.t_user_priority) if L.t_user_priority is not None else None,
                 number=None, stack_base=base, stack_end=end, stack_top=sp, stack_size=size,
                 stack_used=used, stack_free_min=free, runtime=None, waiting_on=waiting,
                 list_name=str(state_no), current=is_current)
        t.stack_overflow = stack_overflow(t, check_sp=not is_current or current_sp is not None)
        tasks.append(t)

    objects = []
    waiters: dict[int, list[str]] = {}
    for addr, tcb in threads:
        if u(tcb, L.t_state) in SUSPENDED_ON_OBJECT:
            waiters.setdefault(u(tcb, L.t_suspend_block), []).append(names_of[addr])
    for ol, blocks in raw_objects:
        f = ol.fields
        for addr, block in blocks:
            name = obj_names[addr]
            waiting = waiters.get(addr, [])
            if ol.kind == "queue":
                enq, cap = u(block, f["enqueued"]), u(block, f["capacity"])
                o = KernelObject(addr, name, ol.label, enq, cap, 4 * u(block, f["message_size"]))
                if enq >= cap:            # pleine : on attend d'envoyer
                    o.waiting_send = waiting
                else:
                    o.waiting_receive = waiting
            elif ol.kind == "semaphore":
                o = KernelObject(addr, name, ol.label, u(block, f["count"]), 0, 0,
                                 waiting_receive=waiting)
            elif ol.kind == "mutex":
                owner = u(block, f["owner"])
                o = KernelObject(addr, name, ol.label, u(block, f["ownership_count"]), 1, 0,
                                 holder=names_of.get(owner, f"{owner:#x}") if owner else None,
                                 waiting_receive=waiting)
            elif ol.kind == "event_flags":
                o = KernelObject(addr, name, ol.label, u(block, f["current"]), 0, 0,
                                 waiting_receive=waiting)
            elif ol.kind == "byte_pool":
                o = KernelObject(addr, name, ol.label, u(block, f["available"]),
                                 u(block, f["size"]), 1, waiting_receive=waiting)
            else:
                o = KernelObject(addr, name, ol.label, u(block, f["available"]),
                                 u(block, f["total"]), u(block, f["block_size"]),
                                 waiting_receive=waiting)
            objects.append(o)
    ordered = sorted(tasks, key=lambda t: (t.priority, t.name))   # 0 : la plus haute
    return RtosSnapshot(ordered, objects, current, tick, True)


# ====================================================================== tâche courante, noms
class CurrentTaskReader:
    """Nom du thread courant (`_tx_thread_current_ptr`), pour le profilage par tâche."""

    def __init__(self, layout: ThreadXLayout):
        self.L = layout
        self.names: dict[int, str] = {}

    def __call__(self, read: Reader) -> str | None:
        L = self.L
        tcb = u(read(L.current_ptr, L.ptr), 0, L.ptr)
        if not tcb:
            return None
        name = self.names.get(tcb)
        if name is None:
            name = self.names[tcb] = _cstr(L, read, u(read(tcb + L.t_name, 4), 0))
        return name


def current_task_reader(layout: ThreadXLayout) -> CurrentTaskReader:
    return CurrentTaskReader(layout)


def namer(layout: ThreadXLayout, read: Reader):
    def name_of(tcb: int) -> str | None:
        return _cstr(layout, read, u(read(tcb + layout.t_name, 4), 0)) or None
    return name_of


def current_expr(layout: ThreadXLayout) -> str:
    return "_tx_thread_current_ptr"


# ====================================================================== contexte des threads
def task_registers(L: ThreadXLayout, task: Task, read: Reader) -> dict[str, int]:
    """Registres sauvés sous `tx_thread_stack_ptr` d'un thread **non courant**."""
    top = task.stack_top
    exc_return = u(read(top, 4), 0)
    fp_ctx = not exc_return & 0x10                      # contexte FPU : s16-s31 sauvés
    pos = top + 4 + (16 * 4 if fp_ctx else 0)
    soft = read(pos, 8 * 4)
    regs = {n: u(soft, i * 4) for i, n in enumerate(CM3_SOFT)}
    pos += 32
    hw = read(pos, 8 * 4)
    regs.update({n: u(hw, i * 4) for i, n in enumerate(HW_FRAME)})
    if fp_ctx:                                          # s16-s31 juste après EXC_RETURN
        regs.update(fpu_registers(read, top + 4, pos))
    sp = pos + 32 + (18 * 4 if fp_ctx else 0)
    if regs["xpsr"] & (1 << 9):                         # alignement 8 octets ajouté par le matériel
        sp += 4
    regs["sp"] = sp
    return regs


def drop_exit_frames(session, frames: list) -> list:
    """Retire ce que gdb met sous `_tx_thread_shell_entry` (point d'entrée de tout thread) : LR
    initial factice, vu comme un retour d'exception (« <signal handler called> »)."""
    while len(frames) > 1 and frames[-2].func == "_tx_thread_shell_entry" \
            and (frames[-1].pc in (0, 0xFFFFFFFF) or (frames[-1].func or "").startswith("<")):
        frames.pop()
    return frames


def context_registers(layout: ThreadXLayout | None) -> list[str]:
    return _cm_context_registers(None)


def task_context(session, layout: ThreadXLayout, task: Task) -> tuple[dict[str, int], list]:
    """(registres, frames) d'un thread, cible arrêtée : le courant par les registres du cœur ;
    avec OpenOCD `--rtos`, par son thread gdb ; sinon relu sur sa pile."""
    if task.current:
        return dict(session.registers()), drop_exit_frames(session, session.backtrace())
    thread = session.thread_for(task.name)
    if thread is not None:
        return session.thread_context(thread)
    regs = task_registers(layout, task, session.read_memory)
    return regs, task_backtrace(session, regs, drop=drop_exit_frames)
