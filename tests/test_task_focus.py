"""Tâche suivie (core/rtos/focus.py) : le contexte d'une tâche suspendue chargé dans le cœur
arrêté — pile, locales, registres, expressions —, registres réels rendus avant toute reprise."""
import os
import subprocess

import pytest
from conftest import ROOT, needs_qemu

from gdbtrace.core import rtos
from gdbtrace.core.scripting import ScriptAPI
from gdbtrace.core.session import Session


def test_failed_restore_refuses_the_resume():
    """Remise des registres réels en échec : la reprise n'a pas lieu (la cible tournerait dans
    le contexte d'une tâche)."""
    s = Session()
    calls = []

    def restorer():
        raise RuntimeError("registres réels non remis")

    s.add_resume_hook(lambda: calls.append("hook"))
    s.add_context_restorer(restorer)
    with pytest.raises(RuntimeError, match="non remis"):
        s._run_resume_hooks()
    assert calls == []


def test_register_write_refused_while_a_task_context_is_loaded():
    s = Session()
    s.register_owner = "tâche suivie « worker »"
    with pytest.raises(RuntimeError, match="lecture seule"):
        s.write_register("r0", 1)
    with pytest.raises(RuntimeError, match="lecture seule"):
        s.set_var("$pc", "0")


def _funcs(frames):
    return [f.func for f in frames]


# ====================================================================== FreeRTOS sous QEMU
@needs_qemu
def test_follow_a_suspended_task(rtos_session, capsys):
    s = rtos_session
    api = ScriptAPI(s)
    real = s.read_registers_raw(["pc", "sp", "r4", "lr"])
    worker_step = real["pc"]                         # arrêt dans worker_step (fixture)
    assert s.frame().func == "worker_step"
    t = api.follow_task("producer")
    assert "Tâche suivie : « producer » — registres relus sur sa pile" in capsys.readouterr().out
    focus = api.focus
    assert focus.loaded and t.name == "producer" and not t.current
    # même pile que task_context, frame choisie : producer_task (hors du noyau)
    frames = focus.frames()
    _regs, ctx = rtos.task_context(s, api._rtos, t)
    assert _funcs(frames) == _funcs(ctx) and "producer_task" in _funcs(frames)
    assert s.selected_frame_level() == _funcs(frames).index("producer_task")
    assert int(api.eval("cmd.arg")) == 3 * int(api.eval("cmd.seq"))
    assert api.reg("pc") != worker_step
    # registres en lecture seule
    with pytest.raises(RuntimeError, match="lecture seule"):
        api.set("$r0", 1)
    with pytest.raises(RuntimeError, match="lecture seule"):
        s.write_register("r0", 1)
    # contexte de la tâche courante : registres réels, le suivi reste
    _regs, cur = rtos.task_context(s, api._rtos, api.rtos().current)
    assert _funcs(cur)[:2] == ["worker_step", "worker_task"] and focus.loaded
    # in_task : une autre tâche le temps d'un bloc, puis producer de nouveau
    with api.in_task("consumer") as c:
        assert c.name == "consumer" and "consumer_task" in _funcs(focus.frames())
        assert "cmd" in {v["name"] for v in s.locals()}
    assert focus.task.name == "producer" and focus.loaded
    # retour au cœur : registres réels rendus
    api.follow_task(None)
    assert s.read_registers_raw(["pc", "sp", "r4", "lr"]) == real
    assert s.register_owner is None


@needs_qemu
def test_resume_restores_and_the_task_stays_followed(rtos_session):
    s = rtos_session
    api = ScriptAPI(s)
    worker_step = s.read_registers_raw(["pc"])["pc"]  # breakpoint de worker_step (fixture)
    api.follow_task("producer")
    bp = s.break_("worker_step")
    try:
        for _ in range(3):
            s.go()                                   # registres réels remis avant la reprise
            s.wait_stopped(5)
            assert s.register_owner is None and not api.focus.loaded
            assert s.register("pc") == worker_step   # la vraie position, pas celle de producer
            t = api.focus.ensure()                   # rechargé à la lecture suivante
            assert t.name == "producer"
            if not t.current:
                assert api.focus.loaded and api.reg("pc") != worker_step
                assert "producer_task" in _funcs(api.focus.frames())
    finally:
        s.delete_break(bp.number)
        api.follow_task(None)


@needs_qemu
def test_snapshot_uses_the_real_task_sp_while_following(rtos_session):
    """PSP écrit avec le contexte de la tâche suivie : l'instantané du noyau prend le PSP réel
    (sinon la tâche courante paraîtrait déborder)."""
    s = rtos_session
    api = ScriptAPI(s)
    before = {t.name: t.stack_used for t in api.rtos().tasks}
    api.follow_task("sleeper")
    after = api.rtos()
    assert {t.name: t.stack_used for t in after.tasks} == before
    assert after.overflows == []
    api.follow_task(None)


@needs_qemu
def test_follow_with_a_caller_frame_selected(rtos_session):
    """Registres réels gardés depuis la frame 0, même quand une appelante est choisie (gdb lit
    sinon les valeurs déroulées de la frame choisie, réécrites ensuite dans le cœur)."""
    s = rtos_session
    api = ScriptAPI(s)
    names = ["pc", "sp", "lr", "r4", "r7"]
    real = s.read_registers_raw(names)
    s.select_frame(1)                                # worker_task
    assert s.frame().func == "worker_task"
    assert s.read_registers_raw(names) == real
    api.follow_task("producer", quiet=True)
    api.follow_task(None)
    assert s.read_registers_raw(names) == real and s.backtrace()[0].func == "worker_step"


def _current(api):
    return api.rtos().current.name


@needs_qemu
def test_go_task_and_steps_of_a_suspended_task(rtos_session):
    """go_task : Go jusqu'à la reprise d'une tâche (breakpoint masqué, conditionné par la tâche
    courante) ; Next, Finish et Step.asm sur la tâche suivie suspendue la reprennent."""
    s = rtos_session
    api = ScriptAPI(s)
    said, events = [], []
    s.on_event(lambda kind, data: (said.append(data["text"]) if kind == "output"
                                   and data.get("stream") == "action" else None,
                                   events.append(kind) if kind in ("running", "stopped") else None))
    assert _current(api) == "worker"
    with pytest.raises(ValueError, match="tâche courante"):
        api.go_task("worker")                        # pas suspendue : frame ≥ 1 seulement
    # Go jusqu'à la reprise de producer, là où elle est suspendue
    api.go_task("producer")
    rec = api.wait(10)
    assert _current(api) == "producer" and rec["reason"] == "breakpoint-hit"
    assert s.breakpoints() == []                     # breakpoint masqué
    # Next sur consumer, suspendue dans xQueueReceive : la ligne qui suit, dans la tâche
    api.follow_task("consumer", quiet=True)
    del events[:]
    rec = api.over()
    assert (s.frame().func, s.frame().line) == ("consumer_task", 213)
    assert _current(api) == "consumer" and rec["what"] == "Next" and rec["task"] == "consumer"
    assert events == ["running", "stopped"]          # une seule reprise vue de l'extérieur
    assert "« consumer » est suspendue, Go jusqu'à sa reprise dans consumer_task" in said[-1]
    assert not api.focus.loaded and s.breakpoints() == []
    # Finish sur worker depuis sa frame 0 : retour dans son appelante
    api.follow_task("worker", quiet=True)
    caller = api.focus.frames()[1].func
    s.select_frame(0)
    rec = api.out()
    assert s.frame().func == caller and _current(api) == "worker"
    assert rec["reason"] == "function-finished"
    # Finish depuis la frame de la tâche elle-même : pas d'appelante
    api.follow_task("producer", quiet=True)
    with pytest.raises(RuntimeError, match="dernière de la pile"):
        s.step_out()
    assert api.focus.loaded                          # rien n'a bougé
    # Step.asm : la prochaine instruction de producer, là où elle reprend
    pc = s.read_registers_raw(["pc"])["pc"]
    api.stepi()
    assert _current(api) == "producer" and s.read_registers_raw(["pc"])["pc"] == pc
    # suivie et courante : pas ordinaire de gdb
    rec = api.over()
    assert "what" not in rec and _current(api) == "producer"
    api.follow_task(None)
    # go_task(frame=1) d'une tâche suspendue : son retour dans la frame 1 de sa pile
    with api.in_task("worker"):
        caller = api.focus.frames()[1].func
    api.go_task("worker", frame=1)
    api.wait(10)
    assert s.frame().func == caller and _current(api) == "worker"


# next de gdb sur un appel bloquant de la tâche courante : il revient dans la même tâche (gdb
# compare l'identifiant de frame, qui contient le sp), pour les quatre RTOS
def _demo(name):
    from test_riot import RIOT_ELF, needs_riot
    from test_zephyr import Z_ELF, needs_zephyr
    return {
        # ELF, machine, ligne de l'appel bloquant, nombre de next, fonction et ligne d'arrivée
        "freertos": (os.path.join(ROOT, "examples", "freertos", "freertos.elf"), None,
                     "main.c:239", 1, "worker_task", 235, ()),
        "riot": (RIOT_ELF, "microbit", "main.c:134", 1, "worker", 129, (needs_riot,)),
        "threadx": (os.path.join(TX_DIR, "threadx.elf"), None, "main.c:193", 1, "worker_entry",
                    184, ()),
        # k_msleep est en ligne : un next jusqu'à la ligne de l'appel, puis par-dessus
        "zephyr": (Z_ELF, None, "main.c:124", 2, "worker_entry", 120, (needs_zephyr,)),
    }[name]



@needs_qemu
@pytest.mark.parametrize("name", ["freertos", "riot", "threadx", "zephyr"])
def test_next_over_a_blocking_call_stays_in_the_task(name):
    from gdbtrace.core.target import QemuTarget, free_port
    elf, machine, line, n, func, after, marks = _demo(name)
    for m in marks:
        if m.args[0]:
            pytest.skip(m.kwargs["reason"])
    subprocess.run(["make", "-s", "-C", os.path.dirname(elf), "-j8"], check=True,
                   capture_output=True)
    s = Session()
    kw = {"machine": machine} if machine else {}
    s.connect(elf, QemuTarget(elf=elf, gdb_port=free_port(), **kw))
    try:
        api = ScriptAPI(s)
        bp = s.break_(line)
        s.go()
        s.wait_stopped(10)
        s.delete_break(bp.number)
        assert _current(api) == "worker"
        ticks = []
        for _ in range(n):
            api.over()
            ticks.append(s.frame().line)
            assert _current(api) == "worker"
        assert (s.frame().func, s.frame().line) == (func, after), ticks
    finally:
        s.disconnect()


# ====================================================================== ThreadX sous QEMU
TX_DIR = os.path.join(ROOT, "examples", "threadx")


@pytest.fixture(scope="module")
def tx_stopped():
    from gdbtrace.core.target import QemuTarget, free_port
    import time
    subprocess.run(["make", "-s", "-C", TX_DIR], check=True, capture_output=True)
    elf = os.path.join(TX_DIR, "threadx.elf")
    s = Session()
    s.connect(elf, QemuTarget(elf=elf, gdb_port=free_port()))
    s.go()
    time.sleep(0.3)
    s.halt()
    s.wait_stopped(5)
    s.break_("worker_step", temporary=True)
    s.go()
    s.wait_stopped(5)
    yield s
    s.disconnect()


@needs_qemu
def test_threadx_locals_of_suspended_threads(tx_stopped):
    s = tx_stopped
    api = ScriptAPI(s)
    real = s.read_registers_raw(["pc", "sp"])
    with api.in_task("producer"):
        assert _funcs(api.focus.frames())[-2:] == ["producer_entry", "_tx_thread_shell_entry"]
        assert s.frame().func == "producer_entry"       # frame choisie : hors du noyau
        assert api.eval("msg") == "1"
    with api.in_task("waiter"):
        assert s.frame().func == "waiter_entry"
        assert "actual" in {v["name"] for v in s.locals()}
    assert s.read_registers_raw(["pc", "sp"]) == real and not api.focus.following


@needs_qemu
def test_threadx_go_task_and_next(tx_stopped):
    s = tx_stopped
    api = ScriptAPI(s)
    api.go_task("producer")
    api.wait(10)
    assert _current(api) == "producer" and s.breakpoints() == []
    api.follow_task("worker", quiet=True)            # suspendue (tx_thread_sleep ou mutex)
    assert api.focus.loaded and s.frame().func == "worker_entry"
    rec = api.over()
    assert rec["what"] == "Next" and _current(api) == "worker"
    assert s.frame().func == "worker_entry" and not api.focus.loaded
    api.follow_task(None)
