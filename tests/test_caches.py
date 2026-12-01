"""Caches L1 des Cortex-M7 et M55 (core/caches.py) : géométrie (CLIDR, CCSIDR par CSSELR),
opérations de maintenance (set/voie, par adresse), lignes du M55 (accès direct à ses RAM,
TRM r0p2 §4.11), cohérence de la sonde (nettoyage à l'arrêt, avant une écriture, à la reprise).

QEMU n'émule pas les caches (CLIDR lu à 0) : la géométrie, les lignes et les séquences de
maintenance sont éprouvées sur des registres simulés ; QEMU (M7 mps2-an500, M55 mps3-an547)
vérifie que l'absence est dite et que les hooks ne coûtent rien. Sur carte : F746 et N6
(tests/boards.py, cache_passes)."""
from __future__ import annotations

import os
import subprocess

import pytest
from conftest import ROOT, needs_qemu

from gdbtrace.core import caches as C
from gdbtrace.core.session import Session
from gdbtrace.core.target import QemuTarget, free_port


def ccsidr(sets: int, ways: int, line: int, wt=1, wb=1, ra=1, wa=1) -> int:
    return (wt << 31 | wb << 30 | ra << 29 | wa << 28 | (sets - 1) << 13 | (ways - 1) << 3
            | ((line // 4).bit_length() - 1 - 2))


class FakeScb:
    """Registres d'un cœur à caches : CSSELR choisit le CCSIDR lu ; accès direct du M55."""

    def __init__(self, part, geoms: dict, ccr=C.CCR_IC | C.CCR_DC, ignore_csselr=False):
        self.regs = {C.SCB_CPUID: 0x410F0000 | part << 4, C.SCB_CCR: ccr, C.CSSELR: 0, C.CTR: 0x8303C003,
                     C.CLIDR: (3 if len(geoms) == 2 else 2) | 1 << 24}
        self.geoms = geoms
        self.ignore = ignore_csselr
        self.writes: list[tuple[int, int]] = []
        self.tags: dict = {}                     # (kind, set, way) → (valid, status, address)
        self.data: dict = {}                     # (kind, set, way, offset) → mot

    def read_u32(self, addr):
        if addr == C.CCSIDR:
            return self.geoms["I" if self.regs[C.CSSELR] & 1 else "D"]
        if addr in (C.DCADCRR, C.DCAICRR):
            kind = "D" if addr == C.DCADCRR else "I"
            loc = self.regs.get(C.DCADCLR if kind == "D" else C.DCAICLR, 0)
            way = loc >> 30 & (3 if kind == "D" else 1)
            s = loc >> 5 & 0x1FF
            if loc & 1:
                return self.data.get((kind, s, way, loc >> 2 & 7), 0)
            valid, status, address = self.tags.get((kind, s, way), (False, 0, 0))
            g = C.CacheGeometry.from_ccsidr(kind, self.geoms[kind])
            sb = (g.sets - 1).bit_length()
            tag = address >> (5 + sb)
            if kind == "D":
                return status << 23 | int(valid) << 22 | (tag << (sb - 5) & 0x3FFFFF)
            return int(valid) << 21 | (tag << (sb - 6) & 0x1FFFFF)
        return self.regs.get(addr, 0)

    def write_u32(self, addr, value):
        self.writes.append((addr, value))
        if addr == C.CSSELR and self.ignore:
            return
        self.regs[addr] = value


M7_F746 = {"I": ccsidr(64, 2, 32, wt=0, wb=0, ra=1, wa=0), "D": ccsidr(32, 4, 32)}     # 4 Ko + 4 Ko
M55_N6 = {"I": ccsidr(512, 2, 32, wt=0, wb=0, ra=1, wa=0), "D": ccsidr(256, 4, 32)}    # 32 Ko + 32 Ko


def test_geometry_of_the_m7_and_m55():
    scb = FakeScb(0xC27, M7_F746)
    st = C.read_caches(scb.read_u32, scb.write_u32, 0xC27)
    assert st.core == "Cortex-M7" and st.enabled == {"I": True, "D": True}
    d, i = st.caches["D"], st.caches["I"]
    assert (d.size, d.ways, d.sets, d.line, d.policies()) == (4096, 4, 32, 32, "WT, WB, RA, WA")
    assert (i.size, i.ways, i.sets) == (4096, 2, 64) and i.policies() == "RA"
    assert scb.regs[C.CSSELR] == 0                                  # CSSELR rendu
    assert st.summary() == ("Cortex-M7 : cache I 4 Ko (2 voies, lignes de 32 o) actif ; "
                            "cache D 4 Ko (4 voies, lignes de 32 o) actif")
    st = C.read_caches(*(lambda s: (s.read_u32, s.write_u32))(FakeScb(0xD22, M55_N6, ccr=0)), 0xD22)
    assert st.caches["D"].size == st.caches["I"].size == 32768 and st.enabled == {"I": False, "D": False}
    assert st.lines_readable
    ign = FakeScb(0xC27, M7_F746, ignore_csselr=True)                # serveur qui ignore CSSELR
    st = C.read_caches(ign.read_u32, ign.write_u32, 0xC27)
    assert "CSSELR ignorée" in st.note and list(st.caches) == ["D"]
    assert C.read_caches(lambda a: 0, None, 0xC23).core is None      # Cortex-M3 : rien de lu
    st = C.read_caches(lambda a: 0, lambda a, v: None, 0xC27)        # QEMU : CLIDR à 0
    assert not st.caches and "QEMU n'émule pas" in st.summary()


def test_set_way_words_and_line_addresses():
    d = C.CacheGeometry.from_ccsidr("D", M7_F746["D"])
    words = d.set_way_words()
    assert len(words) == 128 and words[:2] == [0, 1 << 5] and words[32] == 1 << 30
    assert words[-1] == (3 << 30) | (31 << 5)
    i = C.CacheGeometry.from_ccsidr("I", M7_F746["I"])
    assert i.set_way_words()[64] == 1 << 31                          # 2 voies : bit 31
    assert C.line_addresses(0x2001001E, 4, 32) == [0x20010000, 0x20010020]
    assert C.line_addresses(0x20010000, 0, 32) == []


def test_m55_lines_by_direct_access():
    scb = FakeScb(0xD22, M55_N6)
    scb.tags[("D", 0x45, 2)] = (True, 0b011, 0x341808A0)             # sale (WB, WA)
    scb.tags[("D", 0x46, 0)] = (True, 0b001, 0x341808C0)             # propre
    for off in range(8):
        scb.data[("D", 0x45, 2, off)] = 0xCAFE0000 + off
    g = C.CacheGeometry.from_ccsidr("D", M55_N6["D"])
    assert C.set_of(g, 0x341808A0) == 0x45
    lines = C.read_lines(scb.read_u32, scb.write_u32, g, sets=[0x45, 0x46], data=True)
    assert [(ln.set, ln.way, ln.dirty, hex(ln.address)) for ln in lines] == [
        (0x45, 2, True, "0x341808a0"), (0x46, 0, False, "0x341808c0")]
    assert lines[0].data == [0xCAFE0000 + k for k in range(8)] and lines[0].row()[2] == "sale"
    i = C.CacheGeometry.from_ccsidr("I", M55_N6["I"])
    scb.tags[("I", 0x10, 1)] = (True, 0, 0x34180200)
    assert [hex(ln.address) for ln in C.read_lines(scb.read_u32, scb.write_u32, i, sets=[0x10])] == ["0x34180200"]


class FakeSession:
    """Session arrêtée sur un cœur à caches : registres simulés, écritures relevées."""

    def __init__(self, scb):
        self.scb = scb
        self.stop_count = 1
        self.state = "stopped"
        self.changed_ranges = []

    def read_u32(self, addr):
        return self.scb.read_u32(addr)

    def write_u32(self, addr, value):
        self.scb.write_u32(addr, value)


class FakeTcl:
    def __init__(self):
        self.scripts = []

    def query(self, script):
        self.scripts.append(script)
        return "OK"


def test_coherence_at_stop_write_and_resume():
    scb = FakeScb(0xC27, M7_F746)
    s = FakeSession(scb)
    cc = C.CacheController(s)
    cc.on_stop()                                         # D actif : nettoyé par set/voie
    cleans = [v for a, v in scb.writes if a == C.DCCSW]
    assert len(cleans) == 128 and cc.cleaned_stop == 1
    scb.writes.clear()
    cc.before_write(0x2001001E, 4)                       # écriture de la sonde : deux lignes
    assert [(a, v) for a, v in scb.writes if a == C.DCCIMVAC] == [(C.DCCIMVAC, 0x20010000),
                                                                  (C.DCCIMVAC, 0x20010020)]
    scb.writes.clear()
    cc.before_write(0xE000ED14, 4)                       # registre système : rien
    assert not scb.writes
    s.changed_ranges.append((0x20010040, 4))             # écrit par gdb (set var)
    cc.before_resume()
    assert (C.DCIMVAC, 0x20010040) in scb.writes and scb.writes[-1] == (C.ICIALLU, 0)
    assert not s.changed_ranges
    # sans nettoyage à l'arrêt, ou D-cache inactif : rien d'écrit à l'arrêt
    scb.writes.clear()
    cc.clean_on_stop = False
    s.stop_count = 2
    cc.on_stop()
    assert not [a for a, _ in scb.writes if a == C.DCCSW]
    off = FakeScb(0xC27, M7_F746, ccr=0)
    cc = C.CacheController(FakeSession(off))
    cc.on_stop()
    cc.before_resume()
    assert not [a for a, _ in off.writes if a in (C.DCCSW, C.ICIALLU)]


def test_slow_server_skips_large_cleans_and_tcl_batches():
    scb = FakeScb(0xD22, M55_N6)                         # 32 Ko : 1024 opérations
    cc = C.CacheController(FakeSession(scb))
    cc.on_stop()
    assert "trop long" in cc.last_note and not [a for a, _ in scb.writes if a == C.DCCSW]
    tcl = FakeTcl()
    cc = C.CacheController(FakeSession(scb), live=lambda: tcl)
    cc.on_stop()
    assert not cc.last_note and len(tcl.scripts) == 4 and "0xe000ef6c" in tcl.scripts[0]
    with pytest.raises(RuntimeError, match="Cortex-M55"):
        C.CacheController(FakeSession(FakeScb(0xC27, M7_F746))).lines("D")


def test_dcache_clean_option_in_configurations(tmp_path):
    from gdbtrace.__main__ import build_parser
    from gdbtrace.core.config import SessionConfig
    args = build_parser().parse_args(["fw.elf", "--no-dcache-clean"])
    cfg = SessionConfig.from_args(args)
    assert cfg.data["cible"]["nettoyer-cache"] is False
    assert "--no-dcache-clean" in cfg.to_argv()
    assert "--no-dcache-clean" not in SessionConfig.from_args(build_parser().parse_args(["fw.elf"])).to_argv()


# ====================================================================== QEMU : pas de cache émulé
@pytest.fixture(scope="module")
def m55_elf():
    import shutil
    if not shutil.which("arm-none-eabi-gcc"):
        pytest.skip("arm-none-eabi-gcc absent")
    faults = os.path.join(ROOT, "examples", "faults")
    subprocess.run(["make", "-s", "-C", faults, "faults-m55.elf"], check=True)
    return os.path.join(faults, "faults-m55.elf")


@needs_qemu
@pytest.mark.parametrize("machine,which", [("mps2-an500", "m7"), ("mps3-an547", "m55")])
def test_qemu_says_caches_are_not_emulated(elf, m55_elf, machine, which):
    from gdbtrace.core.scripting import ScriptAPI
    fw = elf if which == "m7" else m55_elf
    s = Session()
    s.connect(fw, QemuTarget(elf=fw, machine=machine, gdb_port=free_port()))
    try:
        api = ScriptAPI(s)
        s.break_("main", temporary=True)
        api.go()
        api.wait(10)
        st = api.caches(quiet=True)
        assert st.core == ("Cortex-M7" if which == "m7" else "Cortex-M55")
        assert not st.caches and "QEMU n'émule pas les caches" in st.summary()
        assert api._caches.ops == 0                     # hooks d'arrêt et de reprise : rien écrit
        with pytest.raises(RuntimeError, match="QEMU"):
            api.cache_clean()
    finally:
        s.disconnect()


@needs_qemu
def test_gdb_writes_are_tracked_for_the_resume(session):
    """`=memory-changed` (écriture faite par gdb : set var) : plage gardée jusqu'à la reprise."""
    from gdbtrace.core.scripting import ScriptAPI
    api = ScriptAPI(session)
    session.changed_ranges.clear()
    api.set("counter", 7)
    addr = session.address_of("counter")
    assert any(a <= addr < a + n for a, n in session.changed_ranges), session.changed_ranges
    api.step()
    assert not session.changed_ranges                    # vidée par le hook de reprise


@needs_qemu
def test_mcp_tools_and_system_view(elf, tmp_path):
    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{elf} --machine mps2-an500")
        assert "QEMU n'émule pas les caches" in c("caches")
        assert "QEMU" in c("cache_maintenance", operation="clean", ok=False)
        assert "clean_invalidate" in c("cache_maintenance", operation="bogus", ok=False)
    finally:
        c.close()
    if not os.environ.get("DISPLAY"):
        return
    from test_gui import close_app, pump

    from gdbtrace.gui.app import App
    from gdbtrace.views.system import SystemView
    app = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(elf, QemuTarget(elf=elf, machine="mps2-an500", gdb_port=free_port()))
        app.attach(s)
        assert pump(app, lambda: s.state == "stopped")
        v = app.views.show(SystemView)
        v.set_state({"tab": "Caches"})
        app.root.update()
        v.refresh_caches(force=True)
        assert "QEMU n'émule pas les caches" in v.cache_info.cget("text")
    finally:
        close_app(app)
