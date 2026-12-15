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
