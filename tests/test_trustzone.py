"""TrustZone (ARMv8-M) sous QEMU mps2-an505 (Cortex-M33), démo examples/tz-an505 : état de
sécurité, pile à travers les deux mondes, SAU, MPU non sécurisée, SecureFault, vues, MCP."""
import os
import shutil
import subprocess
import time

import pytest
from conftest import ROOT, needs_qemu

from gdbtrace.core import fault, security
from gdbtrace.core.live import QemuQmp
from gdbtrace.core.scripting import ScriptAPI
from gdbtrace.core.gdb_backend import GdbError
from gdbtrace.core.session import Session
from gdbtrace.core.target import QemuTarget, free_port

TZ = os.path.join(ROOT, "examples", "tz-an505")
SECURE = os.path.join(TZ, "secure.elf")
NONSECURE = os.path.join(TZ, "nonsecure.elf")


def tz_line(text: str) -> int:
    with open(os.path.join(TZ, "secure.c"), encoding="utf-8") as fh:
        return next(i for i, line in enumerate(fh, 1) if text in line)


def ns_line(text: str) -> int:
    with open(os.path.join(TZ, "nonsecure.c"), encoding="utf-8") as fh:
        return next(i for i, line in enumerate(fh, 1) if text in line)


@pytest.fixture(scope="module")
def tz_elfs():
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("arm-none-eabi-gcc absent")
    subprocess.run(["make", "-s", "-C", TZ], check=True)
    return SECURE, NONSECURE


def tz_session(tz_elfs):
    secure, nonsecure = tz_elfs
    target = QemuTarget(elf=secure, machine="mps2-an505", gdb_port=free_port(), loads=[nonsecure])
    s = Session()
    s.connect(secure, target)
    s.add_symbols(nonsecure)
    return s, target


def stop_at(s: Session, location: str) -> None:
    for b in s.breakpoints():
        s.delete_break(b.number)
    s.break_(location)
    s.go()
    s.wait_stopped(10)


@pytest.fixture
def tz(tz_elfs):
    s, target = tz_session(tz_elfs)
    live = target.live_memory()
    yield s, live
    live.close()
    s.disconnect()


def test_qemu_command_line_loads_other_images():
    t = QemuTarget(elf="/a/s.elf", machine="mps2-an505", loads=["/a/ns.elf", "/a/boot.elf"])
    cmd = t.command_line()
    assert cmd[cmd.index("-kernel") + 1] == "/a/s.elf"
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "-device"][-2:] == \
        ["loader,file=/a/ns.elf", "loader,file=/a/boot.elf"]


def test_sau_decoding_and_attribution():
    regs = {security.SAU_TYPE: 3, security.SAU_CTRL: 1, security.SAU_RNR: 0}
    table = {0: (0x00200000, 0x003FFFE1), 1: (0x28100000, 0x281FFFE1), 2: (0x10100000, 0x101003E3)}

    def read(addr):
        if addr in (security.SAU_RBAR, security.SAU_RLAR):
            return table[regs[security.SAU_RNR]][addr == security.SAU_RLAR]
        return regs[addr]

    def write(addr, value):
        regs[addr] = value

    regs[security.SAU_RNR] = 2
    st = security.read_sau(read, write)
    assert [(r.number, r.base, r.limit, r.attribute) for r in st.regions] == [
        (0, 0x00200000, 0x003FFFFF, "NS"), (1, 0x28100000, 0x281FFFFF, "NS"),
        (2, 0x10100000, 0x101003FF, "NSC")]
    assert regs[security.SAU_RNR] == 2                          # sélection du firmware remise
    assert (st.attribution(0x00200100), st.attribution(0x10100004), st.attribution(0x10000000)) == \
        ("NS", "NSC", "S")
    # cœur dans le non sécurisé : lu quand même (sonde à débogage sécurisé, N6) ; RAZ sous QEMU
    assert security.read_sau(read, write, secure=False).readable
    assert security.read_sau(lambda a: 0, write, secure=False).summary().startswith("SAU : SAU illisible")
    off = security.decode_sau(3, 0x24104000, 0)                 # région coupée, sans bornes
    assert off.row()[0] == "non" and off.row()[3] == "—"
    regs[security.SAU_CTRL] = 2
    assert security.read_sau(read, write).attribution(0x10000000) == "NS"   # ALLNS
    assert security.is_fnc_return(0xFEFFFFFF) and not security.is_fnc_return(0xFFFFFFF9)


class FakeScs:
    """Sonde vers le SCS : DSCSR écrivable ou non, MPU_TYPE de chaque banc et de l'alias."""
    def __init__(self, dscsr_writable, secure=True):
        self.dscsr = 1 << 16 if secure else 0
        self.writable, self.writes = dscsr_writable, []
        self.state = security.SecurityState(secure, "test")

    def read_u32(self, addr):
        if addr == security.DSCSR:
            return self.dscsr
        if addr == 0xE000ED94:          # MPU_CTRL : 1 = banc sécurisé, 2 = non sécurisé
            selected = self.dscsr & 1 and not self.dscsr & 2
            return 2 if selected or not self.dscsr >> 16 & 1 else 1
        if addr == 0xE000ED94 + security.SCS_NS_OFFSET:
            return 2
        return 0

    def write_u32(self, addr, value):
        self.writes.append((addr, value))
        if addr == security.DSCSR and self.writable:
            self.dscsr = self.dscsr & ~3 | value & 3     # CDSKEY : CDS inchangé


def test_banked_scs_by_dscsr_then_alias():
    """Banc non sécurisé du SCS : DSCSR.SBRSEL s'il s'écrit (N6 : l'alias y est lu à 0), remis
    ensuite ; sinon l'alias depuis l'état sécurisé (QEMU) ; banc sécurisé inaccessible depuis le
    non sécurisé sans DSCSR."""
    p = FakeScs(dscsr_writable=True)
    with security.banked_scs(p, "NS", p.state) as off:
        assert off == 0 and p.read_u32(0xE000ED94 + off) == 2
    assert p.dscsr == 1 << 16 and p.writes[-1] == (security.DSCSR, security.DSCSR_CDSKEY)
    p = FakeScs(dscsr_writable=False)
    with security.banked_scs(p, "NS", p.state) as off:
        assert off == security.SCS_NS_OFFSET and p.read_u32(0xE000ED94 + off) == 2
    with security.banked_scs(p, "S", p.state) as off:
        assert off == 0
    p = FakeScs(dscsr_writable=False, secure=False)
    p.state = security.SecurityState(False, "test")
    with pytest.raises(ValueError, match="inaccessibles"):
        with security.banked_scs(p, "S", p.state):
            pass


class FakeSau(FakeScs):
    """Sonde dont l'accès au SCS suit l'état du cœur, sauf DSCSR.SBRSEL (N6) : SAU lu à 0 par
    un accès non sécurisé."""
    def read_u32(self, addr):
        secure = self.dscsr & 2 if self.dscsr & 1 else self.dscsr >> 16 & 1
        if addr in (0xE000EDD0, 0xE000EDD4):         # SAU_CTRL, SAU_TYPE
            return (1 if addr == 0xE000EDD0 else 8) if secure else 0
        return super().read_u32(addr)


def test_sau_from_the_nonsecure_state_by_dscsr():
    """Cœur arrêté dans le non sécurisé : SAU lu par le banc sécurisé (DSCSR.SBRSEL), DSCSR
    remis ; sans DSCSR écrivable, lu à 0 : illisible, dit."""
    p = FakeSau(dscsr_writable=True, secure=False)
    p.state = security.SecurityState(False, "test")
    sau = security.session_sau(p, p.state)
    assert sau.readable and sau.enabled and sau.sregion == 8 and p.dscsr == 0
    p = FakeSau(dscsr_writable=False, secure=False)
    p.state = security.SecurityState(False, "test")
    sau = security.session_sau(p, p.state)
    assert not sau.readable and "DSCSR.SBRSEL" in sau.note


#: séquence d'appel non sécurisé en ligne de GCC (ARMv8.1-M), relevée dans examples/tz-n6
INLINE_NSCALL = bytes.fromhex(
    "2de9f00f"      # stmdb sp!, {r4-r11}
    "a2b0"          # sub sp, #136
    "2dec000a"      # vlstm sp
    "9fe8f79f"      # clrm {r0-r2, r4-r12, APSR}
    "9c47")         # blxns r3


def test_inline_nonsecure_call_restores_callee_saved():
    """Appelant sécurisé d'un BLXNS en ligne (M55) : r4-r11 repris dans la pile sécurisée, sp
    comme après la séquence ; autre code (veneer de l'ARMv8.0-M) : rien."""
    ret, sp = 0x3418067C, 0x341FEF30
    mem = {ret - len(INLINE_NSCALL) + i: b for i, b in enumerate(INLINE_NSCALL)}
    saved = sp + 136
    for k in range(8):
        for i, b in enumerate((0x40 + k).to_bytes(4, "little")):
            mem[saved + 4 * k + i] = b

    def read(addr, n):
        return bytes(mem.get(addr + i, 0) for i in range(n))
    regs = security._inline_nscall(read, ret, sp)
    assert regs == {**{f"r{4 + k}": 0x40 + k for k in range(8)}, "sp": sp + 136 + 32}
    for i in range(len(INLINE_NSCALL) - 2):
        mem[ret - len(INLINE_NSCALL) + i] = 0              # pas de stmdb : pas de reprise
    assert security._inline_nscall(read, ret, sp) is None


@needs_qemu
def test_state_and_stack_from_the_nonsecure_world(tz):
    """Arrêt dans le monde non sécurisé : NS d'après la pile ; pile non sécurisée, puis le
    pseudo-cadre FNC_RETURN et l'appelant sécurisé lu dans la pile sécurisée (gdb n'y lit pas
    depuis l'état non sécurisé sous QEMU : le moniteur la lit dans l'espace physique)."""
    s, live = tz
    stop_at(s, "ns_step")
    st = security.security_state(s)
    assert st.secure is False and st.label == "NS" and st.sp_name == "msp_ns"
    assert st.how == "pile : sp = msp_ns" and "msp_s" in st.banked
    before = s.registers()
    frames = security.world_backtrace(s, st, secure_read=live.read_physical)
    assert s.registers() == before                               # registres remis
    names = [(w.world, w.frame.func) for w in frames]
    assert names[:3] == [("NS", "ns_step"), ("NS", "ns_main"), ("NS", "NS_Reset_Handler")]
    assert security.is_fnc_return(frames[3].frame.pc) and "FNC_RETURN" in frames[3].note
    assert names[4] == ("S", "__gnu_cmse_nonsecure_call") and "lue hors de gdb" in frames[4].note
    without = security.world_backtrace(s, st)                   # sans lecture physique : dit
    assert len(without) == 4 and "pile sécurisée illisible" in without[-1].note
    assert not security.session_sau(s, st).readable


@needs_qemu
def test_state_and_stack_from_the_secure_world(tz):
    """Arrêt dans la fonction d'entrée sécurisée appelée par le non sécurisé : la pile de gdb
    s'arrête au premier cadre non sécurisé ; elle se poursuit jusqu'au main sécurisé."""
    s, _live = tz
    stop_at(s, f"secure.c:{tz_line('secure_calls++')}")
    st = security.security_state(s)
    assert st.secure is True and st.label == "S" and st.sp_name == "msp_s"
    assert [f.func for f in s.backtrace()] == ["secure_add", "ns_step"]   # gdb seul
    before = s.registers()
    frames = security.world_backtrace(s, st)
    assert s.registers() == before
    worlds = [(w.world, w.frame.func) for w in frames if not security.is_fnc_return(w.frame.pc)]
    assert worlds == [("S", "secure_add"), ("NS", "ns_step"), ("NS", "ns_main"),
                      ("NS", "NS_Reset_Handler"), ("S", "__gnu_cmse_nonsecure_call"),
                      ("S", "start_nonsecure"), ("S", "main")]
    assert "SG" in frames[1].note
    sau = security.session_sau(s, st)
    assert sau.readable and sau.enabled and sau.sregion == 8
    got = [(r.number, r.base, r.attribute) for r in sau.regions if r.enabled]
    if len(sau.regions) < sau.sregion:          # QEMU 8.2 : SAU_RNR ignoré, région choisie seule
        assert got == [(2, 0x10100000, "NSC")] and "sélection de région ignorée" in sau.note
    else:                                       # QEMU 11 : SAU_RNR écrit, les 8 régions lues
        assert got == [(0, 0x00200000, "NS"), (1, 0x28100000, "NS"), (2, 0x10100000, "NSC")]
        assert "ignorée" not in sau.note
    api = ScriptAPI(s)
    assert api.mpu(quiet=True).world == "sécurisée"
    assert api.mpu(quiet=True, nonsecure=True).world == "non sécurisée"
    s.go()                                                      # la cible repart normalement
    s.wait_stopped(10)
    assert int(s.evaluate("secure_calls")) == 1


class _CodeOf:
    """Session réduite à ses ELF (security.code_bytes, entry_behind)."""
    def __init__(self, elf, extra=()):
        self.elf, self.extra_symbols = elf, list(extra)


def _symbol(elf: str, name: str) -> int:
    from elftools.elf.elffile import ELFFile
    with open(elf, "rb") as fh:
        sym = ELFFile(fh).get_section_by_name(".symtab").get_symbol_by_name(name)[0]
    return sym["st_value"] & ~1


def test_entry_behind_the_linker_stubs(tz_elfs, monkeypatch):
    """Appel du non sécurisé → fonction d'entrée sécurisée, code lu dans les ELF : stub B.W
    (an505), stub lointain `ldr.w pc, [pc]` + littéral (N6 : code à 0x24100000, entrées à
    0x34180000), veneer SG puis B.W ; un appel ordinaire ne mène à aucune entrée."""
    assert security.branch_target(0x341FF00C, 0xF781, 0xBA18) == 0x34180440
    assert security.branch_target(0x10100004, 0xF700, 0xB842) == 0x1000008C
    assert security.branch_target(0x0, 0x4770, 0x0000) is None             # bx lr
    sess = _CodeOf(SECURE, [(NONSECURE, 0)])
    for name in ("secure_add", "secure_visit"):
        veneer = _symbol(NONSECURE, f"__{name}_veneer")
        assert security.entry_behind(sess, veneer) == _symbol(SECURE, f"__acle_se_{name}")
    assert security.entry_behind(sess, _symbol(NONSECURE, "ns_callback")) is None
    assert security.entry_behind(_CodeOf(None), 0x200138) is None          # sans ELF
    assert security.crosses_worlds(_CodeOf(SECURE))                         # veneers SG
    assert not security.crosses_worlds(_CodeOf(NONSECURE))                  # appels SG seulement
    assert security.crosses_worlds(_CodeOf(NONSECURE, [(SECURE, 0)]))
    n6 = {0x24100130: bytes.fromhex("5ff800f0" "09f01f34"),               # stub lointain
          0x341FF008: bytes.fromhex("7fe97fe9" "81f718ba")}               # sg ; b.w 0x34180440
    def code(_s, addr, n):
        for base, data in n6.items():
            if base <= addr and addr + n <= base + len(data):
                return data[addr - base:addr - base + n]
        return None
    monkeypatch.setattr(security, "code_bytes", code)
    assert security.entry_behind(None, 0x24100130) == 0x34180440


def _one_resume(s: Session, step, reason: str = "end-stepping-range") -> list:
    """Fait `step`, vérifie qu'il ne se voit que comme une reprise et un arrêt (`reason`) et
    qu'aucun breakpoint masqué ne reste chez gdb ; rend la frame d'arrivée."""
    events = []
    s.on_event(lambda kind, data: events.append((kind, data.get("reason")))
               if kind in ("running", "stopped") else None)
    step()
    assert [k for k, _ in events] == ["running", "stopped"], events
    assert events[-1][1] == reason == s.stop_reason.get("reason"), events
    bkpts = s.gdb.command("-break-list")["BreakpointTable"].get("body", [])
    assert len(bkpts) == len(s.breakpoints()), bkpts
    s._listeners.pop()
    f = s.frame()
    return [f.func, f.line]


@needs_qemu
def test_step_into_a_secure_entry(tz):
    """Step depuis le non sécurisé sur l'appel d'une fonction d'entrée : gdb l'enjambait (stub
    et veneer sans ligne) ; GdbTrace s'arrête après son prologue, en une reprise. Finish revient
    à l'appelant non sécurisé ; une ligne sans appel sécurisé reste le pas de gdb. Appel par
    pointeur : vers une fonction d'entrée, de même ; vers le non sécurisé, le Step de gdb."""
    s, live = tz
    ScriptAPI(s, live)
    stop_at(s, f"nonsecure.c:{ns_line('ns_result = secure_add')}")
    for b in s.breakpoints():
        s.delete_break(b.number)
    assert _one_resume(s, s.step) == ["secure_add", tz_line("secure_calls++")]
    assert int(s.evaluate("secure_calls")) == 0
    assert _one_resume(s, s.step_out, "function-finished")[0] == "ns_step"
    assert s.register("r0") == int(s.evaluate("ns_loops")) + 1        # valeur rendue
    stop_at(s, "ns_step")
    assert _one_resume(s, s.step) == ["ns_step", ns_line("ns_result = secure_add")]
    # appel par pointeur (blx r3) : le registre, lu sur le blx, dit la fonction appelée
    indirect = f"nonsecure.c:{ns_line('ns_indirect = ns_add')}"
    stop_at(s, indirect)
    for b in s.breakpoints():
        s.delete_break(b.number)
    assert _one_resume(s, s.step) == ["secure_add", tz_line("secure_calls++")]
    assert _one_resume(s, s.step_out, "function-finished")[0] == "ns_main"
    stop_at(s, indirect)
    for b in s.breakpoints():
        s.delete_break(b.number)
    # pointeur vers le non sécurisé (bit Thumb : gdb rend l'adresse de la fonction sans lui)
    s.set_var("ns_add", "(int (*)(int, int))((unsigned)ns_callback | 1)")
    assert _one_resume(s, s.step) == ["ns_callback", ns_line("ns_callbacks++;")]


@needs_qemu
def test_steps_across_a_nonsecure_callback(tz):
    """Appel du non sécurisé depuis une fonction d'entrée (ARMv8.0-M : par l'assistant de
    libgcc, BLXNS r4) : Step entre dans la fonction non sécurisée (gdb s'arrêtait dans
    l'assistant) ; Finish revient dans l'appelant sécurisé (gdb : « Cannot find the caller
    frame ») ; Step.Over passe l'appel ; un breakpoint dans la fonction appelée l'arrête."""
    s, live = tz
    ScriptAPI(s, live)
    back, after = tz_line("    back();"), tz_line("secure_visits += 0x100")
    body = ns_line("ns_callbacks++;")
    stop_at(s, f"secure.c:{back}")
    for b in s.breakpoints():
        s.delete_break(b.number)
    calls = int(s.evaluate("ns_callbacks"))
    assert _one_resume(s, s.step) == ["ns_callback", body]
    assert int(s.evaluate("ns_callbacks")) == calls
    # retour de l'assistant : juste après son appel, première adresse de la ligne suivante
    assert _one_resume(s, s.step_out, "function-finished") == ["secure_visit", after]
    assert int(s.evaluate("ns_callbacks")) == calls + 1
    stop_at(s, f"secure.c:{back}")
    for b in s.breakpoints():
        s.delete_break(b.number)
    assert _one_resume(s, s.step_over) == ["secure_visit", after]
    assert int(s.evaluate("ns_callbacks")) == calls + 2
    stop_at(s, f"secure.c:{back}")
    s.break_("ns_callback")                     # breakpoint de l'utilisateur dans l'appelée
    s.step_over()
    assert s.frame().func == "ns_callback" and s.stop_reason.get("reason") == "breakpoint-hit"
    assert _one_resume(s, s.step_out, "function-finished")[0] == "secure_visit"
    stop_at(s, "ns_callback")                   # cadre FNC_RETURN illisible : refus dit
    s.secure_reader = None                      # QEMU : gdb ne lit pas la pile sécurisée
    with pytest.raises(GdbError, match="Finish impossible : appelant sécurisé introuvable"):
        s.step_out()
    assert s.state == "stopped" and s.frame().func == "ns_callback"


@needs_qemu
def test_securefault_invep(tz):
    """Appel non sécurisé d'une adresse sécurisée qui n'est pas une entrée : SecureFault INVEP,
    cadre empilé sur la pile non sécurisée (EXC_RETURN.S = 0), origine de l'appel."""
    s, live = tz
    stop_at(s, "ns_main")
    s.set_var("ns_fault_kind", "1")
    stop_at(s, "SecureFault_Handler")
    rep = fault.analyze(s)
    assert rep.exception == "SecureFault" and "INVEP" in [n for n, _ in rep.causes]
    f = rep.frame
    assert f.world == "NS" and f.stack == "MSP_NS" and f.base == s.register("msp_ns")
    assert f.regs["pc"] == 0x10000000 and rep.instruction is None
    assert any("ns_main" in n for n in rep.notes) and "sécurisé, Handler" in rep.security
    frames = security.world_backtrace(s, secure_read=live.read_physical)
    assert [(w.world, w.frame.func) for w in frames][:4:3] == [("S", "SecureFault_Handler"),
                                                               ("NS", "ns_main")]
    # dans le corps du gestionnaire (son cadre empilé sur MSP_S, comme après un Break) : le
    # cadre FNC_RETURN est au MSP_S de l'entrée (sp du pseudo-cadre), pas au MSP_S courant
    entry = s.register("msp_s")
    while s.register("msp_s") == entry:
        s.step_asm()
    names = [(w.world, w.frame.func) for w in security.world_backtrace(s, secure_read=live.read_physical)
             if not security.is_fnc_return(w.frame.pc)]
    assert names[3:] == [("NS", "ns_main"), ("NS", "NS_Reset_Handler"),
                         ("S", "__gnu_cmse_nonsecure_call"), ("S", "start_nonsecure"), ("S", "main")]
    # cadre FNC_RETURN faux (pas de BLXNS avant l'adresse de retour) : arrêt, dit, rien de déroulé
    ret = live.read_physical(entry, 4)
    s.write_u32(entry, 0x10000001)
    try:
        frames = security.world_backtrace(s, secure_read=live.read_physical)
    finally:
        s.write_u32(entry, int.from_bytes(ret, "little"))
    assert security.is_fnc_return(frames[-1].frame.pc) and "introuvable" in frames[-1].note
    # adresse hors du code (pile mal située) : jamais lue par la sonde
    assert security.in_code(s, 0x10000224) and not security.in_code(s, 0x4D54535C)
    assert not security.in_code(s, entry)


@needs_qemu
def test_mpu_offset_reads_the_nonsecure_alias():
    from gdbtrace.core.mpu import read_mpu
    seen = []

    def read(addr):
        seen.append(addr)
        return 0
    read_mpu(read, None, "ARMv8-M Mainline", offset=security.SCS_NS_OFFSET)
    assert seen[0] == 0xE002ED90


@needs_qemu
def test_batch_script_and_mcp_tool(tz_elfs, tmp_path):
    """--qemu-load et --add-symbols en batch ; gdbtrace.security(), sau(), bt() ; outil MCP."""
    import sys
    script = tmp_path / "tz.py"
    script.write_text(
        "gdbtrace.break_('secure.c:%d')\n"
        "gdbtrace.go(); gdbtrace.wait(10)\n"
        "st = gdbtrace.security()\n"
        "gdbtrace.sau()\n"
        "gdbtrace.bt()\n"
        "assert st.label == 'S'\n" % tz_line("secure_calls++"))
    out = subprocess.run(
        [sys.executable, "-m", "gdbtrace", SECURE, "--machine", "mps2-an505", "--qemu-load", NONSECURE,
         "--add-symbols", NONSECURE, "--batch", "--script", str(script)],
        cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "état : sécurisé, Thread, pile MSP_S" in out.stdout
    assert "#1 [NS] 0020005a ns_step" in out.stdout and "[S] " in out.stdout
    assert "2 oui 0x10100000-0x101003ff" in out.stdout

    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{SECURE} --machine mps2-an505 --qemu-load {NONSECURE} "
                                  f"--add-symbols {NONSECURE}")
        c("break", location=f"secure.c:{tz_line('secure_calls++')}")
        c("go")
        text = c("security")
        assert "état : sécurisé" in text and "SAU 8 régions" in text and "[NS]" in text
        assert "MPU non sécurisée" in c("mpu", nonsecure=True)
    finally:
        c.close()


@needs_qemu
def test_gui_registers_status_stack_and_system(tz_elfs, tmp_path):
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump

    from gdbtrace.gui.app import App
    from gdbtrace.views.data import StackView
    from gdbtrace.views.registers import RegistersView
    from gdbtrace.views.system import SystemView
    app = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s, _target = tz_session(tz_elfs)
        app.attach(s)
        s.break_(f"secure.c:{tz_line('secure_calls++')}")
        app.go()
        assert pump(app, lambda: s.state == "stopped" and app.current_frame is not None
                    and app.current_frame.func == "secure_add")
        assert app.security is not None and app.security.label == "S"
        assert app.secure_label.cget("text") == "S" and app.secure_label.winfo_ismapped()
        rv = app.views.show(RegistersView)
        rv.refresh()
        tree = rv.tree
        assert tree.set("#state", "hex") == "S"
        assert set(tree.get_children("#Sécurisé")) >= {"msp_s", "psp_s", "control_s"}
        assert "msp_ns" in tree.get_children("#Non sécurisé")
        assert "privilégié, MSP" in tree.set("control_s", "info")
        sv = app.views.show(StackView)
        sv.refresh()
        rows = [sv.frames.item(i, "values") for i in sv.frames.get_children()]
        assert [r[4] for r in rows][:2] == ["S", "NS"] and rows[1][2] == "ns_step"
        assert "world" in sv.frames.cget("displaycolumns")
        sys_view = app.views.show(SystemView)
        for i in range(sys_view.nb.index("end")):
            if sys_view.nb.tab(i, "text") == "SAU":
                sys_view.nb.select(i)
        app.root.update()
        sys_view.refresh()
        assert sys_view.sau_info.cget("text").startswith("SAU 8 régions, activé")
        assert len(sys_view.sau_tree.get_children()) in (1, 8)  # QEMU 8.2 : RNR ignoré ; 11 : toutes
        n = s.stop_count
        app.go()                                            # repart, s'arrête au tour suivant
        assert pump(app, lambda: s.stop_count > n and s.state == "stopped")
    finally:
        close_app(app)
