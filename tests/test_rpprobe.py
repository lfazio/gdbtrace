"""RP2350 sans carte : port de trace capturé par une sonde debugprobe (trace/rpprobe.py).

`FakeProbe` reproduit le firmware de la sonde (src/trace_capture.c, branche feature/tpiu-capture)
sur le flux d'octets que sort le TPIU : échantillons rangés deux par octet, mode brut, mode
compressé (alignement sur le mot de repos, puis tous les mots de repos jetés par la seconde
machine d'état), anneau qui tourne. `continuous` glisse des demi-synchros au milieu des trames,
comme le TPIU de la RP2350 en mode continu. Le même modèle sert à comparer une capture réelle (test sur carte)."""
import random

import pytest

from gdbtrace.trace import rpfifo, rpprobe, tpiu
from gdbtrace.trace.chips import RP2350
from gdbtrace.trace.rpprobe import IDLE_FULL, MODE_RAW, MODE_SQUASH, ProbeError
from test_rpfifo import BUF, FakeCore

IDLE = tpiu.FULL_SYNC * 64
HALF_IDLE = tpiu.HALF_SYNC * 128               # le repos mesuré sur la RP2350
PAD_RESET = 0x116                              # pad au reset : isolé, entrée, 4 mA, tirage bas
SERIAL = "TEST0001"
FFCR, FFSR = RP2350.tpiu + rpprobe.FFCR, RP2350.tpiu + rpprobe.FFSR


class TpiuCore(FakeCore):
    """Le TPIU de la RP2350 tel que mesuré : EnFTC lu à 1, EnFCont ignoré formateur en marche ;
    StopFl puis un vidage manuel l'arrêtent (FFSR.FtStopped), une écriture sans StopFl le
    relance."""

    def __init__(self, cpu: int = 0):
        super().__init__(cpu)
        self.regs[FFCR] = rpprobe.FFCR_ENFTC | rpprobe.FFCR_FONFLIN
        self.stopped = False
        self.mode_writes = []
        self.pc = 0x10000400                        # dans le firmware
        self.disconnect_hooks = []

    def add_disconnect_hook(self, fn) -> None:
        self.disconnect_hooks.append(fn)

    def sdk_start(self) -> None:
        """Démarrage du firmware : le Pico SDK remet IO_BANK0 et les pads, pas le TPIU."""
        for n in rpprobe.TRACE_PINS:
            self.regs[rpprobe.IO_BANK0 + 8 * n + 4] = 0x1F
            self.regs[rpprobe.PADS_BANK0 + 4 + 4 * n] = PAD_RESET

    def register(self, name: str) -> int:
        assert name == "pc"
        return self.pc

    def system_reset(self) -> None:
        """Reset système : broches et TPIU rendus, cœur arrêté dans la ROM de démarrage."""
        self.sdk_start()
        self.regs[RP2350.tpiu + rpprobe.CSPSR] = 1
        self.regs[FFCR] = rpprobe.FFCR_ENFTC
        self.stopped = False
        self.pc = 0xA0

    def read_u32(self, addr: int) -> int:
        if addr == FFSR:
            return rpprobe.FFSR_FTSTOPPED if self.stopped else 0
        return super().read_u32(addr)

    def write_u32(self, addr: int, value: int) -> None:
        if addr == FFCR:
            old = self.regs.get(FFCR, 0)
            if not self.stopped:
                value = value & ~rpprobe.FFCR_ENFCONT | old & rpprobe.FFCR_ENFCONT
            value |= rpprobe.FFCR_ENFTC
            if value & rpprobe.FFCR_STOPFL and value & rpprobe.FFCR_FONMAN:
                self.stopped = True
            elif not value & rpprobe.FFCR_STOPFL:
                self.stopped = False
            self.mode_writes.append(value)
        super().write_u32(addr, value)


def nibbles(stream: bytes, width: int = 4) -> list[int]:
    """Octets du TPIU → échantillons du port, bits de poids faible d'abord."""
    mask = (1 << width) - 1
    return [b >> k & mask for b in stream for k in range(0, 8, width)]


def pack(samples: list[int], width: int = 4) -> bytes:
    """Échantillons rangés à partir des bits de poids faible ; mots entiers seulement."""
    per = 32 // width
    n = len(samples) // per * per
    value = 0
    for k, v in enumerate(samples[:n]):
        value |= v << k * width
    return value.to_bytes(n * width // 8, "little")


def word_of(samples: list[int], width: int = 4) -> int:
    return int.from_bytes(pack(samples, width), "little")


def squash(samples: list[int], idle: int, width: int = 4) -> tuple[bytes, bool]:
    """Le mode compressé : l'échantillonneur s'aligne (vérifié après chaque période de
    l'horloge), puis pousse des mots de 32 bits ; la seconde machine d'état jette les mots de
    repos."""
    per = 32 // width
    i = per
    while i <= len(samples) and word_of(samples[i - per:i], width) != idle:
        i += 2
    if i > len(samples):
        return b"", False
    out = []
    while i + per <= len(samples):
        w = word_of(samples[i:i + per], width)
        i += per
        if w != idle:
            out.append(w)
    return b"".join(w.to_bytes(4, "little") for w in out), True


def continuous(stream: bytes, seed: int = 3) -> bytes:
    """Le TPIU de la RP2350 en mode continu : des demi-synchros entre deux demi-mots
    quelconques, au milieu des trames aussi."""
    rng = random.Random(seed)
    out = bytearray()
    for i in range(0, len(stream), 2):
        if rng.random() < 0.3:
            out += tpiu.HALF_SYNC * rng.randrange(1, 4)
        out += stream[i:i + 2]
    return bytes(out)


class FakeProbe:
    """Le firmware de la sonde, sur le flux du TPIU d'une exécution (`port`). `edge` : front où
    le TPIU commence un octet ; `good` : délais d'échantillonnage qui lisent juste."""

    def __init__(self, ring: int = 4096, edge: int = 1, good=range(1, 5), seed: int = 1,
                 width: int = 4):
        self.serial = SERIAL
        self.ring, self.edge, self.good, self.width = ring, edge, set(good), width
        self.port = IDLE
        self.toggling = True
        self.rng = random.Random(seed)
        self.params = None
        self.data, self.total, self.aligned, self.frozen = b"", 0, False, False
        self.starts = []

    def info(self):
        return rpprobe.ProbeInfo(7, 8, 4, self.ring, 150_000_000)

    def start(self, mode, delay, first_edge=1, idle=IDLE_FULL, width=4):
        assert width == self.width                  # le TPIU et la sonde sur la même largeur
        self.params = (mode, delay, first_edge, idle)
        self.starts.append(self.params)
        self.frozen = False

    def stop(self):
        mode, delay, first_edge, idle = self.params
        w = self.width
        samples = nibbles(self.port, w)
        # la machine d'état démarre à un front quelconque du bon type ; le TPIU commence ses
        # octets au front `edge`
        skip = 2 * self.rng.randrange(0, 8) + (0 if first_edge == self.edge else 1)
        samples = samples[skip:]
        if delay not in self.good:              # échantillonné pendant les transitions
            samples = [self.rng.randrange(1 << w) for _ in samples]
        if mode == MODE_RAW:
            data, self.aligned = pack(samples, w), False
        else:
            data, self.aligned = squash(samples, idle, w)
        self.total = len(data)
        self.data = data[-self.ring:]
        self.frozen = True

    def status(self):
        valid = len(self.data)
        return rpprobe.ProbeStatus(2 if self.frozen else 1, False, self.toggling, 0, 0, self.total,
                                   self.ring, self.total % self.ring if self.total > self.ring else 0,
                                   valid, self.params[0] if self.params else 0, self.aligned,
                                   self.params[2] if self.params else 1, self.width)

    def read(self, offset, length):
        return self.data[offset:offset + length]


# ====================================================================== échantillons, calibrage
def test_samples_to_tpiu_bytes_in_either_phase():
    stream = IDLE + tpiu.frame_streams([(2, bytes(range(1, 40)))]) + IDLE
    s = nibbles(stream)
    for phase in (0, 1):
        raw = pack(s[phase:])
        assert rpprobe.best_phase(raw) == (phase, pytest.approx(rpprobe.best_phase(raw)[1]))
        assert stream[phase:].startswith(rpprobe.tpiu_bytes(raw, phase)[:len(stream) - 8])
    assert rpprobe.idle_share(IDLE) == 1.0 and rpprobe.idle_share(b"\x00" * 8) == 0.0
    assert rpprobe.best_phase(pack(nibbles(IDLE)[1:]))[0] == 1


@pytest.mark.parametrize("width", [4, 2, 1])
@pytest.mark.parametrize("edge", [1, 0])
def test_calibrate_takes_the_middle_of_the_good_delays(edge, width):
    p = FakeProbe(edge=edge, good=range(1, 6), width=width)
    cal = rpprobe.calibrate(p, width=width)
    assert cal.delay == 3 and cal.first_edge == edge and cal.idle_word == IDLE_FULL
    assert all(mode == MODE_RAW and fe == 1 for mode, _, fe, _ in p.starts)
    assert "3 cycles après chaque front (bons : 1-5)" in cal.describe()
    assert ("montant" if edge else "descendant") in cal.describe()


def test_calibrate_half_sync_idle():
    p = FakeProbe(good={2})
    p.port = tpiu.HALF_SYNC * 256
    cal = rpprobe.calibrate(p)
    assert (cal.delay, cal.idle_word) == (2, rpprobe.IDLE_HALF)


def test_calibrate_says_why_it_fails():
    p = FakeProbe()
    p.toggling = False
    with pytest.raises(ProbeError, match="TRACECLK immobile"):
        rpprobe.calibrate(p)
    with pytest.raises(ProbeError, match="trop rapide"):
        rpprobe.calibrate(FakeProbe(good=()))


# ====================================================================== mode compressé
@pytest.mark.parametrize("width", [4, 2, 1])
def test_squash_drops_the_idle_words(width):
    data = [bytes(range(k, k + 37)) for k in (1, 60, 120)]
    stream = (IDLE + tpiu.frame_streams([(2, data[0])]) + IDLE * 10
              + tpiu.frame_streams([(2, data[1]), (3, data[2])]) + IDLE * 10)
    for edge in (0, 1):
        p = FakeProbe(ring=1 << 20, edge=edge, width=width)
        p.port = stream
        p.start(MODE_SQUASH, 2, edge, width=width)
        p.stop()
        assert p.aligned
        assert tpiu.FULL_SYNC not in p.data
        chunks = tpiu.TpiuDeformatter(synced=True).feed(p.data)
        got = {sid: b"".join(c for i, c in chunks if i == sid) for sid in (2, 3)}
        assert got == {2: data[0] + data[1], 3: data[2]}
    p.start(MODE_SQUASH, 2, 0, width=width)     # mauvais front : jamais aligné
    p.stop()
    assert not p.aligned and p.data == b""


# ====================================================================== capture
def capture(probe=None, width=4, **kw):
    s = TpiuCore(0)
    probe = probe or FakeProbe(width=width, **kw)
    cap = rpprobe.PinCapture(s, RP2350, probe, width=width)
    return s, probe, cap


def test_setup_programs_pins_tpiu_and_calibrates():
    s, p, cap = capture()
    s.regs[rpfifo.TRCPRGCTLR] = 1               # laissé allumé par une session précédente
    log = cap.setup()
    for n in rpprobe.TRACE_PINS:                # menées le temps du calibrage, rendues ensuite
        assert s.regs[rpprobe.IO_BANK0 + 8 * n + 4] == rpprobe.FUNC_NULL
        assert s.regs[rpprobe.PADS_BANK0 + 4 + 4 * n] == rpprobe.PAD_TRACE
    assert s.regs[RP2350.tpiu + rpprobe.CSPSR] == 1 << 3
    assert s.regs[FFCR] == rpprobe.FFCR_ENFTC | rpprobe.FFCR_ENFCONT | rpprobe.FFCR_FONFLIN
    assert s.regs[rpfifo.TRCPRGCTLR] == 0 and s.flushes == 2   # arrêt du formateur, calibrage
    assert cap.calibration.delay == 3 and cap.size == 4096
    assert any("anneau de 4 Ko" in line and "GPIO 7" in line for line in log)
    assert "dans la sonde" == cap.where


def test_pins_driven_only_while_the_probe_captures():
    s, p, cap = capture()
    pin = rpprobe.IO_BANK0 + 8 * rpprobe.TRACE_PINS[0] + 4
    driven = []
    start, stop = p.start, p.stop
    p.start = lambda *a, **kw: (driven.append(("start", s.regs.get(pin))), start(*a, **kw))[1]
    p.stop = lambda: (driven.append(("stop", s.regs.get(pin))), stop())[1]
    cap.setup()
    assert driven and all(v == rpprobe.FUNC_TRACE for _, v in driven)   # calibrage
    assert s.regs[pin] == rpprobe.FUNC_NULL
    driven.clear()
    cap.restart()
    assert driven == [("start", rpprobe.FUNC_TRACE)] and s.regs[pin] == rpprobe.FUNC_TRACE
    p.port = IDLE + tpiu.frame_streams([(2, b"abc")]) + IDLE
    assert cap.collect() == b"abc"
    assert driven[-1] == ("stop", rpprobe.FUNC_TRACE) and s.regs[pin] == rpprobe.FUNC_NULL
    cap.restart()                               # déconnexion cible en marche : rendues
    assert s.regs[pin] == rpprobe.FUNC_TRACE and len(s.disconnect_hooks) == 1
    s.disconnect_hooks[0]()
    assert all(s.regs[rpprobe.IO_BANK0 + 8 * n + 4] == rpprobe.FUNC_NULL for n in rpprobe.TRACE_PINS)
    assert not s.regs[FFCR] & rpprobe.FFCR_ENFCONT     # formateur rendu en mode normal


def test_fifo_capture_removes_a_continuous_mode_left_behind():
    """Une session de la sonde finie sans déconnexion propre laisse le TPIU en mode continu (un
    reset ne le remet pas) : la FIFO de capture le retire, formateur arrêté d'abord ; sinon elle
    ne recevrait que des synchros (mesuré : débordée à chaque exécution)."""
    s, p, cap = capture()
    cap.setup()
    assert s.regs[FFCR] & rpprobe.FFCR_ENFCONT
    s.mode_writes.clear()
    rpfifo.FifoCapture(s, RP2350, BUF, 4096).setup()
    assert s.regs[FFCR] & rpprobe.FFCR_ENFTC and not s.regs[FFCR] & rpprobe.FFCR_ENFCONT
    assert any(v & rpprobe.FFCR_STOPFL for v in s.mode_writes)


def test_continuous_mode_needs_the_formatter_stopped():
    s, p, cap = capture()
    s.write_u32(FFCR, rpprobe.FFCR_ENFCONT)          # en marche : ignoré
    assert not s.regs[FFCR] & rpprobe.FFCR_ENFCONT
    cap.setup()
    assert s.regs[FFCR] & rpprobe.FFCR_ENFCONT and not s.stopped
    assert any(v & rpprobe.FFCR_STOPFL for v in s.mode_writes)
    s.stopped = True                                # TPIU qui refuse le mode continu
    s.regs[FFCR] = rpprobe.FFCR_ENFTC
    s.write_u32 = lambda addr, value: FakeCore.write_u32(
        s, addr, value & ~rpprobe.FFCR_ENFCONT if addr == FFCR else value)
    with pytest.raises(RuntimeError, match="mode continu refusé"):
        cap._formatter(continuous=True)


def test_collect_splits_the_streams_of_a_run():
    s0, p, cap = capture()
    s1 = FakeCore(1)
    cap.setup()
    cap.add_core("cpu1", s1)
    cap.itm = True
    etm0, etm1, itm = bytes(range(1, 90)), bytes(range(100, 150)), b"\x01A\x01B"
    cap.restart()
    assert p.params == (MODE_SQUASH, 3, 1, IDLE_FULL)
    assert s0.regs[rpfifo.TRCPRGCTLR] == 1 and s1.regs[rpfifo.TRCPRGCTLR] == 1
    p.port = IDLE + tpiu.frame_streams([(2, etm0[:50]), (3, etm1), (1, itm)]) + IDLE * 3 \
        + tpiu.frame_streams([(2, etm0[50:])]) + IDLE * 50
    data = cap.collect()
    assert data == etm0 and cap.last_streams[3] == etm1 and cap.last_streams[1] == itm
    assert not cap.last_wrapped and cap.runs == 1 and cap.lost == 0
    assert s0.regs[rpfifo.TRCPRGCTLR] == 0 and s1.regs[rpfifo.TRCPRGCTLR] == 0
    assert s0.flushes == 3                      # mise en place (2), puis la dernière trame
    assert "1 exécution, 89 octets ETM" in cap.describe()


@pytest.mark.parametrize("width", [2, 1])
def test_narrow_port(width):
    s, p, cap = capture(width=width)
    log = cap.setup()
    assert s.regs[RP2350.tpiu + rpprobe.CSPSR] == 1 << (width - 1)
    assert rpprobe.IO_BANK0 + 8 * (2 + width) + 4 not in s.regs   # broches sans trace laissées
    assert any(f"port de {width} bit" in line for line in log)
    cap.restart()
    etm = bytes(range(1, 120))
    p.port = IDLE + tpiu.frame_streams([(2, etm)]) + IDLE * 8
    assert cap.collect() == etm


def test_strip_half_syncs_on_the_16_bit_grid():
    h, f = tpiu.HALF_SYNC, tpiu.FULL_SYNC
    data = h + b"\x01\xff" + b"\x7f\x02" + h * 2 + f + h + b"\x03\x04" + f + b"\x05"
    assert rpprobe.strip_half_syncs(data) == b"\x01\xff\x7f\x02" + f + b"\x03\x04" + f
    # synchro complète dont la seconde moitié est partie avec un mot de repos (FF 7F FF 7F)
    assert rpprobe.strip_half_syncs(b"\x01\x02\xff\xff" + b"\x06\x07") == b"\x01\x02" + f + b"\x06\x07"


@pytest.mark.parametrize("width", [4, 2, 1])
def test_half_syncs_inside_frames(width):
    s, p, cap = capture(width=width)
    p.port = HALF_IDLE
    cap.setup()
    assert cap.calibration.idle_word == rpprobe.IDLE_HALF
    cap.restart()
    etm = bytes(range(1, 200)) + b"\xff\x7f\x7f\xff" * 20     # FF 7F de la trace : gardés
    p.port = HALF_IDLE + continuous(tpiu.frame_streams([(2, etm[:150])]) + tpiu.FULL_SYNC
                                    + tpiu.frame_streams([(2, etm[150:])])) + HALF_IDLE
    assert cap.collect() == etm


def test_collect_after_the_ring_wrapped():
    s, p, cap = capture(ring=1024)
    p.port = HALF_IDLE
    cap.setup()
    cap.restart()
    chunks = [bytes([j]) * 30 for j in range(1, 60)]
    # synchros complètes entre les trames (FSCR) : elles alignent les trames d'un anneau qui a
    # tourné ; le repos (demi-synchros) est jeté par la sonde
    p.port = HALF_IDLE + continuous(b"".join(tpiu.frame_streams([(2, c)]) + tpiu.FULL_SYNC
                                             for c in chunks)) + HALF_IDLE
    data = cap.collect()
    assert cap.last_wrapped and cap.wraps == 1
    assert data and b"".join(chunks).endswith(data) and data.endswith(chunks[-1])
    assert "1 tampon plein" in cap.describe()


def test_run_lost_after_a_reset_and_pins_programmed_again():
    s, p, cap = capture()
    cap.setup()
    cap.restart()
    s.regs[rpprobe.IO_BANK0 + 8 + 4] = 0x1F     # reset système : broches et TPIU rendus
    s.regs[RP2350.tpiu + rpprobe.CSPSR] = 1
    s.regs[FFCR] = rpprobe.FFCR_ENFTC
    p.port = IDLE + tpiu.frame_streams([(2, b"abc")]) + IDLE
    assert cap.collect() == b"" and cap.lost == 1
    assert "1 exécution sans trace (broches remises à zéro" in cap.describe()
    cap.restart()
    assert s.regs[rpprobe.IO_BANK0 + 8 + 4] == rpprobe.FUNC_TRACE
    assert s.regs[FFCR] & rpprobe.FFCR_ENFCONT
    assert cap.collect() == b"abc" and cap.lost == 1


def test_firmware_start_resets_the_pads_not_the_tpiu():
    s, p, cap = capture()
    cap.setup()
    cap.restart()
    s.sdk_start()                               # firmware redémarré en route : TPIU intact
    p.port = IDLE + tpiu.frame_streams([(2, b"perdu")]) + IDLE
    assert cap.collect() == b"" and cap.lost == 1
    p.port = IDLE
    cap.restart()                               # pads refaits (isolation levée), calibré
    assert s.regs[rpprobe.PADS_BANK0 + 4 + 4] == rpprobe.PAD_TRACE
    assert s.regs[rpprobe.IO_BANK0 + 8 + 4] == rpprobe.FUNC_TRACE
    assert any("calibré à nouveau" in n for n in cap.notes)
    p.port = IDLE + tpiu.frame_streams([(2, b"abc")]) + IDLE
    assert cap.collect() == b"abc"


def test_calibration_waits_for_the_firmware_after_a_reset():
    s, p, cap = capture()
    s.system_reset()                            # --program : arrêtée dans la ROM de démarrage
    log = cap.setup()
    assert cap.calibration is None and not p.starts
    assert any("calibrage à la première reprise" in line for line in log)
    cap.restart()                               # exécution depuis la ROM : pas de capture
    assert not p.starts and not s.regs.get(rpfifo.TRCPRGCTLR, 0)   # ETM laissé coupé
    s.sdk_start()                               # le Pico SDK remet broches et pads, pas le TPIU
    s.pc = 0x10000400
    p.port = IDLE + tpiu.frame_streams([(2, b"perdu")]) + IDLE
    assert cap.collect() == b"" and cap.lost == 1 and cap.runs == 1
    p.port = IDLE                               # arrêtée dans le firmware, ETM coupé
    cap.restart()                               # broches refaites, calibrage fait
    assert cap.calibration.delay == 3 and p.starts[-1] == (MODE_SQUASH, 3, 1, IDLE_FULL)
    assert any("calibré à nouveau" in n for n in cap.notes)
    p.port = IDLE + tpiu.frame_streams([(2, b"trace")]) + IDLE
    assert cap.collect() == b"trace" and cap.lost == 1


def test_failed_restart_loses_the_run():
    s, p, cap = capture()
    cap.setup()
    cap.restart()
    p.port = IDLE + tpiu.frame_streams([(2, b"premier")]) + IDLE
    assert cap.collect() == b"premier"
    s.system_reset()
    s.pc = 0x10000400
    p.good = set()                              # calibrage impossible (horloge trop rapide)
    with pytest.raises(ProbeError, match="aucun délai"):
        cap.restart()
    assert cap.collect() == b"" and cap.lost == 1   # pas l'anneau de l'exécution précédente


def test_run_without_idle_seen_by_the_probe():
    s, p, cap = capture()
    cap.setup()
    cap.restart()
    p.port = bytes(range(200))                  # jamais le mot de repos
    assert cap.collect() == b"" and cap.unaligned == 1
    assert "sans repos du port vu par la sonde" in cap.describe()


def test_only_on_a_rp2350():
    from gdbtrace.trace.chips import STM32N6
    with pytest.raises(ValueError, match="RP2350 seulement"):
        rpprobe.PinCapture(TpiuCore(), STM32N6, FakeProbe())


def test_missing_pyusb_is_said(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_usb(name, *a, **kw):
        if name.startswith("usb"):
            raise ImportError(name)
        return real(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", no_usb)
    with pytest.raises(ProbeError, match="pyusb manquant"):
        rpprobe.UsbProbe.find()
