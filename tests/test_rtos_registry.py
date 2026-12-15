"""Interface RTOS commune (core/rtos) : registre, détection, aiguillage, choix de l'OS."""
import os

import pytest

from gdbtrace.core import rtos
from gdbtrace.core.config import OS_TYPES
from gdbtrace.core.symbols import SymbolTable


def test_registry_and_os_choices():
    assert rtos.KINDS[0] == "freertos" and set(rtos.LABELS) == set(rtos.KINDS)
    for kind in rtos.KINDS:
        mod = rtos.backend(kind)
        assert mod.NAME == kind and mod.LABEL == rtos.LABELS[kind]
        for fn in ("detect", "layout_from_session", "snapshot", "task_context", "context_registers",
                   "current_task_reader", "namer", "current_expr"):
            assert callable(getattr(mod, fn)), (kind, fn)
    with pytest.raises(KeyError):
        rtos.backend("nuttx")
    # --os et la clé « os » des configurations : aucun, chaque RTOS, pthread
    assert list(OS_TYPES) == ["aucun", *rtos.KINDS, "pthread"]
    from gdbtrace.__main__ import build_parser
    os_opt = next(a for a in build_parser()._actions if a.dest == "os")
    assert list(os_opt.choices) == list(OS_TYPES)
    from gdbtrace.gui.app import OS_VIEWS
    assert OS_VIEWS["freertos"] == {"rtos", "tasktime"} and OS_VIEWS["pthread"] == {"threads"}
    assert all("rtos" in OS_VIEWS[k] for k in rtos.KINDS)


def test_detection_by_symbols(elf, rtos_elf):
    assert rtos.detect(SymbolTable(rtos_elf)) == "freertos"
    assert rtos.detect(SymbolTable(elf)) is None and rtos.detect(None) is None


def test_dispatch_by_layout_kind():
    from gdbtrace.core.rtos.freertos import FreeRtosLayout
    L = FreeRtosLayout(tcb_name=52, name_len=8)
    assert L.kind == "freertos" and rtos.label(L) == "FreeRTOS" and rtos.label("freertos") == "FreeRTOS"
    assert rtos.current_expr(L) == "pxCurrentTCB"
    mem = bytearray(0x100)
    mem[0x40 + 52:0x40 + 60] = b"worker\0\0"
    assert rtos.namer(L, lambda a, n: bytes(mem[a:a + n]))(0x40) == "worker"
    names = rtos.context_registers(L)
    assert names[names.index("pc") + 1] == "xpsr" and names[-1] == "fpscr"   # FPU si le contexte l'a
    assert rtos.task_switch_hook("freertos")


def test_environment_report_lists_the_rtos_demos(monkeypatch):
    """Bilan (outil MCP check) : démos ThreadX, RIOT et Zephyr (QEMU et sur carte), et comment
    récupérer leurs sources ; dtc pour la démo Zephyr, hal_stm32 pour celle de la carte."""
    from conftest import ROOT

    from gdbtrace.mcp import environment_report
    monkeypatch.chdir(ROOT)
    text = "\n".join(environment_report()[0])
    assert "dtc" in text
    for elf in ("examples/threadx/threadx.elf", "examples/riot/riot.elf", "examples/zephyr/zephyr.elf",
                "examples/freertos/freertos-m4f.elf", "examples/threadx/threadx-m4f.elf",
                "examples/zephyr/zephyr-m4f.elf"):
        assert elf in text, elf
    assert "tools/fetch_riot.sh" in text or "✓ examples/riot/riot.elf" in text
    for elf in ("riot-nucleo-f446re.elf", "riot-nucleo-f072rb.elf", "threadx-nucleo-f446.elf",
                "zephyr-nucleo-f446re.elf"):
        assert f"examples/{elf.split('-')[0]}/{elf}" in text, elf
    if os.path.isdir(os.path.join(ROOT, ".cache", "zephyr", "zephyr")):
        assert "hal_stm32" in text
