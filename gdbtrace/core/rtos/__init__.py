"""RTOS reconnus et interface commune.

Chaque module de ce paquet (`freertos`, puis `riot`, `threadx`, `zephyr`) suit le même contrat :

- `NAME`, `LABEL` ; `TASK_SWITCH_HOOK` : la démo écrit le bloc de contrôle entrant à chaque
  changement de tâche (vue Temps des tâches) ;
- `detect(symbols)` : le RTOS est-il lié dans l'ELF ;
- `layout_from_session(session, symbols)` : disposition des structures du noyau, demandée une
  fois à gdb cible arrêtée (DWARF) ; l'objet rendu porte `kind` = `NAME` ;
- `snapshot(layout, read, prev=None, current_sp=None, scan_stacks=True, attempts=1)` : état du
  noyau (`model.RtosSnapshot`), par `read(adresse, n)` : gdb à l'arrêt, canal live en marche ;
- `task_context(session, layout, task)` : (registres, pile d'appels) d'une tâche ;
- `context_registers(layout)` : registres montrés pour le contexte d'une tâche ;
- `current_task_reader(layout)` : appelable `(read) -> nom de la tâche courante` (profil) ;
- `namer(layout, read)` : appelable `(adresse du bloc de contrôle) -> nom` (temps des tâches) ;
- `current_expr(layout)` : expression gdb du bloc de contrôle courant (breakpoint par tâche).

Les fonctions ci-dessous aiguillent d'après `layout.kind` ; les consommateurs (API de script,
MCP, DAP, vues) ne connaissent qu'elles et `model`.
"""
from __future__ import annotations

import importlib

from .model import Incoherent, KernelObject, RtosSnapshot, Task  # noqa: F401 - interface publique

#: noms des RTOS, dans l'ordre de la détection
KINDS = ("freertos", "riot", "threadx", "zephyr")
#: libellés (menus, configuration), sans importer les modules
LABELS = {"freertos": "FreeRTOS", "riot": "RIOT", "threadx": "ThreadX", "zephyr": "Zephyr"}


def backend(kind: str):
    """Module du RTOS `kind`."""
    if kind not in KINDS:
        raise KeyError(f"RTOS inconnu : {kind} ({', '.join(KINDS)})")
    return importlib.import_module(f"{__name__}.{kind}")


def detect(symbols) -> str | None:
    """RTOS lié dans l'ELF (symboles), ou None."""
    if symbols is None:
        return None
    for kind in KINDS:
        if backend(kind).detect(symbols):
            return kind
    return None


def layout_for(session, symbols, kind: str | None = None):
    """Disposition du RTOS de l'ELF (cible arrêtée), ou None s'il n'y en a pas."""
    kind = kind or detect(symbols)
    if kind is None:
        return None
    return backend(kind).layout_from_session(session, symbols)


def snapshot(layout, read, **kw) -> RtosSnapshot:
    return backend(layout.kind).snapshot(layout, read, **kw)


def task_context(session, layout, task: Task):
    return backend(layout.kind).task_context(session, layout, task)


def context_registers(layout) -> list[str]:
    return backend(layout.kind).context_registers(layout)


def current_task_reader(layout):
    return backend(layout.kind).current_task_reader(layout)


def namer(layout, read):
    return backend(layout.kind).namer(layout, read)


def current_expr(layout) -> str:
    return backend(layout.kind).current_expr(layout)


def label(layout_or_kind) -> str:
    kind = getattr(layout_or_kind, "kind", layout_or_kind)
    return LABELS.get(kind, kind)


def task_switch_hook(kind: str) -> bool:
    """La démo de ce RTOS écrit-elle le bloc de contrôle entrant (vue Temps des tâches) ?"""
    return bool(getattr(backend(kind), "TASK_SWITCH_HOOK", False))
