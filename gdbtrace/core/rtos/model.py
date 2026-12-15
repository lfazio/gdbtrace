"""Modèle commun des RTOS : tâches, objets du noyau, instantané.

Chaque RTOS (`freertos`, `riot`, `threadx`, `zephyr`) remplit ces classes à sa façon ; les
vues, l'API de script, le serveur MCP et l'adaptateur DAP n'en connaissent pas d'autres.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

Reader = Callable[[int, int], bytes]


def u(data: bytes, off: int, size: int = 4) -> int:
    """Entier petit-boutiste lu dans `data` à `off`."""
    return int.from_bytes(data[off:off + size], "little")


def read_cstr(read: Reader, addr: int, maxlen: int = 32) -> str:
    """Chaîne C lue en mémoire (`<adresse>` si illisible)."""
    try:
        raw = read(addr, maxlen)
    except Exception:  # noqa: BLE001
        return f"<{addr:#x}>"
    return raw.split(b"\0", 1)[0].decode("latin-1")


@dataclass
class Task:
    tcb: int                         # adresse du bloc de contrôle (TCB, TX_THREAD, thread_t…)
    name: str
    state: str                       # Running, Ready, Blocked, Suspended, Deleted…
    priority: int
    base_priority: int | None
    number: int | None
    stack_base: int                  # adresse basse de la pile
    stack_end: int | None            # adresse haute (dernier mot), si connue
    stack_top: int                   # dernier SP sauvegardé
    stack_size: int | None           # octets
    stack_used: int | None           # octets utilisés maintenant
    stack_free_min: int | None       # octets jamais utilisés (high-water mark)
    runtime: int | None
    cpu: float | None = None         # % du temps CPU
    waiting_on: str | None = None    # objet attendu (nom de queue, « délai »...)
    list_name: str = ""
    current: bool = False
    #: débordement de pile constaté (raison), None sinon
    stack_overflow: str | None = None

    @property
    def stack_percent(self) -> float | None:
        if self.stack_size and self.stack_free_min is not None:
            return 100.0 * (self.stack_size - self.stack_free_min) / self.stack_size
        return None


@dataclass
class KernelObject:
    handle: int
    name: str
    kind: str
    count: int                        # messages présents (ou valeur du sémaphore)
    length: int
    item_size: int
    holder: str | None = None         # détenteur d'un mutex
    waiting_send: list[str] = field(default_factory=list)
    waiting_receive: list[str] = field(default_factory=list)


@dataclass
class RtosSnapshot:
    tasks: list[Task]
    objects: list[KernelObject]
    current_tcb: int
    tick: int | None
    scheduler_running: bool | None
    incoherent: str | None = None

    def task(self, name: str) -> Task | None:
        return next((t for t in self.tasks if t.name == name), None)

    @property
    def current(self) -> Task | None:
        return next((t for t in self.tasks if t.current), None)


class Incoherent(Exception):
    """Structures du noyau incohérentes (lues pendant une modification)."""
