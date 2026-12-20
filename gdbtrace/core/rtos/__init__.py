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
- `task_registers(layout, task, read)` : registres sauvés d'une tâche suspendue (s16-s31 compris
  quand son contexte les porte) ;
- `drop_exit_frames(session, frames)` : retire la frame factice du bas de la pile d'une tâche ;
- `context_registers(layout)` : registres montrés pour le contexte d'une tâche ;
- `current_task_reader(layout)` : appelable `(read) -> nom de la tâche courante` (profil) ;
- `namer(layout, read)` : appelable `(adresse du bloc de contrôle) -> nom` (temps des tâches) ;
- `current_expr(layout)` : expression gdb du bloc de contrôle courant (breakpoint par tâche).

Les fonctions ci-dessous aiguillent d'après `layout.kind` ; les consommateurs (API de script,
MCP, DAP, vues) ne connaissent qu'elles, `model` et `focus` (tâche suivie).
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
    layout = backend(kind).layout_from_session(session, symbols)
    if layout is not None and hasattr(layout, "const"):
        layout.const = getattr(symbols, "const_cstr", None)     # noms en flash : pris dans l'ELF
    return layout


def snapshot(layout, read, **kw) -> RtosSnapshot:
    return backend(layout.kind).snapshot(layout, read, **kw)


def task_context(session, layout, task: Task):
    """(registres, frames) d'une tâche, cible arrêtée. Une tâche suivie (contexte chargé dans le
    cœur) est mise de côté le temps de la lecture : la tâche courante a ses registres réels."""
    focus = getattr(session, "task_focus", None)
    with focus.real() if focus is not None else _nullcontext():
        return backend(layout.kind).task_context(session, layout, task)


def task_registers(layout, task: Task, read) -> dict[str, int]:
    return backend(layout.kind).task_registers(layout, task, read)


def drop_exit_frames(session, layout, frames: list) -> list:
    return backend(layout.kind).drop_exit_frames(session, frames)


def _nullcontext():
    import contextlib
    return contextlib.nullcontext()


def kernel_dirs(session, layout) -> tuple[str, ...]:
    """Répertoires des sources du noyau : pour chaque (fonction, n) de `KERNEL_SOURCES` du
    module, le répertoire de son fichier remonté de n niveaux (RIOT : la racine de RIOT, qui
    porte aussi ztimer et les pilotes). Demandé une fois à gdb, gardé dans la disposition."""
    import os
    cached = getattr(layout, "_kernel_dirs", None)
    if cached is not None:
        return cached
    dirs = []
    for func, up in getattr(backend(layout.kind), "KERNEL_SOURCES", ()):
        try:
            res = session.gdb.command(f"-symbol-info-functions --name ^{func}$")
        except Exception:  # noqa: BLE001 - gdb trop ancien, symbole absent
            continue
        for item in (res.get("symbols") or {}).get("debug", []):
            path = item.get("fullname") or item.get("filename")
            if not path:
                continue
            d = os.path.dirname(os.path.normpath(path))
            for _ in range(up):
                d = os.path.dirname(d)
            dirs.append(d.rstrip(os.sep) + os.sep)
    out = tuple(dict.fromkeys(dirs))
    try:
        layout._kernel_dirs = out
    except AttributeError:                  # disposition figée (slots) : recalculé
        pass
    return out


def kernel_frame(session, layout, frame) -> bool:
    """Frame du noyau (ou sans source) : pas du code de la tâche."""
    path = frame.fullname or frame.file
    if not path or not frame.line:
        return True
    import os
    path = os.path.normpath(path)
    return any(path.startswith(d) for d in kernel_dirs(session, layout))


def user_frame(session, layout, frames: list) -> int | None:
    """Indice de la première frame du code de la tâche (hors noyau), ou None."""
    for i, f in enumerate(frames):
        if not kernel_frame(session, layout, f):
            return i
    return None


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
