"""Test applicatif sur STM32VLDISCOVERY (STM32F100RB, Cortex-M3, ST-LINK/V1) : la session des
cartes M0 (test_board_m0.py), sur un cœur qui a ITM et DWT mais pas d'ETM, et une sonde qui
ne relève pas le SWO."""
import os
import subprocess
from dataclasses import dataclass

import pytest
from conftest import ROOT, board_serial

import boards
from test_board_m0 import (  # noqa: F401 - les mêmes essais, sur la fixture `run` d'ici
    run_control, test_breakpoint_listed, test_console_traces_the_setup,
    test_count_breakpoint, test_go_till_watchpoint, test_gui_stays_responsive,
    test_log_breakpoint_internal_stops, test_memory_dump, test_peripherals_from_svd,
    test_profile_by_dwt_pcsr, test_registers, test_rtos_live, test_rtos_tasks_and_stacks,
    test_rtt_read_live_by_openocd, test_session_and_no_error, test_source_and_disassembly,
    test_stack_shows_file_and_line, test_task_time_by_ram_log, test_views_follow_the_os,
    test_watch_live, test_watch_values, view)

pytestmark = pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="pas de DISPLAY (xvfb-run)")


@dataclass(frozen=True)
class F100:
    name: str = "f100"
    firmware: str = "vldiscovery-f100"
    device: str = "STM32F100"


@pytest.fixture(scope="module")
def run(request, tmp_path_factory):
    board_serial(request, boards.VLDISCOVERY)
    subprocess.run(["make", "-s", "-C", os.path.join(ROOT, "examples", "vldiscovery-f100")], check=True)
    argv = ["--config", os.path.join(ROOT, "configs", "vldiscovery-f100rb.yaml"),
            "--layout", str(tmp_path_factory.mktemp("layout") / "layout.json")]
    result = boards.run_gui(argv, "f100", ready=lambda app: True, extra=run_control)
    result["board"] = F100()
    return result


def test_chrono_by_cyccnt(run):
    boards.chrono_checks(run["extra"]["chrono"], "DWT_CYCCNT")


def test_coresight_without_etm(run):
    boards.system_checks(run["extra"]["systeme"], {"ROM", "SCS", "DWT", "FPB", "ITM", "TPIU"}, None, "ARMv7-M")


def test_option_bytes(run):
    boards.option_bytes_checks(run["extra"]["option_bytes"], "STM32F1")
