"""RP2350 sans carte : FIFO de capture de la trace (trace/rpfifo.py) sur une mémoire simulée,
flux des deux cœurs, ITM, détection de la puce, arrêt croisé par les CTI (core/cti.py)."""
import threading
import time
from types import SimpleNamespace

import pytest

from gdbtrace.core import cti
from gdbtrace.core.session import Breakpoint
from gdbtrace.core.target import OpenOcdTarget
from gdbtrace.trace import rpfifo, tpiu
from gdbtrace.trace.chips import RP2350, detect_chip
from gdbtrace.trace.config import SwoConfig
from gdbtrace.trace.manager import _ETM_GAP, TraceManager, _CoreStream
from gdbtrace.trace.swo import TraceSession

BUF = 0x20008000


class FakeCore:
    """Session d'un cœur de la RP2350 : registres dans un dictionnaire, tampon de la capture."""

    def __init__(self, cpu: int = 0, size: int = 4096):
        self.cpu = cpu
        self.regs: dict[int, int] = {}
        self.writes: list[tuple[int, int]] = []
        self.ring = bytearray(size)
        self.state = "stopped"
        self.flushes = 0                                # vidages du TPIU (FOnMan)

    def read_u32(self, addr: int) -> int:
        if addr == rpfifo.SIO_CPUID:
            return self.cpu
        if addr == rpfifo.RESETS_DONE:
            return rpfifo.RESETS_DMA
        if addr == rpfifo.TRCSTATR:
            return 1                                    # ETM au repos
        if addr == rpfifo.DMA_ABORT:
            return 0
        return self.regs.get(addr, 0)

    def write_u32(self, addr: int, value: int) -> None:
        self.writes.append((addr, value))
        if addr == rpfifo.ACCESSCTRL_TRACE:             # mot de passe retiré à la relecture
            value &= 0xFF
        if addr == RP2350.tpiu + rpfifo.FFCR and value & rpfifo.FFCR_FONMAN:
            self.flushes += 1                           # vidage fait aussitôt : FOnMan retombe
            value &= ~rpfifo.FFCR_FONMAN
        self.regs[addr] = value

    def read_memory(self, addr: int, n: int) -> bytes:
        off = addr - BUF
        assert 0 <= off and off + n <= len(self.ring)
        return bytes(self.ring[off:off + n])

    def ran(self, stream: bytes, fifo_overflow: bool = False) -> None:
        """Le DMA a écrit `stream` dans l'anneau depuis le début du tampon."""
        assert len(stream) % 4 == 0
        size = len(self.ring)
        for k, b in enumerate(stream):
            self.ring[k % size] = b
        ch = rpfifo.DMA_BASE + 0x40 * 15
        self.regs[ch + rpfifo.TRANS_COUNT] = rpfifo.COUNT0 - len(stream) // 4
        self.regs[rpfifo.FIFO_CTRL] = rpfifo.FIFO_OVERFLOW if fifo_overflow else 0


def words(data: bytes) -> bytes:
    return data + bytes(-len(data) % 4)


# ====================================================================== tampon, programmation
def test_ring_size_bounds():
    assert rpfifo.ring_size(1024) == 10 and rpfifo.ring_size(32768) == 15
    for bad in (512, 3000, 65536):
        with pytest.raises(ValueError, match="1 Ko à 32 Ko"):
            rpfifo.ring_size(bad)
    with pytest.raises(ValueError, match="aligné sur sa taille"):
        rpfifo.FifoCapture(FakeCore(), RP2350, BUF + 0x400, 4096)


def test_setup_programs_dma_tpiu_and_funnel():
    s = FakeCore()
    cap = rpfifo.FifoCapture(s, RP2350, BUF, 4096)
    log = cap.setup()
    assert s.regs[rpfifo.ACCESSCTRL_TRACE] & rpfifo.ACCESSCTRL_DMA
    assert (rpfifo.ACCESSCTRL_TRACE, rpfifo.ACCESSCTRL_PASSWORD | rpfifo.ACCESSCTRL_DMA) in s.writes
    assert s.regs[RP2350.tpiu + rpfifo.CSPSR] == 1 << 31            # port de 32 bits
    assert s.regs[RP2350.tpiu + rpfifo.FFCR] == rpfifo.FFCR_ENFTC | rpfifo.FFCR_FONFLIN
    assert s.regs[RP2350.funnel] == 0x300 | 0x2                    # ETM du cœur 0 seul
    ch = rpfifo.DMA_BASE + 0x40 * 15
    ctrl = s.regs[ch + rpfifo.CTRL_TRIG]
    assert ctrl & 0xF00 == 12 << 8 and ctrl >> 17 & 0x3F == rpfifo.DREQ_CORESIGHT
    assert s.regs[ch + rpfifo.WRITE_ADDR] == BUF
    # cycle à vide : FIFO relâchée puis vidée ; elle reste tenue vide jusqu'à la reprise
    assert (rpfifo.FIFO_CTRL, 0) in s.writes and s.flushes == 2
    assert s.regs[rpfifo.FIFO_CTRL] & rpfifo.FIFO_FLUSH
    assert [v for a, v in s.writes if a == rpfifo.TRCPRGCTLR] == [1, 0]
    assert any("anneau de 4 Ko" in line for line in log)
    cap.restart()
    assert s.regs[rpfifo.FIFO_CTRL] == 0 and s.flushes == 3      # vidé avant d'être relâché
    # le canal relu porte BUSY : c'est encore le nôtre ; un autre réglage est celui du firmware
    s.regs[ch + rpfifo.CTRL_TRIG] = ctrl | rpfifo.CTRL_BUSY
    cap.setup()
    s.regs[ch + rpfifo.CTRL_TRIG] = rpfifo.CTRL_EN | rpfifo.CTRL_BUSY
    with pytest.raises(RuntimeError, match="occupé par le firmware"):
        cap.setup()


def test_funnel_opens_two_inputs_at_most():
    """Entrées : ITM du cœur k = 2k, son ETM = 2k + 1 ; l'ITM cède la place aux deux ETM."""
    s0, s1 = FakeCore(0), FakeCore(1)
    cap = rpfifo.FifoCapture(s0, RP2350, BUF, 4096)
    cap.setup()
    cap.set_itm(True)
    assert cap.ports == 0x3 and not cap.notes
    cap.add_core("cpu1", s1)
    assert cap.ports == 0xA and "ITM non capturé" in cap.notes[0]
    assert "ITM non capturé" in cap.describe()
    alone = rpfifo.FifoCapture(s1, RP2350, BUF, 4096, etm=False)   # ITM seul, session du cœur 1
    alone.itm = True
    alone.setup()
    assert alone.ports == 0x4


# ====================================================================== lecture à l'arrêt
def test_collect_splits_streams_and_drops_frame_syncs():
    s0, s1 = FakeCore(0), FakeCore(1)
    cap = rpfifo.FifoCapture(s0, RP2350, BUF, 4096)
    cap.setup()
    cap.add_core("cpu1", s1)
    etm0, etm1, itm = bytes(range(1, 40)), bytes(range(100, 160)), b"\x01A\x01B"
    # une synchro complète entre deux trames, comme le TPIU en insère (FSCR)
    stream = words(tpiu.frame_streams([(2, etm0[:20]), (3, etm1[:30]), (1, itm)])
                   + tpiu.frame_streams([(2, etm0[20:]), (3, etm1[30:])])[4:])
    s0.ran(stream)
    data = cap.collect()
    assert data == etm0 and cap.last_streams[3] == etm1 and cap.last_streams[1] == itm
    assert not cap.last_wrapped and cap.last_words == len(stream) // 4
    assert s0.regs[rpfifo.TRCPRGCTLR] == 0 and s1.regs[rpfifo.TRCPRGCTLR] == 0   # ETM coupés
    assert cap.core_cut == {"cpu1": False}
    assert (rpfifo.FIFO_CTRL, rpfifo.FIFO_FLUSH | rpfifo.FIFO_OVERFLOW) in s0.writes
    cap.restart()
    assert s0.regs[rpfifo.TRCPRGCTLR] == 1 and s1.regs[rpfifo.TRCPRGCTLR] == 1
    s1.state = "running"                       # pas d'arrêt croisé : son flux est coupé
    s0.ran(words(tpiu.frame_streams([(2, b"xy")])), fifo_overflow=True)
    assert cap.collect() == b"xy" and cap.core_cut == {"cpu1": True} and cap.overflows == 1
    assert "FIFO débordée 1 fois" in cap.describe()


def test_a_core_running_freely_stays_out_of_the_funnel_for_the_run():
    """Le cœur de la session repart seul, l'autre tourne sans arrêt croisé : il ne s'arrêtera
    pas avec lui, sa trace recouvrirait la sienne dans l'anneau (GUI, Break d'un seul cœur :
    0 instruction du cœur 0) ; son entrée reste fermée cette exécution, c'est dit, et rouverte
    quand il est arrêté ou que les CTI les arrêtent ensemble."""
    s0, s1 = FakeCore(0), FakeCore(1)
    cap = rpfifo.FifoCapture(s0, RP2350, BUF, 4096)
    cap.setup()
    cap.add_core("cpu1", s1)
    funnel = lambda: s0.regs[RP2350.funnel] & 0xFF          # noqa: E731
    assert funnel() == 0xA
    s1.state = "running"
    cap.restart()
    assert funnel() == 0x2 and cap.left_out == ["cpu1"] and cap.ports == 0xA
    assert "cpu1 en marche sans arrêt croisé : hors du funnel" in cap.describe()
    s0.ran(words(tpiu.frame_streams([(2, b"core0")])))
    assert cap.collect() == b"core0" and cap.core_cut == {"cpu1": True}
    s0.regs[rpfifo.ACCESSCTRL_TRACE] = 0                    # reset : `_program` rouvre tout
    cap.restart()
    assert funnel() == 0x2 and cap.left_out == ["cpu1"]
    s1._cti_hooks = [0xE0042000]                            # arrêt croisé : il s'arrêtera aussi
    cap.restart()
    assert funnel() == 0xA and cap.left_out == [] and "hors du funnel" not in cap.describe()
    s1._cti_hooks = []
    s1.state = "stopped"                                    # arrêté : rien ne vient de lui
    cap.restart()
    assert funnel() == 0xA and cap.left_out == []


def test_collect_after_the_ring_wrapped():
    """L'anneau a tourné : lu depuis la donnée la plus ancienne, aligné sur la première synchro."""
    s = FakeCore(size=1024)
    cap = rpfifo.FifoCapture(s, RP2350, BUF, 1024)
    cap.setup()
    chunks = [bytes([j]) * 30 for j in range(1, 40)]
    stream = b"".join(tpiu.frame_streams([(2, c)]) for c in chunks)
    stream = words(stream)
    s.ran(stream)
    data = cap.collect()
    assert cap.last_wrapped and cap.wraps == 1
    assert data and b"".join(chunks).endswith(data) and data.endswith(chunks[-1])
    assert "1 tampon plein" in cap.describe()


def test_run_lost_when_the_dma_was_reset():
    """Le runtime du Pico SDK remet le DMA à zéro au démarrage : l'anneau périmé n'est pas lu."""
    s = FakeCore()
    cap = rpfifo.FifoCapture(s, RP2350, BUF, 4096)
    cap.setup()
    s.ran(words(tpiu.frame_streams([(2, b"old")])), fifo_overflow=True)
    s.regs[rpfifo.DMA_BASE + 0x40 * 15 + rpfifo.CTRL_TRIG] = 0
    assert cap.collect() == b"" and cap.lost == 1 and cap.overflows == 0 and not cap.last_streams
    assert "1 exécution sans trace" in cap.describe()
    s.regs[rpfifo.RESETS_DONE] = 0               # DMA en reset : reprogrammé à la reprise
    reads = s.read_u32
    s.read_u32 = lambda a: s.regs.get(a, 0) if a == rpfifo.RESETS_DONE else reads(a)
    cap.restart()
    assert (rpfifo.RESETS_CLR, rpfifo.RESETS_DMA) in s.writes


def test_buffer_from_symbols():
    symbols = SimpleNamespace(objects={"__trace_buffer__": (0x20008000, 32768)})
    assert rpfifo.buffer_from_symbols(symbols) == (0x20008000, 32768)
    assert rpfifo.buffer_from_symbols(SimpleNamespace(objects={})) is None


# ====================================================================== ITM, puce, SWO
def test_itm_source_feeds_the_itm_decoder_without_an_etm_gap():
    gaps, got = [], []
    session = TraceSession(formatter=False, on_gap=lambda: gaps.append(1))
    session.add_sink(lambda pkts: got.extend(pkts))
    src = rpfifo.FifoItmSource()
    src.start(session)
    assert src.running and src.partial
    src.push(b"\x01A\x01B\x02")                  # paquet coupé à l'arrêt
    src.push(b"\x01C", gap=True)
    src.push(b"\x01D")
    # chaque exécution repart d'un paquet neuf ; l'ETM a déjà son trou (collect)
    assert [p.data for p in got if hasattr(p, "data")] == [b"A", b"B", b"C", b"D"]
    assert session.stats["erreurs"] == 0 and not gaps


def test_detect_rp2350_and_swo_config_without_swo_pin():
    regs = {0xE000ED00: 0x410FD213, 0x40000000: 0x30004927}
    assert detect_chip(regs.__getitem__) is RP2350
    regs[0x40000000] = 0x12345678                # autre Cortex-M33
    assert detect_chip(lambda a: regs.get(a, 0)) is not RP2350
    cfg = SwoConfig(cpu_hz=150_000_000, chip=RP2350)
    names = {w.name: w.value for w in cfg.register_writes()}
    assert not any(n.startswith(("TPIU", "SWO")) for n in names)   # TPIU : celui de la capture
    assert names["ITM_TCR"] & 1 << 2 == 0        # pas de paquets de synchronisation
    plain = {w.name: w.value for w in SwoConfig(cpu_hz=1).register_writes()}
    assert plain["ITM_TCR"] & 1 << 2 and "TPIU_ACPR" in plain    # SWO ordinaire : inchangé
    nopin = SimpleNamespace(name="X", swo_kind="none", capture=None)
    with pytest.raises(ValueError, match="pas de broche SWO"):
        SwoConfig(cpu_hz=1, chip=nopin).register_writes()


# ====================================================================== flux des autres cœurs
class FakeTrace:
    def __init__(self):
        self.calls = []

    def feed(self, data):
        self.calls.append(("feed", bytes(data)))

    def discontinuity(self):
        self.calls.append(("trou",))

    def flush(self):
        self.calls.append(("flush",))
        return 0


def test_core_stream_keeps_gaps_in_order():
    t = FakeTrace()
    stream = _CoreStream(t, lambda: None, lambda msg: pytest.fail(msg))
    stream.feed(b"ab")
    stream.feed(_ETM_GAP)
    stream.feed(b"cd")
    stream.stop()
    end = time.monotonic() + 5
    while (stream.pending() or ("flush",) not in t.calls) and time.monotonic() < end:
        time.sleep(0.01)
    feeds = [c for c in t.calls if c[0] != "flush"]
    assert feeds[-2:] == [("trou",), ("feed", b"cd")] and ("feed", b"ab") in feeds
    assert t.calls[-1] == ("flush",)


def test_manager_routes_fifo_streams():
    tm = TraceManager()
    fed = []

    class Stream:
        def feed(self, data):
            fed.append(data)

        def stop(self):
            fed.append("stop")
    tm.core_ids = {"cpu1": 3}
    tm.core_streams = {"cpu1": Stream()}
    itm = []
    session = SimpleNamespace(feed=lambda d: itm.append(d), discontinuity=lambda notify=True: itm.append("trou"))
    tm.source = rpfifo.FifoItmSource()
    tm.source.start(session)
    tmc = SimpleNamespace(last_streams={3: b"c1", 1: b"\x01A"}, last_wrapped=True, core_cut={})
    tm._feed_core_streams(tmc)
    assert fed == [_ETM_GAP, b"c1", "stop"] and itm == ["trou", b"\x01A"]
    fed.clear()
    tmc = SimpleNamespace(last_streams={}, last_wrapped=False, core_cut={"cpu1": True})
    tm._feed_core_streams(tmc)
    assert fed == [_ETM_GAP, "stop"]             # cœur qui tournait pendant la lecture
    tm.task_log = object()
    assert tm.task_log_active                    # l'ITM de la FIFO ne remplace pas le journal


# ====================================================================== arrêt croisé (CTI)
class CtiCore(FakeCore):
    def __init__(self, cpu):
        super().__init__(cpu)
        self.hooks, self.disc, self.said = [], [], []
        self.intercept = None
        self.delivered = self.resumed = 0
        self.pc = 0x100
        self.bps = []
        self.monitors, self.clis = [], []
        self.target = OpenOcdTarget.__new__(OpenOcdTarget)

    def add_resume_hook(self, fn):
        self.hooks.append(fn)

    def add_disconnect_hook(self, fn):
        self.disc.append(fn)

    def set_stop_interceptor(self, fn):
        self.intercept = fn

    def deliver_stop(self):
        self.delivered += 1

    def resume_internal(self):
        self.resumed += 1

    def say(self, text):
        self.said.append(text)

    def register(self, name):
        return self.pc

    def breakpoints(self):
        return self.bps

    def monitor(self, cmd):
        self.monitors.append((cmd, self.regs.get(0xE0042000 + cti.CTIINTACK)))
        return ""

    def cli(self, cmd):
        self.clis.append(cmd)
        return ""


@pytest.fixture
def two_cores(monkeypatch):
    from gdbtrace.trace import coresight
    monkeypatch.setattr(coresight, "walk", lambda read: [SimpleNamespace(kind="CTI", addr=0xE0042000)])
    s0, s1 = CtiCore(0), CtiCore(1)
    res = cti.setup([("cœur 0", s0), ("cpu1", s1)])
    assert res.ctis == {"cœur 0": [0xE0042000], "cpu1": [0xE0042000]}
    assert "un canal par cœur" in res.summary()
    return s0, s1


def test_cti_one_channel_per_core(two_cores):
    s0, s1 = two_cores
    b = 0xE0042000
    assert (s0.regs[b + cti.CTIINEN0], s0.regs[b + cti.CTIOUTEN0], s0.regs[b + cti.CTIGATE]) == (1, 2, 3)
    assert (s1.regs[b + cti.CTIINEN0], s1.regs[b + cti.CTIOUTEN0], s1.regs[b + cti.CTIGATE]) == (2, 1, 3)
    assert s0.intercept is not None and len(s0.hooks) == 1 and len(s0.disc) == 1


def test_go_all_acknowledges_once_and_steps_off_breakpoints_first(two_cores):
    s0, s1 = two_cores
    ack = 0xE0042000 + cti.CTIINTACK
    s0.bps = [Breakpoint("1", "breakpoint", True, "0x00000100", "f", None, None, 0)]
    s1.pc = 0x200
    cti.step_off_breakpoints([s0, s1])
    assert s0.monitors == [("step", 1)] and s0.clis == ["flushregs"]   # acquitté avant le pas
    assert not s1.monitors
    s0.regs.pop(ack, None)
    cti.acknowledge_all([s0, s1])
    assert s0.regs[ack] == 1 and s1.regs[ack] == 1 and s0._cti_acked
    s0.regs.pop(ack)
    s0.hooks[0]()                                # reprise : déjà acquitté, rien
    assert ack not in s0.regs and not s0._cti_acked
    s0.hooks[0]()                                # reprise suivante : acquitté
    assert s0.regs[ack] == 1


def test_cti_stop_is_delivered_or_resumed(two_cores, monkeypatch):
    s0, s1 = two_cores
    monkeypatch.setattr(cti, "SETTLE", 0.05)
    trig = 0xE0042000 + cti.CTITRIGOUTSTATUS

    def judged(state, trigout):
        s1.state, s1.regs[trig] = state, trigout
        s1.delivered = s1.resumed = 0
        assert s1.intercept({"reason": "signal-received"}) is True
        end = time.monotonic() + 2
        while not (s1.delivered or s1.resumed) and time.monotonic() < end:
            time.sleep(0.01)
        return s1.delivered, s1.resumed
    s0.state = "stopped"                         # l'autre cœur s'est arrêté pour de bon
    assert judged("running", 1) == (1, 0)
    s0.state = "running"                         # arrêt interne de l'autre cœur : relancé
    assert judged("running", 1) == (0, 1) and "cœur relancé" in s1.said[-1]
    assert judged("running", 0) == (1, 0)        # pas une demande du CTI : montré
    for t in threading.enumerate():
        if t.name == "cti-sync":
            t.join(1)
