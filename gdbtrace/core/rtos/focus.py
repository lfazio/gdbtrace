"""Tâche suivie (TASK.Select) : le contexte d'une tâche suspendue chargé dans le cœur arrêté.

gdb ne connaît que le cœur. Pour voir une tâche suspendue comme la tâche courante (registres,
pile d'appels, locales de chaque frame, expressions de Watch, source), ses registres sauvés par
le RTOS sont **écrits dans le cœur** (r0-r12, sp, lr, pc ; s16-s31 quand son contexte les
porte, contenu brut) et y restent tant qu'elle est suivie. Les registres réels sont gardés et
remis :

- avant toute reprise de la cible (go, pas, finish, until : `Session.add_context_restorer`,
  avant les resume hooks), reset, programmation, appel de fonctions sur la cible, déconnexion ;
- quand on revient au cœur (`follow(None)`), ou le temps d'un bloc (`real()`) : contexte d'une
  autre tâche, analyse d'une faute.

Après la remise, pc et sp sont relus et comparés : un écart est une erreur, la reprise n'a pas
lieu (reprendre la cible avec les registres d'une tâche l'exécuterait dans un contexte faux).
Tant qu'un contexte est chargé, écrire un registre est refusé (`Session.register_owner`).

Le suivi survit aux arrêts, comme un thread choisi dans gdb : à l'arrêt suivant, `ensure()`
relit le noyau ; la tâche suivie est la courante → rien à charger (registres réels) ;
suspendue → son contexte est rechargé ; disparue → suivi levé (`note`). Avec OpenOCD `--rtos`
(la tâche est un thread de gdb), son thread est sélectionné et aucun registre n'est écrit.

Pas de GUI ici : `App` (vues), `ScriptAPI` (`follow_task`, `in_task`), le MCP et le DAP s'en
servent. Une seule `TaskFocus` par session (`TaskFocus.of`).
"""
from __future__ import annotations

import contextlib

from .model import Task

#: registres flottants sauvés par le RTOS avec le contexte d'une tâche (EXC_RETURN.FType = 0)
FPU_CONTEXT = tuple(f"s{i}" for i in range(16, 32))


def _core_names(session) -> tuple[str, ...]:
    from .freertos import CORE_REGS, RISCV_CORE_REGS
    return tuple(RISCV_CORE_REGS if getattr(session, "riscv", False) else CORE_REGS)


def context_names(session, regs: dict[str, int]) -> list[str]:
    """Registres de `regs` à écrire dans le cœur : ceux du contexte d'une tâche que gdb connaît."""
    known = set(session.register_names())
    return [r for r in (*_core_names(session), *FPU_CONTEXT) if r in regs and r in known]


def load_registers(session, regs: dict[str, int]) -> dict[str, int]:
    """Écrit `regs` (contexte d'une tâche) dans le cœur arrêté ; rend les valeurs remplacées."""
    if session.state != "stopped":
        raise RuntimeError("la cible doit être arrêtée")
    names = context_names(session, regs)
    saved = session.read_registers_raw(names)
    try:
        session.write_registers_raw({n: regs[n] for n in names})
    except Exception:
        restore_registers(session, saved)
        raise
    return saved


def restore_registers(session, saved: dict[str, int]) -> None:
    """Remet les registres réels (`load_registers`), puis vérifie pc et sp."""
    session.write_registers_raw(saved)
    check = [n for n in ("pc", "sp") if n in saved]
    back = session.read_registers_raw(check)
    wrong = [f"{n} {back.get(n, 0):#x} au lieu de {saved[n]:#x}" for n in check
             if back.get(n) != saved[n]]
    if wrong:
        raise RuntimeError("registres réels non remis après le contexte d'une tâche : "
                           + ", ".join(wrong))


@contextlib.contextmanager
def registers_loaded(session, regs: dict[str, int]):
    """Contexte `regs` dans le cœur le temps du bloc, registres réels **toujours** remis."""
    saved = load_registers(session, regs)
    try:
        yield
    finally:
        restore_registers(session, saved)


class TaskFocus:
    """Tâche suivie d'une session (voir l'en-tête du module)."""

    def __init__(self, session):
        self.s = session
        self.layout = None
        #: tâche suivie, état relu au dernier `ensure()` ; None : contexte du cœur
        self.task: Task | None = None
        #: registres réels remplacés (contexte d'une tâche chargé), sinon None
        self.saved: dict[str, int] | None = None
        #: SP de la tâche courante réelle (PSP) quand un contexte est chargé : instantané du noyau
        self.real_task_sp: int | None = None
        #: OpenOCD --rtos : thread de gdb de la tâche, et celui qui était sélectionné avant
        self.thread: str | None = None
        self._prev_thread: str | None = None
        self._checked = -1                  # stop_count du dernier ensure()
        #: dernier changement subi (tâche disparue…), à dire par l'appelant
        self.note = ""
        session.add_context_restorer(self.release)

    @classmethod
    def of(cls, session) -> "TaskFocus":
        if getattr(session, "task_focus", None) is None:
            session.task_focus = cls(session)
        return session.task_focus

    @property
    def loaded(self) -> bool:
        """Un contexte de tâche est-il chargé (registres écrits, ou thread de gdb choisi) ?"""
        return self.saved is not None or self.thread is not None

    @property
    def following(self) -> bool:
        return self.task is not None

    def label(self) -> str:
        """« Tâche suivie : « worker » — registres relus sur sa pile » (barre d'état, vues)."""
        if self.task is None:
            return ""
        how = ("registres relus sur sa pile" if self.saved is not None
               else "thread du serveur gdb" if self.thread is not None
               else "tâche courante, registres du cœur" if self._checked == self.s.stop_count
               else "contexte rechargé à la prochaine lecture")
        return f"Tâche suivie : « {self.task.name} » — {how}"

    # ------------------------------------------------------------------ suivi
    def follow(self, layout, task: Task | None) -> Task | None:
        """Suit `task` (None : revient au cœur) ; contexte chargé tout de suite (cible arrêtée)."""
        self.release()
        self.note = ""
        self.layout, self.task = (layout, task) if task is not None else (None, None)
        self._checked = -1
        return self.ensure()

    def ensure(self) -> Task | None:
        """Charge le contexte de la tâche suivie s'il ne l'est pas (cible arrêtée) : une fois par
        arrêt, le noyau relu. Rend la tâche suivie (None : contexte du cœur)."""
        s = self.s
        if self.task is None or s.state != "stopped" or self.loaded:
            return self.task
        if self._checked == s.stop_count:   # tâche courante à cet arrêt : registres réels
            return self.task
        self._checked = s.stop_count
        from . import snapshot, task_registers
        snap = snapshot(self.layout, s.read_memory, current_sp=s.task_sp())
        t = next((x for x in snap.tasks if x.tcb == self.task.tcb), None)
        if t is None:
            self.note = f"tâche « {self.task.name} » disparue : retour au contexte du cœur"
            self.layout = self.task = None
            return None
        self.task = t
        if t.current:
            return t
        thread = s.thread_for(t.name)
        if thread is not None:              # OpenOCD --rtos : gdb connaît la tâche
            self._prev_thread = s.current_thread()
            s.select_thread(thread)
            self.thread = thread
            return t
        self._load(task_registers(self.layout, t, s.read_memory))
        self.select_user_frame()
        return t

    def frames(self) -> list:
        """Pile d'appels du contexte chargé, sans la frame factice du bas (fin de tâche)."""
        from . import drop_exit_frames
        frames = self.s.backtrace()
        if self.saved is not None and self.layout is not None:
            frames = drop_exit_frames(self.s, self.layout, frames)
        return frames

    def select_user_frame(self) -> int | None:
        """Choisit la première frame du code de la tâche (hors noyau) : une tâche suspendue est
        dans le noyau (vTaskDelay, attente d'une file…), ses locales sont plus haut. Rend son
        niveau, ou None (toute la pile dans le noyau : frame 0 gardée)."""
        from . import user_frame
        if self.layout is None:
            return None
        level = user_frame(self.s, self.layout, self.frames())
        if level:
            self.s.select_frame(level)
        return level

    def _load(self, regs: dict[str, int]) -> None:
        s = self.s
        real_psp = None
        if "psp" in s.register_names():
            real_psp = s.read_registers_raw(["psp"]).get("psp")
        self.saved = load_registers(s, regs)
        self.real_task_sp = real_psp if real_psp is not None else self.saved.get("sp")
        s.register_owner = f"tâche suivie « {self.task.name} »"

    def release(self) -> None:
        """Remet le contexte réel du cœur (le suivi continue : rechargé à l'arrêt suivant)."""
        s = self.s
        if self.thread is not None:
            prev = self._prev_thread
            self.thread = self._prev_thread = None
            if prev:
                s.select_thread(prev)
        if self.saved is None:
            return
        saved, self.saved = self.saved, None
        s.register_owner = None
        self.real_task_sp = None
        restore_registers(s, saved)

    @contextlib.contextmanager
    def real(self):
        """Registres réels du cœur le temps du bloc, contexte de la tâche suivie rechargé après."""
        if not self.loaded:
            yield
            return
        task = self.task
        self.release()
        try:
            yield
        finally:
            if self.task is task and task is not None and self.s.state == "stopped":
                self._checked = -1
                self.ensure()
