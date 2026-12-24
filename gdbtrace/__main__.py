"""Point d'entrée : python -m gdbtrace firmware.elf [--qemu | --openocd CFG... | --stlink [SN]
| --remote HOST:PORT | --native].

Programme natif (`--native`, ou automatiquement pour un ELF qui n'est ni ARM ni RISC-V) :
exécuté sous gdb lui-même, arrêté au début de `main` ; `--args` lui passe ses arguments. Un ELF
RISC-V va sous QEMU (`qemu-system-riscv32 -M virt -bios none`, core/arch.py).

Programmation : `--program [ELF]` écrit l'ELF dans la cible à la connexion (reset, load,
vérification, reset) ; avec `--batch` et sans script, gdbtrace programme puis quitte
(code de retour 1 si la vérification échoue), `--go` laisse alors le programme tourner.

Configuration : `--config FICHIER.yaml` (core/config.py) donne la base de la session ; les
options de la ligne de commande l'emportent (une liste s'ajoute à la sienne, un serveur
remplace le sien).
"""
from __future__ import annotations

import argparse
import os
import shlex
import sys

from .core.target import (NativeRemoteTarget, NativeTarget, OpenOcdTarget, QemuTarget,
                          RemoteTarget, StLinkTarget, free_port)


def is_native_elf(elf: str) -> bool:
    """ELF d'une autre architecture qu'ARM et RISC-V (x86-64, AArch64…) : un programme natif."""
    from .core.arch import NATIVE, elf_arch
    try:
        return elf_arch(elf) == NATIVE
    except Exception:  # noqa: BLE001 - illisible : on garde la cible par défaut
        return False


def build_target(args, elf: str) -> object:
    explicit = args.qemu or args.openocd is not None or args.remote or args.stlink is not None
    if args.pid:
        return NativeTarget(attach_pid=args.pid, non_stop=args.non_stop)
    if args.native or (not explicit and is_native_elf(elf)):
        return NativeTarget(args=shlex.split(args.args or ""), non_stop=args.non_stop,
                            cwd=os.path.abspath(args.cwd) if args.cwd else None)
    if args.remote and (args.native or is_native_elf(elf)):   # programme natif, gdbserver
        host, _, port = args.remote.rpartition(":")
        return NativeRemoteTarget(host=host or "127.0.0.1", gdb_port=int(port),
                                  args=shlex.split(args.args or ""), cwd=args.cwd,
                                  exec_file=args.remote_exec, non_stop=args.non_stop)
    if args.remote:
        host, _, port = args.remote.rpartition(":")
        t = RemoteTarget(host=host or "127.0.0.1", gdb_port=int(port))
        if args.tcl:
            thost, _, tport = args.tcl.rpartition(":")
            t.tcl_host, t.tcl_port = thost or t.host, int(tport)
        return t
    if args.stlink is not None:
        swo = bool(args.swo_config or args.var_trace)       # SWO servi par la sonde (-z)
        return StLinkTarget(serial=args.stlink or None, apid=args.stlink_ap, ram_boot=args.ram_boot,
                            gdb_port=args.gdb_port or 0, swo_port=free_port() if swo else 0,
                            cpu_hz=args.cpu_hz, swo_hz=args.swo_hz)
    if args.openocd is not None:
        return OpenOcdTarget(configs=args.openocd or ["board/st_nucleo_f4.cfg"],
                             gdb_port=args.gdb_port or 3333, rtos=args.rtos,
                             openocd=args.openocd_bin or "openocd")
    from .core.arch import elf_arch, qemu_for
    try:
        arch = elf_arch(elf)
    except Exception:  # noqa: BLE001 - ELF illisible : QEMU le dira
        arch = "cortex-m"
    qemu, machine, _extra = qemu_for(arch)
    return QemuTarget(elf=os.path.abspath(elf), machine=args.machine or machine, qemu=qemu, arch=arch,
                      gdb_port=args.gdb_port or free_port(), etm_sim=args.etm_sim,
                      mtb_sim=mtb_sim_size(args, elf), mtb_autohalt=args.mtb_autohalt,
                      semihosting_port=free_port() if args.semihosting else 0,
                      loads=[os.path.abspath(f) for f in args.qemu_load])


def add_core_traces(core_set, trace, log=print) -> None:
    """Trace d'instructions de chaque autre cœur (--core), flux 3, 4… du même funnel : sous
    QEMU, le CPU d'un processus du même serveur (indice N - 1) ; sur matériel, l'ETM d'un cœur
    d'un autre serveur gdb, programmé sans toucher au TPIU. Commun au batch et au GUI."""
    if core_set is None or trace.etm is None:
        return
    from .core.symbols import SymbolTable
    for k, core in enumerate(core_set.cores[1:], start=1):
        if core.name in trace.core_traces:
            continue
        sid = 2 + k
        cpu = core.process - 1 if core.process is not None else None
        if trace.etm_sim is not None and cpu is None:
            log(f"cœur {core.name} : pas de trace simulée (autre serveur gdb, son propre QEMU)")
            continue
        if trace.etm_sim is None and trace.session is None and trace.etm_cfg is None:
            continue                             # pas de capture de trace d'instructions
        trace.add_core_trace(core.name, core.elf, SymbolTable(core.elf), sid, cpu)
        log(f"cœur {core.name} : trace d'instructions, ID {sid}"
            + (f" (CPU {cpu} de QEMU)" if cpu is not None else ""))
        if trace.etm_cfg is not None and core.own_session and core.session.state == "stopped":
            try:
                for line in trace.configure_core_etm(core.name, core.session):
                    log(line)
            except Exception as exc:  # noqa: BLE001 - ETM absent ou refusé : dit
                log(f"cœur {core.name} : ETM non programmé : {exc}")


def mtb_sim_size(args, elf: str) -> int | None:
    """Taille du tampon de la MTB simulée : `--mtb-sim N` (0 : illimité), sinon celle du
    tampon réservé par le firmware (symbole `__mtb_buffer__`...), sinon 1 Ko ; None sans
    MTB simulée."""
    if args.mtb_sim is None:
        return None
    if args.mtb_sim >= 0:
        return args.mtb_sim
    from .core.symbols import SymbolTable
    from .trace.mtb_capture import DEFAULT_SIZE, buffer_from_symbols
    found = buffer_from_symbols(SymbolTable(os.path.abspath(elf)))
    return found[1] if found else DEFAULT_SIZE


def int_auto(text: str) -> int:
    return int(text, 0)


def _print_action(kind: str, data: dict) -> None:
    """--batch : messages des breakpoints à action sur stdout, leurs erreurs sur stderr."""
    if kind == "output" and data.get("stream") == "action":
        print(data.get("text", ""), end="", flush=True,
              file=sys.stderr if data.get("error") else sys.stdout)


def setup_terminal(args, term, session, target, live, symbols, log=print) -> None:
    """Vue Terminal, après la connexion : semihosting (`--semihosting`, servi par QEMU ou
    OpenOCD sur une socket) et RTT (`--rtt`, bloc de contrôle lu par le canal mémoire en
    marche, par gdb à l'arrêt). Commun au mode --batch et au GUI."""
    from .core.target import OpenOcdTarget
    from .core.terminal import RTT_SYMBOL, RttChannel, TcpSource
    term.close()
    term.stopped_io = (session.read_memory, session.write_memory)
    term.live_io = (live.read, live.write) if live is not None and live.can_write else None
    term.is_running = lambda: session.state == "running"
    if args.semihosting:
        if isinstance(target, QemuTarget) and target.semihosting_port:
            term.sources.append(TcpSource(term, target.host, target.semihosting_port, "semihosting"))
            log(f"semihosting : servi par QEMU (port {target.semihosting_port})")
        elif isinstance(target, OpenOcdTarget):
            port = free_port()
            session.monitor("arm semihosting enable")
            session.monitor(f"arm semihosting_redirect tcp {port}")
            term.sources.append(TcpSource(term, target.host, port, "semihosting"))
            log(f"semihosting : servi par OpenOCD (port {port})")
        else:
            log("semihosting : ce serveur ne le sert pas sur une socket (QEMU, OpenOCD seulement)")
    if args.rtt:
        if args.rtt == "auto":
            found = symbols.objects.get(RTT_SYMBOL) if symbols is not None else None
            if found is None:
                log(f"RTT : pas de bloc de contrôle {RTT_SYMBOL} dans l'ELF (--rtt ADRESSE)")
                return
            addr = found[0]
        else:
            addr = int(args.rtt, 0)
        term.rtt = RttChannel(addr)
        how = "lu en marche par le canal mémoire" if term.live_io else \
            "lu aux arrêts seulement (le canal mémoire de ce serveur n'écrit pas)"
        log(f"RTT : bloc de contrôle à {addr:#x}, {how}")


def setup_trace(args, trace, session, target, log=print) -> None:
    """Options de trace, après la connexion (cible arrêtée) : programmation de la cible puis
    démarrage des captures. Commun au mode --batch (`log` = print) et au GUI (console)."""
    if getattr(args, "task_hook", None):     # écrivain du journal des tâches (trace par tâche)
        log(trace.set_task_hook(args.task_hook))
    if getattr(args, "trace_record", None):  # avant le démarrage des captures
        trace.set_record(args.trace_record, getattr(session, "elf", None))
        log(f"capture enregistrée dans {args.trace_record} (index : {args.trace_record}.idx)")
    if args.etm_filter or args.etm_start or args.etm_stop:   # avant la programmation de l'ETM
        for line in trace.set_etm_filter(args.etm_filter, args.etm_start, args.etm_stop, session):
            log(line)
    for spec in args.snoop:              # variables échantillonnées par le canal mémoire
        expr, sep, ms = spec.rpartition("@")
        if not (sep and ms.isdigit() and expr):
            expr, ms = spec, "10"
        try:
            for line in trace.snoop(session, expr, int(ms)):
                log(line)
        except (RuntimeError, ValueError) as exc:
            log(f"--snoop {spec} : {exc}")
    for spec in args.var_trace:          # trace de données du DWT, avant le début des captures
        expr, _, mode = spec.rpartition(":") if ":" in spec else (spec, "", "")
        access, _, pc = mode.partition("+")
        for line in trace.trace_variable(session, expr, access or "write", pc == "pc",
                                         cpu_hz=args.cpu_hz):
            log(line)
    if args.etm_config and args.etm_port == "swo":      # ETM + ITM formatés sur le SWO
        for line in trace.start_etm_swo(session, target, args.cpu_hz, args.swo_hz,
                                         stall=args.etm_stall, stm32=args.stm32,
                                         port=args.swo_port, swo=args.swo, swo_file=args.swo_file,
                                         cycle_accurate=args.etm_cycle_accurate,
                                         timestamps=args.etm_timestamps):
            log(line)
    else:
        if args.swo_config:
            from .trace.config import SwoConfig
            cfg = SwoConfig(cpu_hz=args.cpu_hz, swo_hz=args.swo_hz, ports=0xFFFFFFFF)
            for line in trace.configure_target(cfg, session, target, args.swo_port):
                log(line)
        if args.swo:
            host, _, port = args.swo.rpartition(":")
            trace.start_tcp(host or "127.0.0.1", int(port), args.swo_formatter)
            log(f"capture SWO TCP {args.swo} démarrée")
        elif args.swo_file:
            trace.start_file(args.swo_file, args.swo_formatter)
            log(f"capture SWO rejouée : {args.swo_file}")
        if args.etm_config and args.etm_port == "etr":    # ETM écrit en RAM par l'ETR (STM32N6)
            live = None if args.etr_at_stop else target.live_memory()
            for line in trace.start_etm_tmc(session, etr_buffer(args), stall=args.etm_stall,
                                            cycle_accurate=args.etm_cycle_accurate,
                                            timestamps=args.etm_timestamps, live=live):
                log(line)
        elif args.etm_config and args.etm_port == "probe":  # port de la RP2350, sonde debugprobe
            for line in trace.start_etm_tmc(session, stall=args.etm_stall,
                                            cycle_accurate=args.etm_cycle_accurate,
                                            timestamps=args.etm_timestamps,
                                            probe=args.trace_probe or "", width=args.etm_width):
                log(line)
        elif args.etm_config:
            from .trace.etm.config import EtmConfig
            cfg = EtmConfig(port_width=args.etm_width, stm32=args.stm32, stall=args.etm_stall,
                            cycle_accurate=args.etm_cycle_accurate, timestamps=args.etm_timestamps)
            for line in trace.configure_etm(cfg, session):
                log(line)
    if args.mtb_probe:
        from .trace.coresight import CORE_ROOTS, ROM_ROOTS, describe, walk
        comps = walk(session.read_memory, CORE_ROOTS + ROM_ROOTS[1:])
        log("Composants CoreSight :" if comps else "Aucune table ROM CoreSight lisible")
        for line in describe(comps):
            log(f"  {line}")
    if args.mtb is not None:
        setup_mtb(args, trace, session, log)
    if args.trace:                       # port parallèle : formateur TPIU, ETM + ITM
        host, _, port = args.trace.rpartition(":")
        trace.start_tcp(host or "127.0.0.1", int(port), formatter=True)
        log(f"capture de trace TCP {args.trace} démarrée")
    elif args.trace_file:
        from .trace.record import index_path
        if os.path.exists(index_path(args.trace_file)):  # capture enregistrée par GdbTrace
            rec = trace.replay_recording(args.trace_file)
            dur = rec.duration()
            log(f"capture enregistrée relue : {args.trace_file} ({rec.kind}, {rec.size >> 10} Ko"
                + (f", {dur:.1f} s" if dur is not None else "") + ")")
        else:
            trace.start_file(args.trace_file, formatter=True)
            log(f"capture de trace rejouée : {args.trace_file}")



def etr_buffer(args) -> tuple[int, int] | None:
    """--etr-buffer ADRESSE:TAILLE, sinon None (tampon réservé par le firmware)."""
    if not args.etr_buffer:
        return None
    addr, _, size = args.etr_buffer.partition(":")
    return int(addr, 0), int(size, 0)


def setup_mtb(args, trace, session, log=print) -> None:
    """--mtb : registres (auto-détection ou adresse), tampon (option ou symbole), programmation."""
    from .trace.mtb import find_mtb
    from .trace.mtb_capture import buffer_from_symbols, describe
    base = find_mtb(session.read_u32) if args.mtb == "auto" else int(args.mtb, 0)
    if base is None:
        raise RuntimeError("MTB introuvable (ni dans les tables ROM CoreSight, ni aux adresses "
                           "connues) : la puce en a-t-elle une ? Sinon --mtb ADRESSE ; voir --mtb-probe")
    if args.mtb_buffer:
        addr, _, size = args.mtb_buffer.partition(":")
        buffer = (int(addr, 0), int(size, 0))
    else:
        buffer = buffer_from_symbols(trace.etm.symbols if trace.etm is not None else None)
        if buffer is None:
            raise RuntimeError("tampon MTB : réserver un tableau `__mtb_buffer__` aligné sur sa "
                               "taille dans le firmware, ou --mtb-buffer ADRESSE:TAILLE")
    log(describe(base, trace.setup_mtb(session, base, *buffer, autohalt=args.mtb_autohalt)))


def chip_core_warning(chip, trace) -> str | None:
    """Le cœur que décrit le pack (Dcore) n'est pas celui qui répond (CPUID) : dit."""
    if chip is None or not chip.core or trace.core is None:
        return None
    seen = trace.core_name or ""
    want = chip.core.replace("Cortex-", "").upper()
    if want and want != seen.replace("Cortex-", "").upper():
        return (f"attention : le pack décrit {chip.name} avec un {chip.core}, la cible répond "
                f"{seen} (CPUID) : autre puce, ou mauvais --device ?")
    return None


def build_flash_loaders(args, session, device=None) -> list:
    """Chargeurs de flash des options (`--flash-loader`, `--flash-ram`) pour cette session :
    `session.flash_loaders`. `device` : la puce du CMSIS-Pack (`--flash-loader pack`)."""
    from .core.flashalgo import FlashAlgoError, FlashLoader, find_external_loader, load_algo, parse_ram
    ram = parse_ram(args.flash_ram) if args.flash_ram else None
    loaders = []
    for spec in args.flash_loader:
        if spec == "pack":
            if device is None:
                raise FlashAlgoError("--flash-loader pack : aucune puce de CMSIS-Pack (--pack, --device)")
            loaders += device.flash_loaders(session, ram)
            continue
        path = spec if os.path.isfile(spec) else None
        if path is None and os.sep not in spec and "/" not in spec:
            path = find_external_loader(spec)
        if path is None:
            raise FlashAlgoError(f"chargeur de flash introuvable : {spec} (fichier, ou nom d'un chargeur "
                                 "du dossier ExternalLoader de STM32CubeProgrammer)")
        loaders.append(FlashLoader(session, load_algo(path), ram, clock=args.cpu_hz))
    session.flash_loaders = loaders
    return loaders


class BatchSession:
    """Session sans interface : mode `--batch`, serveur MCP (`gdbtrace.mcp`). Connexion,
    programmation (`program`), décodage de la trace, objet `gdbtrace` (`api`) ; `setup()`
    met en route les captures demandées, `close()` ferme tout. `log` : où vont les messages ;
    `on_event` : abonné aux événements de la session (défaut : messages des actions) ;
    `config` : configuration de session (`gdbtrace.config`)."""

    def __init__(self, args, elf: str, target, load, program: bool, verify: bool, log=print,
                 on_event=_print_action, config=None):
        from .core import svd
        from .core.scripting import ScriptAPI
        from .core.session import Session
        from .core.symbols import SymbolTable
        from .trace.manager import TraceManager
        self.args, self.elf, self.target, self.log = args, elf, target, log
        device = svd.parse(args.svd) if args.svd else None
        self.s = s = Session(args.gdb)
        s.on_event(on_event)
        self.live = None
        self.trace = TraceManager(on_error=log)
        self.chip = getattr(args, "chip", None)  # CMSIS-Pack (--device)
        if self.chip is not None:
            log(f"puce : {self.chip.title}")
        for ld in build_flash_loaders(args, s, self.chip):   # avant la programmation
            log(f"chargeur de flash : {ld.describe()}")
        try:
            s.connect(elf, target, load)
        except BaseException:
            s.disconnect()
            raise
        self.rc = 0
        if program:
            from .core.memtools import is_image
            image = args.program if args.program and is_image(args.program) else elf
            res = s.program(image, verify)
            log(res.summary())
            self.rc = 1 if res.mismatched else 0
        for spec in args.add_symbols:            # bootloader, image non sécurisée…
            from .core.memtools import split_address
            path, offset = split_address(spec)
            s.add_symbols(path, offset or 0)
        self.cores = None
        if args.core:                            # autres cœurs : processus du serveur ou autre serveur
            from .core.cores import CoreSet, parse_core
            self.cores = CoreSet.build(s, [parse_core(c) for c in args.core], args.gdb, log)
        self.live = live = target.live_memory()
        trace = self.trace
        trace.live = live                        # SNOOPer
        self.symbols = symbols = SymbolTable(elf, s.extra_symbols)
        msg = None
        if not target.native:                    # trace d'instructions : Cortex-M et RISC-V
            msg = trace.setup_etm(elf, symbols, cycle_accurate=args.etm_cycle_accurate)
            trace.detect_core(s)                 # ARMv6-M : ni ITM ni ETM, refusés clairement
            if not s.riscv:                      # RISC-V : ni CoreSight, ni ETM
                trace.discover(s)                # tables ROM : ETM présent ou non, sa version
                for line in trace.discover_log:  # CTI laissés armés
                    log(line)
                warning = chip_core_warning(self.chip, trace)
                if warning:
                    log(warning)
                if trace.etm is not None:
                    trace.detect_etm(s)          # ETMv3 (M3/M4) ou ETMv4 (M7)
        if args.etm_sim or args.mtb_sim is not None:
            if msg:
                log(msg)
            elif args.mtb_sim is not None:
                trace.enable_mtb_sim(live, target.mtb_sim, s, autohalt=args.mtb_autohalt)
                trace.attach_session(s)
            else:
                trace.enable_qemu_sim(live)
                trace.attach_session(s)
        self.api = api = ScriptAPI(s, live, device)
        from .trace.replay import ReplayManager
        self.replay = ReplayManager(trace)
        if not target.native and not s.riscv:    # Unicorn : Thumb seulement
            self.replay.attach(s, elf, [p for p, _o in s.extra_symbols])
            api.replay.manager = self.replay
        api.chip = self.chip
        api.trace = trace
        api.symbols = symbols
        api.cpu_hz = args.cpu_hz
        api.core_set = self.cores
        api.on_program = lambda e: trace.retarget(e, api._symbols(), args.etm_cycle_accurate)
        api._config = config.data if config is not None else None

    def setup(self) -> None:
        """Captures de trace demandées par les options, couvertures à fusionner, arrêt sur
        faute, terminal (semihosting, RTT)."""
        setup_trace(self.args, self.trace, self.s, self.target, self.log)
        add_core_traces(self.cores, self.trace, self.log)      # autres cœurs : leur trace
        if self.args.semihosting or self.args.rtt:
            setup_terminal(self.args, self.api.term, self.s, self.target, self.live, self.symbols, self.log)
        if self.args.break_on_fault and not self.target.native:
            self.log(self.api.break_on_fault())
        if self.args.replay and self.api.replay.manager is not None:
            self.log(self.replay.enable())
        for path in self.args.coverage_merge:
            self.api.cov.load(path)

    def close(self, leave_running: bool = False) -> None:
        try:
            self.api.term.close()
            self.trace.close()
            if self.live:
                self.live.close()
            if self.cores is not None:
                self.cores.close(halt=not leave_running)
        finally:
            self.s.disconnect(halt=not leave_running)


def build_parser() -> argparse.ArgumentParser:
    """Options de la ligne de commande (aussi utilisées par les tests du GUI)."""
    p = argparse.ArgumentParser(prog="gdbtrace", description="GdbTrace : débogueur Cortex-M (et programmes natifs) sur gdb")
    p.add_argument("elf", nargs="?",
                   help="firmware ELF avec symboles DWARF (facultatif en GUI : Fichier › Programmer un ELF…)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--qemu", action="store_true", help="cible QEMU (défaut)")
    g.add_argument("--openocd", nargs="*", metavar="CFG",
                   help="lancer OpenOCD avec ces fichiers -f (ex. board/st_nucleo_f4.cfg)")
    g.add_argument("--stlink", nargs="?", const="", metavar="SN",
                   help="ST-LINK_gdbserver (STM32CubeIDE / CubeCLT), sonde de numéro de série SN "
                        "(à donner si plusieurs sondes sont branchées) ; mémoire en direct par "
                        "un relais RSP")
    g.add_argument("--remote", metavar="HOST:PORT", help="serveur gdb déjà lancé (J-Link, pyOCD...)")
    g.add_argument("--native", action="store_true",
                   help="programme natif (hôte) exécuté sous gdb, arrêté au début de main "
                        "(par défaut pour un ELF qui n'est pas ARM)")
    g.add_argument("--pid", type=int, metavar="PID",
                   help="s'attacher à un programme natif déjà lancé (ELF par défaut : /proc/PID/exe) ; "
                        "à la fin, il est détaché et continue")
    p.add_argument("--args", metavar="'A B…'", help="programme natif : ses arguments (syntaxe shell)")
    p.add_argument("--cwd", metavar="DOSSIER", help="programme natif : son répertoire de travail")
    p.add_argument("--non-stop", action="store_true",
                   help="programme natif : mode non-stop de gdb (un thread s'arrête et repart seul, "
                        "les autres continuent ; vue Threads, clic droit)")
    p.add_argument("--remote-exec", metavar="CHEMIN",
                   help="programme natif servi par gdbserver --multi (--remote) : son chemin côté "
                        "serveur (défaut : celui de l'ELF)")
    p.add_argument("--tcl", metavar="HOST:PORT",
                   help="avec --remote : port TCL d'un OpenOCD lancé à part (mémoire en direct)")
    p.add_argument("--stlink-ap", type=int, default=0, metavar="N",
                   help="avec --stlink : port d'accès du cœur (STM32N6 : 1)")
    p.add_argument("--ram-boot", action="store_true",
                   help="avec --stlink : image exécutée en RAM (STM32N6, démarrage de développement) : "
                        "reset système, chargement, sp / pc pris dans sa table des vecteurs")
    p.add_argument("--svd", metavar="FICHIER", help="description CMSIS-SVD des périphériques")
    p.add_argument("--device", metavar="NOM",
                   help="puce décrite par son CMSIS-Pack (STM32F446RE…) : SVD, mémoires, algorithmes "
                        "de flash (--flash-loader pack) ; cherchée dans --pack, sinon dans les packs "
                        "installés (CMSIS_PACK_ROOT, ~/.cache/arm/packs)")
    p.add_argument("--pack", metavar="FICHIER",
                   help="CMSIS-Pack de la puce : fichier .pack, .pdsc, ou son dossier ; avec --device")
    p.add_argument("--rtos", nargs="?", const="auto", metavar="TYPE",
                   help="avec --openocd : support RTOS d'OpenOCD (tâches vues comme threads gdb)")
    p.add_argument("--openocd-bin", metavar="CHEMIN",
                   help="avec --openocd : l'exécutable d'OpenOCD (défaut : openocd du PATH ; RP2350 : "
                        "celui de Raspberry Pi)")
    t = p.add_argument_group("trace SWO/ITM")
    t.add_argument("--swo", metavar="HOST:PORT", help="capture SWO servie en TCP (OpenOCD, Orbuculum, J-Link)")
    t.add_argument("--swo-file", metavar="FICHIER", help="rejouer une capture SWO brute")
    t.add_argument("--swo-formatter", action="store_true", help="flux SWO avec formateur TPIU")
    t.add_argument("--swo-config", action="store_true",
                   help="programmer ITM/DWT/TPIU à la connexion (+ TPIU d'OpenOCD et capture)")
    t.add_argument("--cpu-hz", type=int, default=25_000_000, help="fréquence du cœur (Hz)")
    t.add_argument("--swo-hz", type=int, default=2_000_000, help="débit SWO (Hz)")
    t.add_argument("--swo-port", type=int, default=3443, help="port TCP du SWO servi par OpenOCD")
    t.add_argument("--var-trace", action="append", default=[], metavar="EXPR[:ACCÈS]",
                   help="trace de données du DWT : valeur d'une globale à chaque accès ; ACCÈS = "
                        "write (défaut), read, rw, suivi de +pc pour le PC (ex. counter:rw+pc) ; "
                        "répétable ; avec une capture SWO ou de trace")
    e = p.add_argument_group("trace d'instructions ETM")
    e.add_argument("--etm-sim", action="store_true",
                   help="QEMU : ETM simulé (journal d'exécution converti en trace ETMv3 à chaque arrêt)")
    e.add_argument("--trace", metavar="HOST:PORT",
                   help="flux TPIU brut formaté (ETM + ITM) servi en TCP (ex. par Orbuculum)")
    e.add_argument("--trace-file", metavar="FICHIER",
                   help="rejouer une capture TPIU formatée, ou une capture enregistrée par --trace-record (son index dit la source : SWO, TPIU, ETR)")
    e.add_argument("--trace-record", metavar="FICHIER",
                   help="enregistrer la capture (SWO, TPIU, ETR) sur disque : flux brut écrit en continu, index horodaté (FICHIER.idx) ; couverture et timing de toute la trace calculés au fil du décodage ; relecture par --trace-file")
    e.add_argument("--etm-config", action="store_true",
                   help="programmer l'ETM et le TPIU parallèle à la connexion")
    e.add_argument("--etm-cycle-accurate", action="store_true",
                   help="trace ETM cycle-accurate (durées mesurées pour l'analyse temporelle, ~8× plus de trace)")
    e.add_argument("--etm-timestamps", action="store_true",
                   help="horodatage de la trace ETM (compteur de temps global de la puce, aux "
                        "synchronisations) : marques « horodatage » dans Trace.List")
    e.add_argument("--etm-width", type=int, default=4, choices=(1, 2, 4), help="largeur du port de trace")
    e.add_argument("--etm-port", choices=("parallel", "swo", "etr", "probe"), default="parallel",
                   help="sortie de l'ETM : port de trace parallèle (sonde de trace), broche SWO "
                        "(formateur TPIU, capturée par la sonde de débogage via OpenOCD ; "
                        "faible débit, voir --cpu-hz / --swo-hz), ETR (tampon en RAM écrit par "
                        "la puce, lu à chaque arrêt ; STM32N6 ; FIFO de capture sur une RP2350) ou "
                        "probe (port de 4 bits d'une RP2350 capturé par une sonde debugprobe, lu à "
                        "chaque arrêt)")
    e.add_argument("--trace-probe", metavar="SÉRIE",
                   help="avec --etm-port probe : numéro de série de la sonde debugprobe qui capture "
                        "le port de trace (par défaut, la seule branchée)")
    e.add_argument("--etr-at-stop", action="store_true",
                   help="avec --etm-port etr : lire le tampon seulement à l'arrêt (par défaut, il est "
                        "lu en continu cible en marche par le canal mémoire, s'il y en a un)")
    e.add_argument("--etr-buffer", metavar="ADRESSE:TAILLE",
                   help="avec --etm-port etr : tampon de l'ETR en RAM ; par défaut le symbole "
                        "__etr_buffer__ du firmware")
    e.add_argument("--etm-stall", action="store_true",
                   help="ralentir le cœur plutôt que perdre de la trace quand la FIFO de l'ETM se "
                        "remplit (indispensable par SWO sur un cœur rapide)")
    e.add_argument("--stm32", action="store_true", help="activer les broches de trace (DBGMCU_CR des STM32)")
    e.add_argument("--etm-filter", action="append", default=[], metavar="PLAGE",
                   help="ne tracer que cette plage : fonction (fib), fichier (main.c) ou adresses "
                        "(0x100-0x200, 0x100+64) ; répétable")
    e.add_argument("--etm-start", action="append", default=[], metavar="LIEU",
                   help="démarrer la trace en exécutant ce lieu (fonction, fichier.c:ligne, adresse)")
    e.add_argument("--etm-stop", action="append", default=[], metavar="LIEU",
                   help="arrêter la trace après ce lieu")
    m = p.add_argument_group("trace MTB (Cortex-M0+)")
    m.add_argument("--mtb", nargs="?", const="auto", metavar="ADRESSE",
                   help="activer la MTB de la cible (registres trouvés par les tables ROM CoreSight, "
                        "ou à ADRESSE) ; tampon lu et remis à zéro à chaque arrêt")
    m.add_argument("--mtb-buffer", metavar="ADRESSE:TAILLE",
                   help="tampon de la MTB en SRAM (aligné sur sa taille) ; par défaut le symbole "
                        "__mtb_buffer__ / mtb_buffer / __MTB_BUFFER du firmware")
    m.add_argument("--mtb-sim", nargs="?", const=-1, type=int_auto, metavar="TAILLE",
                   help="QEMU : MTB simulée, tampon de TAILLE octets (défaut : celui du firmware, "
                        "sinon 1024 ; 0 : illimité, toute l'exécution) ; ex. avec --machine microbit "
                        "et examples/m0plus")
    m.add_argument("--mtb-autohalt", action="store_true",
                   help="avec --mtb ou --mtb-sim : la MTB arrête le cœur à chaque tampon plein, "
                        "GdbTrace le vide et relance (arrêts invisibles) : trace complète, cible "
                        "ralentie ; préférer un tampon de 4 à 8 Ko")
    m.add_argument("--replay", action="store_true",
                   help="retour arrière : instantané (registres, .data, .bss, pile) à chaque reprise, "
                        "puis registres et mémoire à toute position de la trace d'instructions, "
                        "rejoués par Unicorn (pip install unicorn ; sans lui, la position seulement)")
    m.add_argument("--mtb-probe", action="store_true",
                   help="lister les composants CoreSight de la cible (MTB, ETM, TPIU...) à la connexion")
    t.add_argument("--snoop", action="append", default=[], metavar="EXPR[@MS]",
                   help="variable échantillonnée par le canal mémoire, sans trace (défaut toutes les "
                        "10 ms) ; vue Variables tracées ; répétable")
    t.add_argument("--task-hook", metavar="FONCTION",
                   help="trace par tâche : fonction du firmware qui écrit une entrée du journal "
                        "gdbtrace_task_log par changement de tâche (défaut : gdbtrace_task_log_write, "
                        "examples/common/gdbtrace_task_log.c)")
    tm = p.add_argument_group("terminal (vue Terminal)")
    tm.add_argument("--semihosting", action="store_true",
                    help="semihosting du programme (BKPT 0xAB) servi par QEMU ou OpenOCD, dans la vue Terminal")
    tm.add_argument("--rtt", nargs="?", const="auto", metavar="ADRESSE",
                    help="RTT : bloc de contrôle « SEGGER RTT » (défaut : le symbole _SEGGER_RTT), lu en "
                         "marche par le canal mémoire, dans la vue Terminal")
    p.add_argument("--machine", help="machine QEMU (défaut : mps2-an385 pour un ELF ARM, virt pour "
                                     "un ELF RISC-V)")
    p.add_argument("--qemu-load", action="append", default=[], metavar="ELF",
                   help="QEMU : autre image chargée avec l'ELF (-device loader), rechargée à chaque "
                        "reset : image non sécurisée d'une démo TrustZone, bootloader… ; ses symboles "
                        "par --add-symbols ; répétable")
    p.add_argument("--gdb", default="gdb-multiarch", help="exécutable gdb")
    p.add_argument("--gdb-port", type=int, default=0)
    p.add_argument("--no-load", action="store_true", help="ne pas flasher l'ELF à la connexion")
    g2 = p.add_argument_group("programmation")
    g2.add_argument("--program", nargs="?", const="", metavar="ELF",
                    help="programmer l'ELF dans la cible à la connexion : reset, écriture, vérification, "
                         "reset (ELF par défaut : celui de la ligne de commande) ; aussi une image "
                         "HEX, S-record ou binaire (FICHIER.bin@0x08000000), symboles de l'ELF"),
    g2.add_argument("--no-verify", action="store_true", help="ne pas vérifier la programmation")
    g2.add_argument("--flash-loader", action="append", default=[], metavar="FICHIER",
                    help="algorithme de flash exécuté sur la cible pour programmer sa mémoire, quel "
                         "que soit le serveur : FLM d'un CMSIS-Pack, chargeur externe .stldr de "
                         "STM32CubeProgrammer (un nom seul est cherché dans son dossier "
                         "ExternalLoader), ou « pack » (ceux de --device) ; répétable ; avec --program")
    g2.add_argument("--flash-ram", metavar="ADRESSE:TAILLE",
                    help="RAM où placer l'algorithme de flash (code, pile, tampon) ; un FLM hors "
                         "pack l'exige ; ex. 0x20000000:0x4000")
    c = p.add_argument_group("couverture de code (trace ETM)")
    c.add_argument("--coverage", action="append", default=[], metavar="FICHIER",
                   help="--batch : écrire la couverture à la fin (.html, .info LCOV, .json) ; répétable")
    c.add_argument("--coverage-merge", action="append", default=[], metavar="FICHIER.json",
                   help="ajouter une couverture enregistrée (campagnes précédentes) ; répétable")
    g2.add_argument("--go", action="store_true",
                    help="lancer le programme après la connexion (et la programmation)")
    g2.add_argument("--add-symbols", action="append", default=[], metavar="ELF[@DÉCALAGE]",
                    help="symboles d'un autre ELF en plus (bootloader, image chargée à part) ; "
                         "répétable")
    g2.add_argument("--core", action="append", default=[], metavar="NOM[=SOURCE][,ELF]",
                    help="plusieurs cœurs : sans SOURCE, le nom du cœur de la session ; SOURCE = N : "
                         "processus N du même serveur (QEMU mps2-an521 : 2), = HÔTE:PORT : autre "
                         "serveur gdb (second port d'OpenOCD) ; ELF : ses symboles (défaut : "
                         "l'ELF de la session) ; répétable")
    g2.add_argument("--break-on-fault", action="store_true",
                    help="arrêter la cible à l'entrée de toute faute (HardFault, BusFault…) : vector "
                         "catch, sinon breakpoints sur les gestionnaires ; vue Faute")
    p.add_argument("--script", help="script Python exécuté après connexion (objet `gdbtrace`)")
    p.add_argument("--junit", metavar="FICHIER.xml",
                   help="avec --batch et --script : chaque fonction test_* du script est un cas "
                        "(assertion : échec, exception : erreur, durée, sortie), comme chaque "
                        "gdbtrace.check() ; rapport JUnit écrit dans FICHIER.xml, code de retour "
                        "non nul si un cas échoue")
    p.add_argument("--batch", action="store_true", help="sans GUI : exécute --script puis quitte")
    p.add_argument("--layout", default="gdbtrace-layout.json", help="fichier de layout des fenêtres")
    p.add_argument("--config", metavar="FICHIER.yaml",
                   help="configuration de session (menu Configuration) : cible, serveur, OS, script, "
                        "trace ; les autres options l'emportent sur elle")
    from .core.config import OS_TYPES
    p.add_argument("--os", choices=tuple(OS_TYPES),
                   help="OS de la cible : vues RTOS et Temps des tâches (" + ", ".join(
                       k for k in OS_TYPES if k not in ("aucun", "pthread")) + "), Threads (pthread), "
                        "aucune des trois (aucun) ; sans --os, toutes les vues")
    return p


def validate(args) -> list[str]:
    """Règles entre options, communes à la ligne de commande et aux configurations : la liste
    des erreurs (vide si tout va bien)."""
    errors = []
    if getattr(args, "trace_record", None):
        capture = (args.swo or args.swo_file or args.swo_config or args.trace or args.trace_file
                   or (args.etm_config and args.etm_port in ("swo", "etr", "probe")))
        if not capture:
            errors.append("--trace-record : avec une capture (--swo, --swo-config, --swo-file, "
                          "--trace, --trace-file, --etm-config --etm-port swo, etr ou probe)")
        elif args.trace_file and os.path.abspath(args.trace_file) == os.path.abspath(args.trace_record):
            errors.append("--trace-record : un autre fichier que --trace-file")
    if getattr(args, "junit", None) and not args.script:
        errors.append("--junit : avec --script (ses fonctions test_* sont les cas)")
    if getattr(args, "openocd_bin", None) and args.openocd is None:
        errors.append("--openocd-bin : avec --openocd")
    if not args.etm_config:              # options de programmation de l'ETM : sinon ignorées
        stray = [opt for opt, on in ((f"--etm-port {args.etm_port}", args.etm_port != "parallel"),
                                     ("--trace-probe", getattr(args, "trace_probe", None)),
                                     ("--etm-stall", args.etm_stall), ("--stm32", args.stm32),
                                     ("--etm-timestamps", args.etm_timestamps),
                                     ("--etm-width", args.etm_width != 4)) if on]
        if stray:
            errors.append(f"{', '.join(stray)} : avec --etm-config (programmer l'ETM)")
    if (args.etm_filter or args.etm_start or args.etm_stop) and not (
            args.etm_sim or args.etm_config or args.trace or args.trace_file
            or ((args.swo or args.swo_file) and args.swo_formatter)):
        errors.append("--etm-filter / --etm-start / --etm-stop : avec une trace ETM (--etm-sim sous "
                      "QEMU ; --etm-config sur matériel, ou une capture --trace / --trace-file)")
    if args.replay and not (args.etm_sim or args.mtb_sim is not None or args.etm_config or args.mtb
                            or args.trace or args.trace_file):
        errors.append("--replay : avec une trace d'instructions (--etm-sim ou --mtb-sim sous QEMU ; "
                      "--etm-config, --mtb, --trace ou --trace-file sur matériel)")
    if args.var_trace and not (args.swo or args.swo_file or args.swo_config or args.trace
                               or args.trace_file or (args.etm_config and args.etm_port == "swo")):
        errors.append("--var-trace : avec une capture SWO ou de trace (--swo-config, --swo, "
                      "--swo-file, --etm-config --etm-port swo, --trace)")
    if args.pack and not args.device:
        errors.append("--pack : avec --device (la puce du pack)")
    if args.core:
        from .core.cores import check_cores
        errors += check_cores(args.core)
        if args.native or args.pid or args.remote_exec:
            errors.append("--core : cœurs d'une cible Cortex-M, pas d'un programme de l'hôte "
                          "(ses threads : vue Threads)")
    if args.flash_loader:
        stldr = [f for f in args.flash_loader if f.lower().endswith(".stldr")]
        others = [f for f in args.flash_loader if f not in stldr and f != "pack"]
        if others and not args.flash_ram:
            errors.append(f"--flash-loader {others[0]} : préciser la RAM de l'algorithme (--flash-ram "
                          "ADRESSE:TAILLE)")
        if "pack" in args.flash_loader and not getattr(args, "device", None):
            errors.append("--flash-loader pack : avec --device (et --pack)")
    if args.flash_ram:
        from .core.flashalgo import parse_ram
        try:
            parse_ram(args.flash_ram)
        except ValueError as exc:
            errors.append(f"--flash-ram : {exc}")
    etm_swo = args.etm_config and args.etm_port in ("swo", "etr", "probe")
    swo_etm = (args.swo or args.swo_file) and args.swo_formatter     # flux formaté : ETM ID 2
    if args.coverage and not (args.etm_sim or args.trace or args.trace_file or args.coverage_merge
                              or etm_swo or swo_etm or args.mtb is not None or args.mtb_sim is not None):
        errors.append("--coverage : pas de trace d'instructions (--etm-sim / --mtb-sim sous QEMU ; "
                      "--etm-config --etm-port swo, etr ou probe, --trace / --trace-file ou --mtb sur "
                      "matériel)")
    if (args.etr_buffer or args.etr_at_stop) and not (args.etm_config and args.etm_port == "etr"):
        errors.append("--etr-buffer / --etr-at-stop : avec --etm-config --etm-port etr")
    if getattr(args, "trace_probe", None) and args.etm_port != "probe":
        errors.append("--trace-probe : avec --etm-config --etm-port probe")
    if (args.stlink_ap or args.ram_boot) and args.stlink is None:
        errors.append("--stlink-ap / --ram-boot : avec --stlink")
    if args.mtb_autohalt and args.mtb is None and args.mtb_sim is None:
        errors.append("--mtb-autohalt : avec --mtb (cible) ou --mtb-sim (QEMU)")
    if args.pid and (args.args or args.cwd or args.program is not None):
        errors.append("--pid : le processus est déjà lancé (ni --args, ni --cwd, ni --program)")
    if args.elf and os.path.isfile(args.elf):
        from .core.arch import cortex_m_options, elf_is_riscv
        given = cortex_m_options(args) if elf_is_riscv(args.elf) else []
        if given:
            errors.append(f"{', '.join(given)} : Cortex-M seulement (ELF RISC-V : QEMU, trace "
                          "simulée par --etm-sim)")
    from .core.rtos import KINDS as RTOS_KINDS
    if args.os and args.os != "aucun":
        explicit = args.qemu or args.openocd is not None or args.remote or args.stlink is not None
        native = args.native or bool(args.pid) or (not explicit and bool(args.elf)
                                                   and os.path.isfile(args.elf)
                                                   and is_native_elf(args.elf))
        if args.os == "pthread" and not native:
            errors.append("--os pthread : un programme de l'hôte (serveur gdb, --native)")
        if args.os in RTOS_KINDS and native:
            errors.append(f"--os {args.os} : une cible Cortex-M ou RISC-V, pas un programme de l'hôte")
    return errors


SERVER_DESTS = ("qemu", "openocd", "stlink", "remote", "native", "pid")
#: options propres à un serveur : retirées de la configuration quand la ligne de commande en
#: donne un autre
SERVER_OPTION_DESTS = ("machine", "qemu_load", "rtos", "stlink_ap", "ram_boot", "args", "cwd", "tcl",
                       "non_stop", "remote_exec")


def parse_command_line(argv: list[str] | None = None):
    """(analyseur, arguments, configuration ou None). Avec `--config`, la configuration donne la
    base et les options écrites sur la ligne de commande l'emportent : une valeur remplace la
    sienne, une liste (--var-trace, --coverage…) s'ajoute à la sienne. Un serveur d'un autre
    type remplace le sien avec ses options propres (--stlink-ap, --machine…) ; du même type
    (`--stlink SN` sur une configuration ST-LINK), il ne change que ce qui est écrit."""
    p = build_parser()
    args = p.parse_args(argv)
    if not args.config:
        return p, args, None
    from .core.config import ConfigError, SessionConfig
    try:
        cfg = SessionConfig.load(args.config)
    except ConfigError as exc:
        p.error(str(exc))
    explicit = vars(_explicit_parser().parse_args(argv))
    kinds = {"qemu": "qemu", "openocd": "openocd", "stlink": "stlink", "remote": "remote",
             "native": "gdb", "pid": "gdb"}
    cli_server = next((kinds[d] for d in SERVER_DESTS if d in explicit), None)
    other_server = cli_server is not None and cli_server != cfg.server
    merged = p.parse_args(cfg.to_argv(server=not other_server))
    if other_server:
        defaults = vars(p.parse_args([]))
        for dest in SERVER_DESTS + SERVER_OPTION_DESTS:
            setattr(merged, dest, defaults[dest])
    lists = {a.dest for a in p._actions if type(a).__name__ == "_AppendAction"}
    for dest, value in explicit.items():
        if dest in lists:
            setattr(merged, dest, getattr(merged, dest) + value)
        else:
            setattr(merged, dest, value)
    return p, merged, cfg


def _explicit_parser():
    """Analyseur qui ne garde que les options écrites (aucune valeur par défaut)."""
    p = build_parser()
    for a in p._actions:
        if a.dest != "help":
            a.default = argparse.SUPPRESS
    return p


def resolve_session(p: argparse.ArgumentParser, args) -> tuple:
    """Après l'analyse (configuration comprise) : ELF (`--program`, `--pid`), règles
    (`validate`), SVD donné par son nom ; `p.error` sinon. Retourne (elf, program, verify,
    load, svd_warning). Commun à la ligne de commande et à l'outil `connect` du serveur MCP."""
    from .core.memtools import is_image
    if args.program and is_image(args.program):     # HEX, binaire : symboles de l'ELF
        if not args.elf:
            p.error("--program avec une image HEX, S-record ou binaire : l'ELF de la ligne de "
                    "commande donne les symboles")
    elif args.program:
        if args.elf and os.path.abspath(args.elf) != os.path.abspath(args.program):
            p.error("deux ELF différents : l'ELF de la ligne de commande et celui de --program")
        args.elf = args.program
    if args.pid and args.elf is None:            # l'exécutable du processus
        try:
            args.elf = os.readlink(f"/proc/{args.pid}/exe")
        except OSError as exc:
            p.error(f"--pid {args.pid} : {exc.strerror}")
    errors = validate(args)
    if errors:
        p.error(errors[0])
    svd_warning = None
    args.chip = None
    if args.device:                      # CMSIS-Pack : la puce, son SVD, ses algorithmes
        from .core.pack import PackError, resolve
        try:
            args.chip = resolve(args.pack, args.device)
        except PackError as exc:
            p.error(str(exc))
        if not args.svd and args.chip.svd:
            try:
                args.svd = args.chip.svd_file()
            except PackError as exc:
                svd_warning = str(exc)
    if args.svd:                         # nom seul : cherché dans STM32CubeIDE
        from .core.svd import locate
        args.svd, warning = locate(args.svd)
        svd_warning = svd_warning or warning
    program = args.program is not None
    verify = not args.no_verify
    if args.elf is None and (args.batch or program):
        p.error("un ELF est nécessaire (argument ou --program ELF)")
    elf = os.path.abspath(args.elf) if args.elf else None
    if elf and not os.path.isfile(elf):
        p.error(f"ELF introuvable : {elf}")
    load = False if (args.no_load or program) else None
    return elf, program, verify, load, svd_warning


def main(argv: list[str] | None = None) -> int:
    p, args, config = parse_command_line(argv)
    elf, program, verify, load, svd_warning = resolve_session(p, args)
    target = build_target(args, elf) if elf else None

    if args.batch:
        if svd_warning:
            print(svd_warning, file=sys.stderr)
        try:
            b = BatchSession(args, elf, target, load, program, verify, config=config)
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"erreur : {exc}", file=sys.stderr)
            return 1
        rc = b.rc
        try:
            b.setup()
            if args.script and args.junit:
                from .core.junit import run_script
                if run_script(b.api, args.script, args.junit).failed:
                    rc = 1
            elif args.script:
                b.api.run_script(args.script)
            if any(not ok for _name, ok, _msg in b.api.checks):
                rc = 1
            for path in args.coverage:
                b.api.cov.export(path)
            if args.coverage:
                b.api.cov.summary()
            if args.go:                         # le programme continue après gdbtrace
                if b.cores is not None:
                    b.cores.go_all()            # tous les cœurs (CTI : demandes acquittées)
                elif b.s.state == "stopped":
                    b.s.go()
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"erreur : {exc}", file=sys.stderr)
            rc = 1
        finally:
            b.close(leave_running=args.go)
        return rc

    from .gui.app import App
    app = App(layout_file=args.layout)
    if config is not None:                  # titre, vues selon l'OS, récentes ; puis connexion
        app.apply_config(config, load_svd=False)
    if svd_warning:
        app.report_error(svd_warning)
    start_gui_session(app, args)
    app.mainloop()
    return 0


def start_gui_session(app, args) -> None:
    """Session du GUI décrite par `args` (ligne de commande, ou configuration traduite par
    `SessionConfig.to_argv`) : réglages de l'App, SVD, connexion (et programmation), puis
    mise en route de la trace, couverture fusionnée, script (couverture exportée à sa fin) et
    Go. Commun au lancement et à Configuration › Connecter."""
    program = args.program is not None
    verify = not args.no_verify
    elf = os.path.abspath(args.elf) if args.elf else None
    target = build_target(args, elf) if elf else None
    load = False if (args.no_load or program) else None
    app.cpu_hz = args.cpu_hz
    app.etm_cycle_accurate = args.etm_cycle_accurate
    app.etm_timestamps = args.etm_timestamps
    app.gdb_path = args.gdb
    app.verify_program = verify
    app.verify_var.set(verify)
    app.target_factory = lambda e: build_target(args, e)     # Fichier › Programmer un ELF…
    app.chip = getattr(args, "chip", None)                   # CMSIS-Pack (--device)
    app.flash_loader_factory = lambda s: build_flash_loaders(args, s, app.chip)   # --flash-loader
    # valeurs initiales de Trace › ETM par SWO…
    app.swo_hz, app.swo_port, app.etm_stall, app.stm32 = args.swo_hz, args.swo_port, args.etm_stall, args.stm32
    if args.svd and app.wants_svd(args.svd):        # pas deux lectures du même SVD
        app.safe(lambda: app.load_svd(args.svd, background=True))

    def log(line: str) -> None:
        app.write_console(line + "\n", "gdb")

    def export_coverage(_more=False) -> None:
        for path in args.coverage:          # fin du script : couverture écrite
            log(f"couverture : {app.api.cov.export(path)}")

    def after_connect(_res=None) -> None:
        warning = chip_core_warning(app.chip, app.trace)
        if warning:
            app.report_error(warning)
        # journal de la mise en route de la trace dans la console (pas sur le terminal)
        app.safe(setup_trace, args, app.trace, app.session, app.session.target or target, log)
        if args.semihosting or args.rtt:
            app.safe(setup_terminal, args, app.api.term, app.session, app.session.target or target,
                     app.api.live, app.symbols, log)
        if args.break_on_fault and not app.native:
            app.fault_catch_var.set(True)
            app.toggle_fault_catch()
        if args.replay and not app.native:
            log(app.replay.enable())
        for spec in args.add_symbols:
            app.add_symbols(spec)
        if args.core:                            # autres cœurs (processus du serveur, autre serveur)
            from .core.cores import parse_core
            app.setup_cores([parse_core(c) for c in args.core], args.gdb, log)
        for path in args.coverage_merge:
            app.safe(app.api.cov.load, path)
            log(f"couverture fusionnée : {path}")
        if args.script:
            app.run_script(args.script, then=lambda more: app.pump.post(
                app.safe, export_coverage) if args.coverage else None)
        if args.go:
            app.go()
    if elf is None:
        app.status.set("Pas d'ELF : Fichier › Programmer un ELF… (Ctrl+O) lance la cible")
    elif not os.path.isfile(elf):
        app.report_error(f"ELF introuvable : {elf}")
    elif program:
        from .core.memtools import is_image
        image = args.program if args.program and is_image(args.program) else elf
        app.connect(elf, target, args.gdb, load,
                    then=lambda: app.program_elf(image, verify, then=after_connect))
    else:
        app._remember_elf(elf)
        app.connect(elf, target, args.gdb, load, then=after_connect)


if __name__ == "__main__":
    sys.exit(main())
