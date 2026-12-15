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
(chaque tâche est aussi un thread de gdb), le contexte est quand même le nôtre : OpenOCD 0.12 le
relit faux pour ThreadX v6, RIOT et Zephyr à FPU partagée (tests/test_board_rtos.py). Il est
écrit dans le thread de l'arrêt (`Session.select_core_thread`), le seul qui porte les registres
du cœur ; le thread choisi avant est remis avec les registres réels.

Reprendre une tâche (`resume_target`, `go_task`) : breakpoint masqué au pc d'une frame de sa
pile (0 : où elle est suspendue, k : à son retour dans la frame k), conditionné par « la tâche
courante est elle » (et sp au-dessus de celui de la frame : récursion). Un pas demandé sur la
tâche suivie suspendue (`step`, appelé par `Session.step*`) en est un : gdb ne fait pas avancer
une tâche qui ne tourne pas. `next` sur un appel bloquant de la tâche courante reste, lui, dans
la tâche (gdb compare l'identifiant de frame, qui contient le sp) : vérifié pour les quatre RTOS.

Pas de GUI ici : `App` (vues), `ScriptAPI` (`follow_task`, `in_task`, `go_task`), le MCP et le
DAP s'en servent. Une seule `TaskFocus` par session (`TaskFocus.of`).
"""
from __future__ import annotations

import contextlib

from .model import Task

#: registres flottants du contexte d'une tâche (EXC_RETURN.FType = 0) : s0-s15 et FPSCR du
#: cadre matériel étendu, s16-s31 sauvés par le RTOS (`freertos.fpu_registers`)
FPU_CONTEXT = tuple(f"s{i}" for i in range(32)) + ("fpscr",)

#: pas demandé sur une tâche suspendue : nom affiché, commande qui finit la ligne à l'arrivée
STEPS = {"step": ("Step", "-exec-step"), "step_over": ("Next", "-exec-next"),
         "step_out": ("Finish", None), "step_asm": ("Step.asm", None)}


def inlined_into(frames: list, level: int) -> bool:
    """La frame `level - 1` est-elle une fonction développée en ligne dans la frame `level`
    (même pc) ? Son retour dans `level` n'a alors pas d'adresse fixe."""
    return 0 < level < len(frames) and frames[level].pc == frames[level - 1].pc


def resume_point(session, layout, level: int, inline_ok: bool = False):
    """pc et sp de la frame `level` du contexte dans le cœur (frame factice du bas retirée), sp
    tel qu'au retour dans cette frame : (pc, sp, frame). Une frame dont l'appelée y est
    développée en ligne (même pc) est refusée, sauf `inline_ok` (Finish : le reste par gdb)."""
    from . import drop_exit_frames
    frames = drop_exit_frames(session, layout, session.backtrace())
    if not 0 <= level < len(frames):
        raise ValueError(f"frame {level} hors de la pile ({len(frames)} frames)")
    if inlined_into(frames, level) and not inline_ok:
        raise ValueError(f"frame {level} ({frames[level].func}) : {frames[level - 1].func} y est "
                         f"développée en ligne, au même pc — son retour n'a pas d'adresse fixe "
                         f"(Finish depuis la frame {level - 1}, ou une frame plus haute)")
    prev = session.selected_frame_level()
    session.select_frame(level)
    try:
        sp = int(session.evaluate("(unsigned long)$sp").split()[0], 0)
    finally:
        session.select_frame(prev)
    return frames[level].pc, sp, frames[level]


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
    """Contexte `regs` dans le cœur le temps du bloc (thread de l'arrêt : OpenOCD `-rtos`),
    registres réels **toujours** remis."""
    with session.on_core_thread():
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
        #: OpenOCD --rtos : thread de gdb choisi avant celui de l'arrêt (remis avec les registres)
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
        """Un contexte de tâche est-il chargé (registres écrits dans le cœur) ?"""
        return self.saved is not None

    @property
    def following(self) -> bool:
        return self.task is not None

    def label(self) -> str:
        """« Tâche suivie : « worker » — registres relus sur sa pile » (barre d'état, vues)."""
        if self.task is None:
            return ""
        how = ("registres relus sur sa pile" if self.saved is not None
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

    # ------------------------------------------------------------------ reprise
    def resume_target(self, layout, task: Task, level: int = 0, inline_ok: bool = False):
        """Où et quand `task` revient dans la frame `level` de sa pile (0 : là où elle est
        suspendue ; tâche courante : frame ≥ 1, son retour dans une appelante) : (pc, condition
        gdb, frame). Condition : `task` est la tâche courante, et pour une frame appelante, sp au
        moins celui de la frame (un appel récursif plus profond ne compte pas)."""
        from . import current_expr, task_registers
        s = self.s
        with self.real():
            if task.current:
                if level == 0:
                    raise ValueError(f"« {task.name} » est la tâche courante, pas suspendue "
                                     "(frame ≥ 1 : jusqu'à son retour dans une frame appelante)")
                pc, sp, frame = resume_point(s, layout, level, inline_ok)
            else:
                with registers_loaded(s, task_registers(layout, task, s.read_memory)):
                    pc, sp, frame = resume_point(s, layout, level, inline_ok)
        cond = f"(unsigned long)({current_expr(layout)}) == {task.tcb:#x}"
        if level:
            cond += f" && (unsigned long)$sp >= {sp:#x}"
        return pc, cond, frame

    def step(self, kind: str, keep: bool = True) -> dict:
        """Step / Next / Finish / Step.asm (`kind` : clé de `STEPS`) sur la tâche suivie,
        suspendue : Go jusqu'à sa reprise, annoncé dans la console. Step et Next : jusqu'à la
        frame choisie (ou la première hors du noyau), puis la ligne finie par gdb ; Finish :
        jusqu'à l'appelante de la frame choisie ; Step.asm : sa prochaine instruction (frame 0).
        Une seule reprise vue de l'extérieur (`Session.run_to`). `keep` faux : suivi levé avant
        la reprise (pas demandé sur un fil de tâche du DAP). Rend l'arrêt final."""
        from . import kernel_frame, user_frame
        s, task, layout = self.s, self.task, self.layout
        what, cmd = STEPS[kind]
        frames = self.frames()
        sel = min(s.selected_frame_level(), len(frames) - 1)
        if kind == "step_out":
            level = sel + 1
            if level >= len(frames):
                raise RuntimeError(f"Finish : la frame {sel} est la dernière de la pile de "
                                   f"« {task.name} »")
        elif kind == "step_asm":
            level = 0
        elif not kernel_frame(s, layout, frames[sel]):
            level = sel
        else:
            level = user_frame(s, layout, frames) or 0
        pc, cond, frame = self.resume_target(layout, task, level, inline_ok=kind == "step_out")
        then = cmd if cmd and not kernel_frame(s, layout, frame) else None
        after = ", puis la ligne finie" if then else ""
        if kind == "step_out" and inlined_into(frames, level):
            # l'appelée est développée en ligne dans l'appelante (même pc) : arrivé à ce pc,
            # gdb finit lui-même les frames en ligne encore au-dessus de l'appelante
            then = self._finish_inline(frames[level].func)
            after = f", puis {frames[level - 1].func} (en ligne) finie"
        s.say(f"{what} : « {task.name} » est suspendue, Go jusqu'à sa reprise dans "
              f"{frame.func or hex(pc)} (frame {level}){after}")
        if not keep:
            self.follow(None, None)
        return s.run_to(pc, cond, then=then, extra={"what": what, "task": task.name},
                        reason="function-finished" if kind == "step_out" else "end-stepping-range")

    def _finish_inline(self, caller: str | None):
        """Commande à l'arrivée d'un Finish hors d'une fonction développée en ligne : rien si
        gdb montre déjà l'appelante en frame 0 (pc au début du bloc en ligne), sinon
        `-exec-finish` de la frame juste au-dessus d'elle (gdb sort de la fonction en ligne)."""
        s = self.s

        def decide() -> str | None:
            now = s.backtrace()
            i = next((k for k, f in enumerate(now) if f.func == caller), 0)
            if i == 0:
                return None
            tid = s.current_thread()
            return f"-exec-finish --thread {tid} --frame {i - 1}" if tid else "-exec-finish"
        return decide

    def _load(self, regs: dict[str, int]) -> None:
        s = self.s
        real_psp = None
        self._prev_thread = s.select_core_thread()
        if "psp" in s.register_names():
            real_psp = s.read_registers_raw(["psp"]).get("psp")
        try:
            self.saved = load_registers(s, regs)
        except Exception:
            prev, self._prev_thread = self._prev_thread, None
            s.reselect_thread(prev)
            raise
        self.real_task_sp = real_psp if real_psp is not None else self.saved.get("sp")
        s.register_owner = f"tâche suivie « {self.task.name} »"

    def release(self) -> None:
        """Remet le contexte réel du cœur (le suivi continue : rechargé à l'arrêt suivant)."""
        s = self.s
        if self.saved is None:
            return
        saved, self.saved = self.saved, None
        prev, self._prev_thread = self._prev_thread, None
        s.register_owner = None
        self.real_task_sp = None
        try:
            restore_registers(s, saved)
        finally:
            s.reselect_thread(prev)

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
