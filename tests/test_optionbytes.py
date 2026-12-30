"""Option bytes des STM32 (core/optionbytes.py) : décodage (F0, G0, F446, F74x), écriture sûre
par les séquences des manuels de référence (RM0091, RM0454, RM0390, RM0385), refus (RDP,
champs non sûrs, puce protégée, N6, QEMU). Contrôleurs de flash simulés : clés, verrous,
effacement et programmation des option bytes, OPTSTRT, OBL_LAUNCH, reset. Sur carte :
tests/boards.py (lecture sur les quatre cartes ; écriture avec GDBTRACE_OB_WRITE=1)."""
from __future__ import annotations

import os

import pytest
from conftest import needs_qemu

from gdbtrace.core import optionbytes as O


class FakeStm32:
    """Puce STM32 simulée : CPUID, DBGMCU_IDCODE, registres FLASH d'une famille."""

    def __init__(self, family: str, dev_id: int, rdp: int = 0xAA):
        self.family = family
        part = 0xC20 if family in ("F0", "G0") else 0xC24 if family == "F4" else 0xC27
        self.mem = {O.CPUID: 0x410F0000 | part << 4,
                    (O.IDCODE_M0 if family in ("F0", "G0") else O.IDCODE_M3): 0x10000000 | dev_id}
        self.writes: list[tuple[int, int]] = []
        self.keys: list[int] = []
        self.stored: dict = {}
        if family == "F0":
            b = 0x40022000
            self.mem.update({b + 0x10: 0x80, b + 0x0C: 0})                     # CR : LOCK
            self.area = {0x1FFFF800 + 2 * i: v for i, v in enumerate([rdp, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF])}
            self._f0_load()
        elif family == "G0":
            b = 0x40022000
            self.mem.update({b + 0x14: 0xC0000000, b + 0x10: 0,
                             b + 0x20: 0xDEFFE100 | rdp, b + 0x2C: 0x0000007F, b + 0x30: 0x0000007F})
            self.stored = {a: self.mem[a] for a in (b + 0x20, b + 0x2C, b + 0x30)}
        else:
            b = 0x40023C00
            optcr = (0x0FFF00ED if family == "F4" else 0xC0FF00FD) | rdp << 8 | 1
            self.mem.update({b + 0x14: optcr, b + 0x0C: 0})
            if family == "F7":
                self.mem[b + 0x18] = 0x00400080
            self.stored = {a: self.mem[a] for a in (b + 0x14, b + 0x18) if a in self.mem}

    # ----------------------------------------------------------------- F0 : zone des option bytes
    def _f0_load(self):
        a = self.area
        rdp = a[0x1FFFF800]
        rdprt = 0 if rdp == 0xAA else 3 if rdp == 0xCC else 1
        self.mem[0x4002201C] = a[0x1FFFF806] << 24 | a[0x1FFFF804] << 16 | a[0x1FFFF802] << 8 | rdprt << 1
        self.mem[0x40022020] = a[0x1FFFF80E] << 24 | a[0x1FFFF80C] << 16 | a[0x1FFFF80A] << 8 | a[0x1FFFF808]

    def read_u32(self, addr):
        if self.family == "F0" and 0x1FFFF800 <= addr < 0x1FFFF810:
            return self.area[addr] | (~self.area[addr] & 0xFF) << 8 | self.area[addr + 2] << 16
        return self.mem.get(addr, 0)

    def write_u16(self, addr, value):
        self.writes.append((addr, value))
        cr = self.mem[0x40022010]
        assert cr & 1 << 4 and cr & 1 << 9, "OPTPG et OPTWRE requis"
        assert self.area[addr] == 0xFF, "option byte pas effacé"
        self.area[addr] = value & 0xFF

    def write_u32(self, addr, value):
        self.writes.append((addr, value))
        f = self.family
        if f == "F0":
            b = 0x40022000
            if addr == b + 0x04:
                self.keys.append(value)
                if self.keys[-2:] == [O.KEY1, O.KEY2]:
                    self.mem[b + 0x10] &= ~0x80
            elif addr == b + 0x08:
                self.keys.append(value)
                if self.keys[-2:] == [O.KEY1, O.KEY2] and not self.mem[b + 0x10] & 0x80:
                    self.mem[b + 0x10] |= 1 << 9
            elif addr == b + 0x10:
                if self.mem[b + 0x10] & 0x80 and not value & 0x80:
                    raise AssertionError("FLASH_CR verrouillé")
                if value & 1 << 6 and value & 1 << 5:            # OPTER + STRT
                    self.area = dict.fromkeys(self.area, 0xFF)
                    value &= ~(1 << 6)
                if value & 1 << 13:                              # OBL_LAUNCH
                    self._f0_load()
                    value = 0x80
                self.mem[addr] = value
            elif addr == b + 0x0C:
                self.mem[addr] &= ~value
            else:
                self.mem[addr] = value
        elif f == "G0":
            b = 0x40022000
            if addr == b + 0x08:
                self.keys.append(value)
                if self.keys[-2:] == [O.KEY1, O.KEY2]:
                    self.mem[b + 0x14] &= ~(1 << 31)
            elif addr == b + 0x0C:
                self.keys.append(value)
                if self.keys[-2:] == [O.OPTKEY1, O.OPTKEY2] and not self.mem[b + 0x14] >> 31 & 1:
                    self.mem[b + 0x14] &= ~(1 << 30)
            elif addr == b + 0x14:
                if value & 1 << 17:                              # OPTSTRT
                    assert not self.mem[addr] & 1 << 30, "OPTLOCK"
                    self.stored = {a: self.mem[a] for a in self.stored}
                    value &= ~(1 << 17)
                if value & 1 << 27:                              # OBL_LAUNCH
                    self.mem.update(self.stored)
                    value = 0xC0000000
                self.mem[addr] = value
            elif addr in (b + 0x20, b + 0x2C, b + 0x30):
                assert not self.mem[b + 0x14] & 1 << 30, "option bytes verrouillés"
                self.mem[addr] = value
            elif addr == b + 0x10:
                self.mem[addr] &= ~value
        else:
            b = 0x40023C00
            if addr == b + 0x08:
                self.keys.append(value)
                if self.keys[-2:] == [O.OPTKEY1, O.OPTKEY2]:
                    self.mem[b + 0x14] &= ~1
            elif addr in (b + 0x14, b + 0x18):
                assert not self.mem[b + 0x14] & 1 or value & 1, "OPTLOCK"
                if addr == b + 0x14 and value & 2:                # OPTSTRT
                    self.stored = {a: (self.mem[a] if a != b + 0x14 else value & ~3) for a in self.stored}
                    value &= ~2
                self.mem[addr] = value
            elif addr == b + 0x0C:
                self.mem[addr] &= ~value

    def reset(self):                                                     # F4 / F7 : rechargés
        self.mem.update({a: v | (1 if a == 0x40023C14 else 0) for a, v in self.stored.items()})


def test_decode_each_family():
    f0 = O.read_option_bytes(FakeStm32("F0", 0x448).read_u32)
    assert f0.family == "STM32F0" and f0.rdp == 0xAA and f0.rdp_level == 0
    assert f0.get("WDG_SW") == 1 and f0.get("WRP") == 0xFFFFFFFF and f0.protected() == ""
    assert "niveau 0" in f0.summary()
    g0 = O.read_option_bytes(FakeStm32("G0", 0x460).read_u32)
    assert g0.family == "STM32G0" and g0.rdp == 0xAA and g0.get("nBOOT_SEL") == 0
    assert g0.protected() == ""                                          # STRT > END : aucune page
    f4 = O.read_option_bytes(FakeStm32("F4", 0x421).read_u32)
    assert (f4.family, f4.get("BOR_LEV"), f4.get("WDG_SW"), f4.get("nWRP")) == ("STM32F4", 3, 1, 0xFF)
    assert dict((n, v) for n, v, _ in f4.rows()[1][1])["BOR_LEV"] == "BOR inactif (POR/PDR seulement)"
    f7 = O.read_option_bytes(FakeStm32("F7", 0x449).read_u32)
    rows = dict((n, v) for n, v, _ in f7.rows()[1][1])
    assert rows["BOOT_ADD0"] == "0x0080 → 0x00200000" and rows["BOOT_ADD1"] == "0x0040 → 0x00100000"
    assert f7.get("IWDG_STOP") == 1 and f7.get("WWDG_SW") == 1
    lvl1 = O.read_option_bytes(FakeStm32("F4", 0x421, rdp=0x55).read_u32)
    assert lvl1.rdp_level == 1 and "refusée" in lvl1.summary()


def test_decode_l4_read_only():
    """STM32L47x à L4Ax (RM0351, §3.7.8 à 3.7.16) : lus, jamais écrits. FLASH_OPTR est celui d'une
    Nucleo-L476RG ; les zones, des valeurs choisies pour séparer banques, bornes et zones."""
    base = 0x40022000
    mem = {O.CPUID: 0x410FC241, O.IDCODE_M3: 0x10076415, base + 0x20: 0xFFEFF8AA,
           base + 0x24: 0xFFFFFFFF, base + 0x28: 0xFFFF0000, base + 0x2C: 0xFF05FF02, base + 0x30: 0xFF00FFFF,
           base + 0x44: 0xFFFF0010, base + 0x48: 0xFFFF0020, base + 0x4C: 0xFF00FFFF, base + 0x50: 0xFFFFFFF0}
    writes = []
    ob = O.read_option_bytes(lambda a: mem.get(a, 0))
    assert (ob.family, ob.dev_id, ob.rdp, ob.rdp_level) == ("STM32L4", 0x415, 0xAA, 0)
    assert {n: ob.get(n) for n in ("BOR_LEV", "nRST_STOP", "nRST_STDBY", "nRST_SHDW", "BFB2", "DUALBANK",
                                   "nBOOT1", "SRAM2_PE", "SRAM2_RST")} == {
        "BOR_LEV": 0, "nRST_STOP": 1, "nRST_STDBY": 1, "nRST_SHDW": 1, "BFB2": 0, "DUALBANK": 1,
        "nBOOT1": 1, "SRAM2_PE": 1, "SRAM2_RST": 1}
    assert (ob.get("PCROP2_STRT"), ob.get("PCROP2_END")) == (0x10, 0x20)
    assert ob.protected() == "banque 1 pages 2-5, banque 2 pages 240-255"
    prot = {name for name, _, _ in ob.rows()[0][1]}
    assert {"RDP", "PCROP1_STRT", "WRP1A_STRT", "WRP2B_END"} <= prot and "BFB2" not in prot
    for changes in ({"nRST_STOP": 0}, {"RDP": 0xCC}, {}):
        with pytest.raises(O.OptionBytesError):
            O.write_option_bytes(lambda a: mem.get(a, 0), lambda a, v: writes.append((a, v)), changes)
    assert writes == []
    mem[base + 0x20] = 0xFFEFF8CC                                # niveau 2 : reconnu et dit
    assert O.read_option_bytes(lambda a: mem.get(a, 0)).rdp_level == 2


def chip_words(cpuid, idcode_at, idcode, flash):
    """Une puce dont seuls ces mots se lisent ; le reste lève, comme une adresse sans registre."""
    mem = {O.CPUID: cpuid, idcode_at: idcode, **flash}
    return lambda a: mem[a]


def test_decode_f1_read_only():
    """STM32F1 (RM0008, PM0075) : la STM32VLDISCOVERY (F100) telle que lue, puis chaque champ à
    part ; RDP sans niveau 2, 0xA5 pour aucune protection."""
    def read(obr, wrpr=0xFFFFFFFF, dev=0x420, area=0x5AA5):
        return O.read_option_bytes(chip_words(0x411FC231, O.IDCODE_M3, 0x10010000 | dev, {
            0x4002201C: obr, 0x40022020: wrpr, 0x1FFFF800: area}))
    ob = read(0x03FFFFFC)
    assert (ob.family, ob.dev_id, ob.rdp, ob.rdp_level) == ("STM32F1", 0x420, 0xA5, 0)
    assert "RDP 0xa5, niveau 0" in ob.summary() and "refusée" not in ob.summary() and ob.protected() == ""
    assert {v.field.name for v in ob.values} == {"WDG_SW", "nRST_STOP", "nRST_STDBY", "DATA0", "DATA1", "WRP"}
    ones = {"WDG_SW": 1, "nRST_STOP": 1, "nRST_STDBY": 1, "DATA0": 0xFF, "DATA1": 0xFF}
    for name, bit in (("WDG_SW", 2), ("nRST_STOP", 3), ("nRST_STDBY", 4), ("DATA0", 10), ("DATA1", 18)):
        got = read(0x03FFFFFC & ~(1 << bit))
        assert {n: got.get(n) for n in ones} == {**ones, name: ones[name] - 1}, name
    assert read(0x03FFFFFC, wrpr=0xFFFFFF7E).protected() == "0, 7"
    locked = read(0x03FFFFFE, area=0x00FF)
    assert locked.rdp_level == 1 and "refusée" in locked.summary()
    assert "OPTERR" in read(0x03FFFFFD).note
    assert "BFB2" in {v.field.name for v in read(0x03FFFFFC, dev=0x430).values}
    writes = []
    with pytest.raises(O.OptionBytesError):
        O.write_option_bytes(chip_words(0x411FC231, O.IDCODE_M3, 0x10016420, {
            0x4002201C: 0x03FFFFFC, 0x40022020: 0xFFFFFFFF, 0x1FFFF800: 0x5AA5}),
            lambda a, v: writes.append((a, v)), {"nRST_STOP": 0})
    assert writes == []


def test_decode_l0_read_only():
    """STM32L0x1 (RM0377, §3.7.8 à 3.7.10) : la Nucleo-L031K6 telle que lue ; les bits d'une autre
    catégorie de puces ne sont pas montrés ; WRP à 1 protège, et l'inverse en PCROP."""
    def read(optr, wrp1=0, wrp2=0, dev=0x425):
        regs = {0x4002201C: optr, 0x40022020: wrp1}
        if dev == 0x447:                                 # le seul qui ait WRPROT2
            regs[0x40022080] = wrp2
        return O.read_option_bytes(chip_words(0x410CC601, O.IDCODE_M0, 0x20080000 | dev, regs))
    ob = read(0x807000AA)
    assert (ob.family, ob.dev_id, ob.rdp, ob.rdp_level) == ("STM32L0", 0x425, 0xAA, 0)
    assert {v.field.name: v.value for v in ob.values} == {
        "WPRMOD": 0, "BOR_LEV": 0, "WDG_SW": 1, "nRST_STOP": 1, "nRST_STDBY": 1, "nBOOT1": 1, "WRP": 0}
    assert ob.protected() == "" and "inactif" in dict((n, v) for n, v, _ in ob.rows()[1][1])["BOR_LEV"]
    assert "2,7" in dict((n, v) for n, v, _ in read(0x807B00AA).rows()[1][1])["BOR_LEV"]
    assert read(0x807000AA, wrp1=0x81).protected() == "0, 7"
    assert read(0x807001AA, wrp1=0xFFFFFF7E).protected() == "0, 7"
    assert read(0x807000CC).rdp_level == 2 and read(0x80700000).rdp_level == 1
    assert {"nBOOT0", "nBOOT_SEL"} <= {v.field.name for v in read(0x807000AA, dev=0x457).values}
    big = read(0x80F000AA, wrp2=0x8001, dev=0x447)
    assert big.get("BFB2") == 1 and big.protected() == "32, 47"


@pytest.mark.parametrize("family,dev,changes", [
    ("F0", 0x448, {"WDG_SW": 0, "DATA0": 0x5A, "WRP": 0xFFFFFFFE}),
    ("G0", 0x460, {"nRST_STOP": 0, "WRP1A_STRT": 0, "WRP1A_END": 3}),
    ("F4", 0x421, {"BOR_LEV": 1, "nWRP": 0xFE}),
    ("F7", 0x449, {"BOR_LEV": 2, "BOOT_ADD0": 0x2000}),
])
def test_safe_write_then_load(family, dev, changes):
    chip = FakeStm32(family, dev)
    O.write_option_bytes(chip.read_u32, chip.write_u32, changes, chip.write_u16, sleep=lambda s: None)
    if not O.launch(chip.read_u32, chip.write_u32, O.read_option_bytes(chip.read_u32).family):
        chip.reset()                                                     # F4 / F7 : au reset
    ob = O.read_option_bytes(chip.read_u32)
    assert {k: ob.get(k) for k in changes} == changes
    assert ob.rdp == 0xAA and ob.rdp_level == 0                          # RDP intact
    if family == "F0":
        assert chip.area[0x1FFFF800] == 0xAA and (0x1FFFF800, 0xAA) in chip.writes
        assert ob.protected() == "0"
    if family == "G0":
        assert ob.protected() == "pages 0-3"
    if family in ("F4", "F7"):
        assert chip.read_u32(0x40023C14) & 1                             # reverrouillé
    assert O.KEY1 in chip.keys or O.OPTKEY1 in chip.keys


@pytest.mark.parametrize("family, dev, field, refused, ok", [
    ("F0", 0x448, {"DATA0": 0xA5}, 1, True),        # F072 par OpenOCD : constaté sur carte
    ("F0", 0x448, {"DATA0": 0xA5}, 9, False),       # sonde perdue : l'erreur est rendue
    ("F4", 0x421, {"nRST_STDBY": 0}, 1, False)])    # pas d'OBL_LAUNCH : reset ordinaire
def test_reset_refused_after_obl_launch(monkeypatch, family, dev, field, refused, ok):
    """OBL_LAUNCH redémarre la puce sous la sonde : le premier « reset halt » d'OpenOCD est
    refusé, l'écriture a pourtant réussi. Il est refait, et les option bytes relus."""
    from types import SimpleNamespace

    from gdbtrace.core import scripting
    chip, resets = FakeStm32(family, dev), []

    def reset():
        resets.append(1)
        if len(resets) <= refused:
            raise RuntimeError("Protocol error with Rcmd: FC.")
        if family == "F4":
            chip.reset()
    s = SimpleNamespace(read_u32=chip.read_u32, write_u32=chip.write_u32, reset=reset,
                        write_memory=lambda a, b: chip.write_u16(a, int.from_bytes(b, "little")))
    api = SimpleNamespace(s=s, _need_cortex_m=lambda what: None, _need_stopped=lambda: None)
    monkeypatch.setattr(scripting.time, "sleep", lambda t: None)
    call = lambda: scripting.ScriptAPI.option_bytes_set(api, confirm=True, **field)
    if ok:
        ob = call()
        assert len(resets) == refused + 1 and all(ob.get(k) == v for k, v in field.items())
    else:
        with pytest.raises(RuntimeError, match="Protocol error"):
            call()
        assert len(resets) == (4 if family == "F0" else 1)


def test_refusals():
    chip = FakeStm32("F4", 0x421)
    for changes, why in (({"RDP": 0xBB}, "jamais modifié"), ({"SPRMOD": 1}, "non modifiable"),
                         ({"BOR_LEV": 4}, "hors de"), ({"FOO": 1}, "champ inconnu")):
        with pytest.raises(O.OptionBytesError, match=why):
            O.write_option_bytes(chip.read_u32, chip.write_u32, changes)
    with pytest.raises(O.OptionBytesError, match="non modifiable"):
        g0 = FakeStm32("G0", 0x460)
        O.write_option_bytes(g0.read_u32, g0.write_u32, {"DUAL_BANK": 1})
    lvl1 = FakeStm32("F7", 0x449, rdp=0x55)
    with pytest.raises(O.OptionBytesError, match="niveau 1"):
        O.write_option_bytes(lvl1.read_u32, lvl1.write_u32, {"BOR_LEV": 1})
    assert not [a for a, _ in chip.writes]                               # rien écrit
    n6 = {O.CPUID: 0x410FD220, O.IDCODE_N6: 0x486}
    assert "OTP" in O.read_option_bytes(lambda a: n6.get(a, 0)).summary()
    other = {O.CPUID: 0x410FC240, O.IDCODE_M3: 0x413}
    assert "non pris en charge" in O.read_option_bytes(lambda a: other.get(a, 0)).summary()


@needs_qemu
def test_qemu_and_mcp(elf):
    """QEMU n'émule pas de STM32 : dit, par l'API et l'outil MCP."""
    from test_mcp import Client
    c = Client()
    try:
        c("connect", args=f"{elf}")
        text = c("option_bytes")
        assert "pas une puce STM32 (QEMU ?)" in text, text
        assert "confirm" in c("option_bytes_set", fields={"BOR_LEV": 1}, ok=False)
    finally:
        c.close()


def test_board_write_is_opt_in():
    """L'écriture sur carte n'est éprouvée qu'avec GDBTRACE_OB_WRITE=1 (tests/boards.py)."""
    import boards
    assert hasattr(boards, "option_bytes_passes")
    assert os.environ.get("GDBTRACE_OB_WRITE") in (None, "", "0", "1")


@needs_qemu
def test_system_view_tab(elf, tmp_path):
    if not os.environ.get("DISPLAY"):
        pytest.skip("pas de DISPLAY")
    from test_gui import close_app, pump

    from gdbtrace.core.session import Session
    from gdbtrace.core.target import QemuTarget, free_port
    from gdbtrace.gui.app import App
    from gdbtrace.views.system import SystemView
    app = App(layout_file=str(tmp_path / "layout.json"))
    try:
        s = Session()
        s.connect(elf, QemuTarget(elf=elf, gdb_port=free_port()))
        app.attach(s)
        assert pump(app, lambda: s.state == "stopped")
        v = app.views.show(SystemView)
        v.set_state({"tab": "Option bytes"})
        app.root.update()
        v.refresh_option_bytes(force=True)
        assert "pas une puce STM32" in v.ob_info.cget("text")
        # décodage rendu (puce simulée) : sections, champs sûrs, RDP grisé
        v.render_option_bytes(O.read_option_bytes(FakeStm32("F4", 0x421).read_u32))
        sections = [v.ob_tree.item(i, "text") for i in v.ob_tree.get_children()]
        assert sections == ["Protection", "Utilisateur"]
        assert v.ob_tree.item("ob:RDP", "values")[0] == "0xaa"
        assert "dim" in v.ob_tree.item("ob:SPRMOD", "tags")
    finally:
        close_app(app)
