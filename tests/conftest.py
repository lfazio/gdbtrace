import gc
import os
import shutil
import subprocess
import threading
import tkinter
import tkinter.font

import pytest

from gdbtrace.core.session import Session
from gdbtrace.core.target import QemuTarget, free_port

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = os.path.join(ROOT, "examples", "firmware")
ELF = os.path.join(FW, "demo.elf")
SVD = os.path.join(ROOT, "examples", "svd", "mps2-an385.svd")


def _main_thread_only(cls) -> None:
    """Les tests font tourner Tk par `update()`, jamais par `mainloop()` : un appel Tcl depuis
    un autre fil y attend jusqu'à une seconde un mainloop qui ne vient pas, puis échoue. Or le
    ramasse-miettes se déclenche dans n'importe quel fil (conversion du journal QEMU, décodage
    SWO, lecture d'un SVD) : chaque `__del__` d'un objet tkinter d'une vue ou d'une App
    détruite y coûtait une seconde, et ce fil restait bloqué des secondes, voire toute une
    session sur carte. Hors du thread principal, l'objet Tcl est laissé à l'interpréteur."""
    original = cls.__del__

    def __del__(self):
        if threading.current_thread() is threading.main_thread():
            original(self)
    cls.__del__ = __del__


for _cls in (tkinter.Variable, tkinter.Image, tkinter.font.Font):
    _main_thread_only(_cls)
try:  # images de ttkbootstrap (éléments des thèmes) : PhotoImage de Pillow, même piège
    from PIL import ImageTk as _ImageTk
    for _cls in (_ImageTk.PhotoImage, _ImageTk.BitmapImage):
        _main_thread_only(_cls)
except ImportError:
    pass

#: interpréteurs Tcl de toutes les fenêtres Tk des tests, gardés jusqu'à la fin du processus
_TCL_INTERPRETERS = []
_tk_init = tkinter.Tk.__init__


def _tk_init_kept(self, *args, **kw):
    """Une App fermée n'est plus retenue par ses `trace_add` (View.destroy) : le ramasse-miettes
    la reprend, et peut le faire dans un fil de travail (conversion du journal QEMU…) si ce fil
    la tenait encore quand le test l'a fermée. Le dernier objet qui tient son interpréteur Tcl
    (`Tk.tk`) le détruirait alors hors du thread qui l'a créé : Tcl s'arrête net (« Tcl_AsyncDelete:
    async handler deleted by the wrong thread », Fatal Python error: Aborted). Les interpréteurs
    sont donc gardés ici et détruits à la sortie, dans le thread principal."""
    _tk_init(self, *args, **kw)
    _TCL_INTERPRETERS.append(self.tk)


tkinter.Tk.__init__ = _tk_init_kept


@pytest.fixture(autouse=True)
def _collect_tk_garbage():
    """Ramasse-miettes dans le thread principal à la fin de chaque test, ses variables locales
    libérées (une App fermée par `close_app` y est encore tenue par le test) : ses objets
    tkinter y sont rendus à Tcl."""
    yield
    gc.collect()


def source_line(text: str, file: str = "main.c") -> int:
    """Numéro de la première ligne du firmware de démo contenant `text`."""
    with open(os.path.join(FW, file), encoding="utf-8") as fh:
        for i, line in enumerate(fh, 1):
            if text in line:
                return i
    raise LookupError(text)


FIB_LINE = source_line("uint32_t a = 0, b = 1;")  # première ligne exécutable de fib()

needs_qemu = pytest.mark.skipif(
    not (shutil.which("qemu-system-arm") and shutil.which("gdb-multiarch")),
    reason="qemu-system-arm / gdb-multiarch absents",
)


@pytest.fixture(scope="session")
def elf():
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("arm-none-eabi-gcc absent")
    subprocess.run(["make", "-s", "-C", FW], check=True)
    return ELF


@pytest.fixture
def session(elf):
    s = Session()
    s.connect(elf, QemuTarget(elf=elf, gdb_port=free_port()))
    yield s
    s.disconnect()


RTOS_DIR = os.path.join(ROOT, "examples", "freertos")
RTOS_ELF = os.path.join(RTOS_DIR, "freertos.elf")


@pytest.fixture(scope="session")
def rtos_elf():
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("arm-none-eabi-gcc absent")
    subprocess.run(["make", "-s", "-C", RTOS_DIR], check=True)
    return RTOS_ELF


@pytest.fixture
def rtos_session(rtos_elf):
    """Firmware FreeRTOS arrêté dans worker_step(), ordonnanceur démarré depuis ~0,3 s."""
    import time
    s = Session()
    s.connect(rtos_elf, QemuTarget(elf=rtos_elf, gdb_port=free_port()))
    s.go()
    time.sleep(0.3)
    s.halt()
    s.break_("worker_step", temporary=True)
    s.go()
    s.wait_stopped(5)
    yield s
    s.disconnect()


RTOS_M4F_ELF = os.path.join(RTOS_DIR, "freertos-m4f.elf")


@pytest.fixture(scope="session")
def rtos_m4f_elf(rtos_elf):
    """Démo FreeRTOS sur Cortex-M4F (QEMU mps2-an386), tâche « fpu » : construite avec
    freertos.elf (`make -C examples/freertos`)."""
    return RTOS_M4F_ELF


FPU_NAMES = [f"s{i}" for i in range(32)] + ["fpscr"]


def check_fpu_task(s, api, stop_at: str = "worker_step") -> None:
    """Contexte FPU d'une tâche suspendue (démos M4F, tâche « fpu », ../common/gdbtrace_fpu.c) :
    s0-s31 et FPSCR relevés quand la tâche est la courante, à l'appel bloquant
    (`gdbtrace_fpu_blocking`, s16-s31 chargés par gdbtrace_fpu_hold) ; une fois suspendue, son
    contexte sauvé (task_context, in_task) doit les rendre, et le RTOS les remettre à sa
    reprise (go_task : sp et pc calculés = réels)."""
    from gdbtrace.core import rtos
    b = s.break_("*gdbtrace_fpu_blocking")
    s.go()
    s.wait_stopped(10)
    s.delete_break(b.number)
    assert api.rtos().current.name == "fpu"
    held = s.read_registers_raw(FPU_NAMES)
    blocking = s.read_registers_raw(["pc"])["pc"]
    rounds = int(s.evaluate("gdbtrace_fpu_rounds"))
    assert float(s.evaluate("$s16")) == rounds + 4.0 and float(s.evaluate("$s31")) == rounds + 7.75
    # la tâche bloquée, un autre arrêt. Sous charge, le tick peut la préempter à la reprise
    # avant même le `blx` (frame 0 sur `blocking`, pas dans l'appel bloquant) : un Go de plus
    # la laisse l'exécuter et se bloquer (20 ms ; l'arrêt suivant vient en ~5 ms)
    for _ in range(3):
        b = s.break_(stop_at)
        s.go()
        s.wait_stopped(10)
        s.delete_break(b.number)
        assert int(s.evaluate("gdbtrace_fpu_rounds")) == rounds  # le même blocage
        t = api._find_task("fpu")
        assert not t.current
        regs, frames = rtos.task_context(s, api._rtos_layout(), t)
        funcs = [f.func for f in frames]
        hold = funcs.index("gdbtrace_fpu_round") - 1
        if not (hold == 0 and frames[0].pc == blocking):
            break
    assert {n: regs.get(n) for n in FPU_NAMES} == held
    # pile déroulée à travers gdbtrace_fpu_hold (assembleur, CFI) : sa frame se reconnaît à son
    # adresse de retour (blx r2), pas à son nom — sans DWARF à elle, gdb peut lui donner celui
    # d'une fonction retirée par --gc-sections dont la DWARF est restée à l'adresse 0 (Zephyr)
    assert frames[hold].pc == blocking + 2
    real = s.read_registers_raw(FPU_NAMES + ["pc", "sp"])
    with api.in_task("fpu"):
        assert s.read_registers_raw(FPU_NAMES) == held
        assert float(s.evaluate("$s16")) == rounds + 4.0
    assert s.read_registers_raw(FPU_NAMES + ["pc", "sp"]) == real
    # reprise : le RTOS remet le contexte que nous avons lu
    api.go_task("fpu")
    s.wait_stopped(10)
    assert api.rtos().current.name == "fpu"
    back = s.read_registers_raw(FPU_NAMES + ["pc", "sp"])
    assert (back["pc"], back["sp"]) == (regs["pc"], regs["sp"])
    assert {n: back[n] for n in FPU_NAMES} == held


FAULTS_DIR = os.path.join(ROOT, "examples", "faults")


@pytest.fixture(scope="session")
def faults_elfs():
    """Démo des fautes : {"m3": faults-m3.elf (mps2-an385), "m0": faults-m0.elf (microbit)}."""
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("arm-none-eabi-gcc absent")
    subprocess.run(["make", "-s", "-C", FAULTS_DIR], check=True)
    return {"m3": os.path.join(FAULTS_DIR, "faults-m3.elf"), "m0": os.path.join(FAULTS_DIR, "faults-m0.elf")}


TERMINAL_DIR = os.path.join(ROOT, "examples", "terminal")


@pytest.fixture(scope="session")
def terminal_elf():
    """Démo de la vue Terminal (semihosting, RTT), Cortex-M3 sous QEMU mps2-an385."""
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("arm-none-eabi-gcc absent")
    subprocess.run(["make", "-s", "-C", TERMINAL_DIR], check=True)
    return os.path.join(TERMINAL_DIR, "terminal.elf")


M0_DIR = os.path.join(ROOT, "examples", "m0plus")
M0_ELF = os.path.join(M0_DIR, "demo.elf")


@pytest.fixture(scope="session")
def m0_elf():
    """Démo compilée pour Cortex-M0+ (ARMv6-M), pour QEMU `-M microbit`."""
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("arm-none-eabi-gcc absent")
    subprocess.run(["make", "-s", "-C", M0_DIR], check=True)
    return M0_ELF


@pytest.fixture(scope="session")
def m0_path(tmp_path_factory, m0_elf):
    """Chemin d'exécution réel de la démo M0+ sous QEMU microbit : (CodeImage, événements)."""
    if not shutil.which("qemu-system-arm"):
        pytest.skip("QEMU absent")
    pytest.importorskip("capstone")
    from gdbtrace.trace.etm import qemu_log as ql
    from gdbtrace.trace.etm.image import CodeImage
    count = 250_000
    log = str(tmp_path_factory.mktemp("qemu") / "m0.log")
    ql.record(m0_elf, 60, log, machine="microbit", instructions=count)
    events = ql.head(ql.parse_file(log), count)
    assert len(ql.steps(events)) == count, "m0 : journal QEMU trop court"
    return CodeImage(m0_elf), events


@pytest.fixture(scope="session")
def qemu_paths(tmp_path_factory, elf, rtos_elf):
    """Chemins d'exécution réels (journal QEMU instruction par instruction) des deux
    firmwares de démo, enregistrés une fois par session : {nom: (CodeImage, événements)}.

    Longueur fixée en instructions, pas en secondes : les seuils des tests (appels de
    `delay`, de `prvTaskCheckFreeStackSpace`…) ne dépendent plus de la charge de la machine.
    ~44 appels de `delay` en bare-metal, ~16 de `prvTaskCheckFreeStackSpace` sous FreeRTOS."""
    if not shutil.which("qemu-system-arm"):
        pytest.skip("QEMU absent")
    pytest.importorskip("capstone")
    from gdbtrace.trace.etm import qemu_log as ql
    from gdbtrace.trace.etm.image import CodeImage
    out = {}
    for name, path, count in (("bare", elf, 250_000), ("rtos", rtos_elf, 700_000)):
        log = str(tmp_path_factory.mktemp("qemu") / f"{name}.log")
        ql.record(path, 60, log, instructions=count)
        events = ql.head(ql.parse_file(log), count)
        assert len(ql.steps(events)) == count, f"{name} : journal QEMU trop court"
        out[name] = (CodeImage(path), events)
    return out


# ---------------------------------------------------------------------- cartes de test
def pytest_addoption(parser):
    parser.addoption("--boards", choices=("auto", "require", "skip"), default="auto",
                     help="tests sur cartes : auto (ignorés si la carte est absente), require "
                          "(carte absente = échec, pour une release), skip")


def board_serial(request, spec):
    """Sonde de la carte `spec` (tests/boards.py), selon --boards."""
    import boards
    mode = request.config.getoption("--boards")
    if mode == "skip":
        pytest.skip("tests sur cartes désactivés (--boards=skip)")
    serial = boards.find_board(spec)
    if serial is None:
        probe = "CMSIS-DAP (debugprobe)" if spec.probe == "cmsis-dap" else "ST-LINK"
        msg = f"{spec.name} non branchée (sonde {probe} + {spec.openocd_cfg}, ou {spec.env})"
        if mode == "require":
            pytest.fail(msg)
        pytest.skip(msg)
    return serial
