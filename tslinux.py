#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TSLinux - a ThrottleStop-style CPU tuning tool for Linux.
Target: Intel Coffee Lake H (Core i7-8750H) and related Skylake-derived CPUs.

Talks to the CPU through model-specific registers (/dev/cpu/N/msr, needs root
and the `msr` kernel module). Use `--simulate` to try the GUI without hardware.

Commands:
  tslinux.py gui [--simulate]           ThrottleStop-like window
  tslinux.py status [--simulate]        print current CPU state
  tslinux.py apply [--profile N]        apply a saved profile once
  tslinux.py daemon [--boot]            keep re-applying settings (systemd)
"""
import os, sys, json, time, struct, glob, math, threading, argparse, mmap
import hashlib, random, datetime, copy, subprocess

APP = "TSLinux"
VERSION = "1.4.0"
SYS_CONFIG = "/etc/tslinux/config.json"
USER_CONFIG = os.path.expanduser("~/.config/tslinux/config.json")
STATE_DIR = "/var/lib/tslinux"
FIVR_MARKER = os.path.join(STATE_DIR, "fivr_pending")

# ---------------------------------------------------------------- MSR map --
MSR_TSC = 0x10
MSR_PLATFORM_INFO = 0xCE
MSR_PKG_CST_CONFIG = 0xE2
MSR_MPERF = 0xE7
MSR_APERF = 0xE8
MSR_OC_MAILBOX = 0x150
MSR_PERF_STATUS = 0x198
MSR_PERF_CTL = 0x199
MSR_CLOCK_MOD = 0x19A
MSR_THERM_STATUS = 0x19C
MSR_MISC_ENABLE = 0x1A0
MSR_TEMP_TARGET = 0x1A2
MSR_TURBO_RATIO = 0x1AD
MSR_PKG_THERM_STATUS = 0x1B1
MSR_POWER_CTL = 0x1FC
MSR_PKG_C3 = 0x3F8
MSR_PKG_C6 = 0x3F9
MSR_PKG_C7 = 0x3FA
MSR_CORE_C3 = 0x3FC
MSR_CORE_C6 = 0x3FD
MSR_CORE_C7 = 0x3FE
MSR_VR_CURRENT = 0x601
MSR_RAPL_UNIT = 0x606
MSR_PKG_C2 = 0x60D
MSR_PKG_POWER_LIMIT = 0x610
MSR_PKG_ENERGY = 0x611
MSR_PKG_POWER_INFO = 0x614
MSR_DRAM_ENERGY = 0x619
MSR_PKG_C8 = 0x630
MSR_PKG_C9 = 0x631
MSR_PKG_C10 = 0x632
MSR_PP0_POWER_LIMIT = 0x638
MSR_PP0_ENERGY = 0x639
MSR_PP1_ENERGY = 0x641
MSR_CORE_PERF_LIMIT = 0x64F
MSR_GT_PERF_LIMIT = 0x6B0
MSR_RING_PERF_LIMIT = 0x6B1
MSR_UNCORE_RATIO = 0x620
MSR_CTDP_NOMINAL = 0x648
MSR_CTDP_LEVEL1 = 0x649
MSR_CTDP_LEVEL2 = 0x64A
MSR_CTDP_CONTROL = 0x64B
MSR_PM_ENABLE = 0x770
MSR_HWP_CAP = 0x771
MSR_HWP_REQ = 0x774

# FIVR planes: key, mailbox plane id, display name
PLANES = [("core", 0, "CPU Core"), ("cache", 2, "CPU Cache"), ("gpu", 1, "Intel GPU"),
          ("sa", 3, "System Agent"), ("aio", 4, "Analog I/O")]

LIMIT_BITS = [(0, "PROCHOT"), (1, "THERMAL"), (4, "RESIDENCY"), (5, "RATL"),
              (6, "VR THERM"), (7, "VR TDC"), (8, "EDP OTHER"), (10, "PL1"),
              (11, "PL2"), (12, "MAX TURBO"), (13, "TURBO ATTEN")]

PKG_CSTATES = [("PC2", MSR_PKG_C2), ("PC3", MSR_PKG_C3), ("PC6", MSR_PKG_C6),
               ("PC7", MSR_PKG_C7), ("PC8", MSR_PKG_C8), ("PC9", MSR_PKG_C9),
               ("PC10", MSR_PKG_C10)]
CST_LIMITS = ["C0/C1", "C2", "C3", "C6", "C7", "C7s", "C8", "C9", "C10"]


class MSRError(Exception):
    pass


def _rd(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def _wr(path, value):
    with open(path, "w") as f:
        f.write(str(value))


def list_cpus():
    cpus = []
    for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*"):
        n = os.path.basename(p)[3:]
        if n.isdigit() and _rd(p + "/online", "1") == "1":
            cpus.append(int(n))
    return sorted(cpus) or [0]


# ------------------------------------------------------------- simulator --
class SimCPU:
    """Fake 6C/12T i7-8750H so the GUI can be tried anywhere."""

    def __init__(self, n=12):
        self.n = n
        self.t0 = self.last = time.time()
        self.volt = {p: 0 for _, p, _ in PLANES}
        self.vf = {p: dict(ratio=0, target=0, mode=0) for _, p, _ in PLANES}
        self.mailbox_out = 0
        self.mmio_pl = 0
        self.locked_fivr = False
        g = self.g = {}
        g[MSR_PLATFORM_INFO] = (22 << 8) | (1 << 28) | (1 << 29) | (1 << 30) | (8 << 40)
        g[MSR_PKG_CST_CONFIG] = 8
        g[MSR_TEMP_TARGET] = 100 << 16
        g[MSR_TURBO_RATIO] = sum(r << (8 * i) for i, r in enumerate([41, 40, 39, 39, 39, 39, 39, 39]))
        g[MSR_RAPL_UNIT] = 0x000A0E03
        pl = (45 * 8) | (1 << 15) | (0x6E << 17) | ((90 * 8) << 32) | (1 << 47)
        g[MSR_PKG_POWER_LIMIT] = pl
        self.mmio_pl = pl
        g[MSR_PKG_POWER_INFO] = 45 * 8
        g[MSR_POWER_CTL] = 0x3
        g[MSR_MISC_ENABLE] = 1 << 16
        g[MSR_PM_ENABLE] = 1
        g[MSR_HWP_CAP] = 41 | (22 << 8) | (8 << 16) | (8 << 24)
        g[MSR_HWP_REQ] = 8 | (41 << 8) | (128 << 24)
        g[MSR_CLOCK_MOD] = 0
        g[MSR_PERF_CTL] = 41 << 8
        g[MSR_PP0_POWER_LIMIT] = 0
        g[MSR_VR_CURRENT] = 112 * 8
        g[MSR_UNCORE_RATIO] = (8 << 8) | 37
        g[MSR_CTDP_NOMINAL] = 22
        g[MSR_CTDP_LEVEL1] = (35 * 8) | (18 << 16)
        g[MSR_CTDP_LEVEL2] = 0
        g[MSR_CTDP_CONTROL] = 0
        for r in (MSR_CORE_PERF_LIMIT, MSR_GT_PERF_LIMIT, MSR_RING_PERF_LIMIT):
            g[r] = 0
        self.cs = [dict(tsc=0.0, mperf=0.0, aperf=0.0, c3=0.0, c6=0.0, c7=0.0, ratio=22, load=0)
                   for _ in range(n)]
        self.pkg = dict(e_pkg=0.0, e_pp0=0.0, e_pp1=0.0, e_dram=0.0,
                        **{name: 0.0 for name, _ in PKG_CSTATES})
        self.temp = 50.0
        self.power = 10.0

    def _advance(self):
        now = time.time()
        dt, self.last = now - self.last, now
        t = now - self.t0
        g = self.g
        maxr = 22 if g[MSR_MISC_ENABLE] >> 38 & 1 else g[MSR_TURBO_RATIO] & 0xFF
        if g[MSR_PM_ENABLE] & 1:
            maxr = min(maxr, (g[MSR_HWP_REQ] >> 8) & 0xFF)
        else:
            maxr = min(maxr, (g[MSR_PERF_CTL] >> 8) & 0xFF)
        core_mv = self.volt[0]
        loads = []
        for c, st in enumerate(self.cs):
            load = 0.5 + 0.45 * math.sin(t / 6.0 + c * 0.7) + random.uniform(-0.1, 0.1)
            load = max(0.02, min(1.0, load))
            loads.append(load)
            ratio = max(8, maxr - random.choice([0, 0, 1, 2]))
            st.update(load=load, ratio=ratio)
            base = dt * 2.2e9
            st["tsc"] += base
            st["mperf"] += base * load
            st["aperf"] += base * load * ratio / 22.0
            idle = 1 - load
            st["c3"] += base * idle * 0.05
            st["c6"] += base * idle * 0.15
            st["c7"] += base * idle * 0.7
        avg = sum(loads) / len(loads)
        self.power = 4 + 50 * avg * (1 + core_mv / 400.0)
        target = 42 + 48 * avg + core_mv * 0.08
        self.temp += (target - self.temp) * min(1, dt / 3)
        eu = 1 / 2 ** 14
        self.pkg["e_pkg"] += self.power * dt / eu
        self.pkg["e_pp0"] += self.power * 0.75 * dt / eu
        self.pkg["e_pp1"] += 0.4 * dt / eu
        self.pkg["e_dram"] += 1.5 * dt / eu
        idle = 1 - avg
        for name, frac in zip([n for n, _ in PKG_CSTATES], [.05, .03, .05, .02, .1, .05, .3]):
            self.pkg[name] += dt * 2.2e9 * idle * frac
        lim = 0
        if self.temp > 94:
            lim |= 0b11
        if self.power > 45:
            lim |= 1 << 10
        g[MSR_CORE_PERF_LIMIT] = lim | (g[MSR_CORE_PERF_LIMIT] & 0xFFFF0000) | (lim << 16)

    def read(self, cpu, reg):
        self._advance()
        st = self.cs[cpu % self.n]
        m32 = 0xFFFFFFFF
        if reg == MSR_TSC:
            return int(st["tsc"])
        if reg == MSR_MPERF:
            return int(st["mperf"])
        if reg == MSR_APERF:
            return int(st["aperf"])
        if reg == MSR_CORE_C3:
            return int(st["c3"])
        if reg == MSR_CORE_C6:
            return int(st["c6"])
        if reg == MSR_CORE_C7:
            return int(st["c7"])
        if reg == MSR_PERF_STATUS:
            vid = int((0.65 + st["ratio"] * 0.0145 + self.volt[0] / 1000.0) * 8192)
            return (vid << 32) | (st["ratio"] << 8)
        if reg in (MSR_THERM_STATUS, MSR_PKG_THERM_STATUS):
            temp = self.temp + (cpu % 6) * 0.8 + random.uniform(-1, 1)
            dts = max(0, int(100 - temp))
            return (1 << 31) | (dts << 16)
        if reg == MSR_PKG_ENERGY:
            return int(self.pkg["e_pkg"]) & m32
        if reg == MSR_PP0_ENERGY:
            return int(self.pkg["e_pp0"]) & m32
        if reg == MSR_PP1_ENERGY:
            return int(self.pkg["e_pp1"]) & m32
        if reg == MSR_DRAM_ENERGY:
            return int(self.pkg["e_dram"]) & m32
        for name, r in PKG_CSTATES:
            if reg == r:
                return int(self.pkg[name])
        if reg == MSR_OC_MAILBOX:
            return self.mailbox_out
        if reg in self.g:
            return self.g[reg]
        raise MSRError("sim: MSR 0x%X not implemented" % reg)

    def write(self, cpu, reg, val):
        if reg == MSR_OC_MAILBOX:
            plane = (val >> 40) & 0x7
            cmd = (val >> 32) & 0xFF
            if cmd == 0x11 and not self.locked_fivr:
                off = (val >> 21) & 0x7FF
                if off > 1023:
                    off -= 2048
                self.volt[plane] = off / 1.024
                self.vf[plane] = dict(ratio=val & 0xFF, target=(val >> 8) & 0xFFF, mode=(val >> 20) & 1)
            if cmd in (0x10, 0x11):
                off = int(round(self.volt[plane] * 1.024)) & 0x7FF
                f = self.vf[plane]
                self.mailbox_out = (off << 21) | (f["mode"] << 20) | (f["target"] << 8) | f["ratio"]
            return
        if reg in (MSR_CORE_PERF_LIMIT, MSR_GT_PERF_LIMIT, MSR_RING_PERF_LIMIT):
            self.g[reg] &= ~0xFFFF0000 | (val & 0xFFFF0000)
            return
        if reg == MSR_PKG_POWER_LIMIT and self.g[reg] >> 63 & 1:
            return  # locked: silently ignored like real hardware
        self.g[reg] = val


# ------------------------------------------------------------ MSR access --
class MSR:
    def __init__(self, simulate=False):
        self.sim = SimCPU(12) if simulate else None
        self.cpus = list(range(12)) if simulate else list_cpus()
        self.fds = {}
        self.lock = threading.Lock()
        if not simulate:
            self._ensure_module()

    def _ensure_module(self):
        if not os.path.exists("/dev/cpu/0/msr") and os.geteuid() == 0:
            subprocess.run(["modprobe", "msr"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not os.path.exists("/dev/cpu/0/msr"):
            raise MSRError("Không thấy /dev/cpu/0/msr. Chạy: sudo modprobe msr")
        if os.geteuid() != 0:
            raise MSRError("Cần quyền root (sudo) để đọc/ghi MSR.")

    def _fd(self, cpu):
        fd = self.fds.get(cpu)
        if fd is None:
            path = "/dev/cpu/%d/msr" % cpu
            try:
                fd = os.open(path, os.O_RDWR)
            except OSError:
                fd = os.open(path, os.O_RDONLY)
            self.fds[cpu] = fd
        return fd

    def read(self, cpu, reg):
        if self.sim:
            return self.sim.read(cpu, reg)
        with self.lock:
            try:
                data = os.pread(self._fd(cpu), 8, reg)
            except OSError as e:
                raise MSRError("đọc MSR 0x%X cpu%d lỗi: %s" % (reg, cpu, e.strerror))
        return struct.unpack("<Q", data)[0]

    def write(self, cpu, reg, val):
        val &= 0xFFFFFFFFFFFFFFFF
        if self.sim:
            return self.sim.write(cpu, reg, val)
        with self.lock:
            try:
                os.pwrite(self._fd(cpu), struct.pack("<Q", val), reg)
            except OSError as e:
                raise MSRError("ghi MSR 0x%X cpu%d lỗi: %s" % (reg, cpu, e.strerror))

    def write_all(self, reg, val):
        for c in self.cpus:
            self.write(c, reg, val)

    def rmw(self, reg, mask, value, all_cpus=True):
        for c in (self.cpus if all_cpus else [0]):
            cur = self.read(c, reg)
            self.write(c, reg, (cur & ~mask) | (value & mask))

    def safe(self, cpu, reg, default=None):
        try:
            return self.read(cpu, reg)
        except MSRError:
            return default


# --------------------------------------------------------- CPU control --
class CPUControl:
    def __init__(self, simulate=False):
        self.simulate = simulate
        self.msr = MSR(simulate)
        self.cpus = self.msr.cpus
        self.core_of = {}
        for c in self.cpus:
            cid = _rd("/sys/devices/system/cpu/cpu%d/topology/core_id" % c)
            self.core_of[c] = int(cid) if (cid and cid.isdigit() and not simulate) else c % 6
        r = self.msr.read
        pi = r(0, MSR_PLATFORM_INFO)
        self.base_ratio = (pi >> 8) & 0xFF or 22
        self.min_ratio = (pi >> 40) & 0xFF or 8
        self.turbo_ratio_writable = bool(pi >> 28 & 1)
        self.tdp_limit_writable = bool(pi >> 29 & 1)
        self.tcc_writable = bool(pi >> 30 & 1)
        self.tjmax = (r(0, MSR_TEMP_TARGET) >> 16) & 0xFF or 100
        u = r(0, MSR_RAPL_UNIT)
        self.power_unit = 1.0 / (1 << (u & 0xF))
        self.energy_unit = 1.0 / (1 << ((u >> 8) & 0x1F))
        self.time_unit = 1.0 / (1 << ((u >> 16) & 0xF))
        self.max_turbo = r(0, MSR_TURBO_RATIO) & 0xFF or self.base_ratio
        self.hwp = bool(self.msr.safe(0, MSR_PM_ENABLE, 0) & 1)
        self.model = "Intel Core i7-8750H (simulated)" if simulate else self._model_name()
        self.tdp = (self.msr.safe(0, MSR_PKG_POWER_INFO, 0) & 0x7FFF) * self.power_unit

    @staticmethod
    def _model_name():
        try:
            for line in open("/proc/cpuinfo"):
                if line.startswith("model name"):
                    return " ".join(line.split(":", 1)[1].split())
        except OSError:
            pass
        return "Unknown CPU"

    # ------------------------------------------------ environment checks
    def warnings(self):
        w = []
        if self.simulate:
            return ["Chế độ MÔ PHỎNG – không có thay đổi nào được ghi vào CPU thật."]
        lock = _rd("/sys/kernel/security/lockdown", "")
        if "[integrity]" in lock or "[confidentiality]" in lock:
            w.append("Kernel lockdown đang bật (thường do Secure Boot): ghi MSR sẽ bị chặn. "
                     "Tắt Secure Boot hoặc dùng kernel không lockdown.")
        aw = _rd("/sys/module/msr/parameters/allow_writes")
        if aw == "off":
            w.append("msr.allow_writes=off: thêm 'msr.allow_writes=on' vào tham số kernel.")
        if "GenuineIntel" not in (_rd("/proc/cpuinfo", "") or ""):
            w.append("CPU không phải Intel – công cụ này chỉ hỗ trợ Intel.")
        return w

    # ------------------------------------------------ FIVR / undervolt
    def read_vf(self, plane):
        """OC mailbox 'get voltage/frequency': max ratio, target voltage, mode, offset."""
        self.msr.write(0, MSR_OC_MAILBOX, (1 << 63) | (plane << 40) | (0x10 << 32))
        v = self.msr.read(0, MSR_OC_MAILBOX)
        off = (v >> 21) & 0x7FF
        if off > 1023:
            off -= 2048
        return dict(ratio=v & 0xFF, target_v=((v >> 8) & 0xFFF) / 1024.0,
                    static=bool(v >> 20 & 1), offset_mv=off / 1.024, status=(v >> 32) & 0xFF)

    def read_offset(self, plane):
        return self.read_vf(plane)["offset_mv"]

    def write_vf(self, plane, mv, static=False, target_v=0.0, ratio=0):
        """Adaptive mode: target_v is the extra turbo voltage (0 = stock).
        Static (override) mode: target_v is the fixed voltage. Returns True if read-back matches."""
        mv = max(-999.0, min(999.0, float(mv)))
        off = int(round(mv * 1.024)) & 0x7FF
        tgt = int(round(max(0.0, min(2.0, float(target_v))) * 1024)) & 0xFFF
        data = (off << 21) | (int(bool(static)) << 20) | (tgt << 8) | (int(ratio) & 0xFF)
        self.msr.write(0, MSR_OC_MAILBOX, (1 << 63) | (plane << 40) | (0x11 << 32) | data)
        rb = self.read_vf(plane)
        return abs(rb["offset_mv"] - mv) < 1.5 and rb["static"] == bool(static)

    def write_offset(self, plane, mv):
        return self.write_vf(plane, mv)

    # ------------------------------------------------ cache (ring) ratio
    def read_cache_ratio(self):
        v = self.msr.read(0, MSR_UNCORE_RATIO)
        return (v >> 8) & 0x7F, v & 0x7F

    def write_cache_ratio(self, mn, mx):
        self.msr.rmw(MSR_UNCORE_RATIO, 0x7F7F, ((int(mn) & 0x7F) << 8) | (int(mx) & 0x7F), all_cpus=False)

    # ------------------------------------------------ configurable TDP
    def read_ctdp(self):
        r = lambda reg: self.msr.safe(0, reg, 0)
        nom = r(MSR_CTDP_NOMINAL) & 0xFF
        levels = [dict(level=0, ratio=nom, watts=self.tdp)]
        for i, reg in ((1, MSR_CTDP_LEVEL1), (2, MSR_CTDP_LEVEL2)):
            v = r(reg)
            if v:
                levels.append(dict(level=i, ratio=(v >> 16) & 0xFF, watts=(v & 0x7FFF) * self.power_unit))
        c = r(MSR_CTDP_CONTROL)
        return dict(levels=levels, current=c & 3, locked=bool(c >> 31 & 1))

    def write_ctdp(self, level):
        info = self.read_ctdp()
        if info["locked"]:
            raise MSRError("Config TDP đã bị BIOS khóa.")
        if level not in [l["level"] for l in info["levels"]]:
            raise MSRError("CPU không có cTDP level %d." % level)
        self.msr.rmw(MSR_CTDP_CONTROL, 0x3, int(level), all_cpus=False)

    # ------------------------------------------------ power limits
    def decode_tw(self, bits):
        y, z = bits & 0x1F, (bits >> 5) & 0x3
        return (2 ** y) * (1 + z / 4.0) * self.time_unit

    def encode_tw(self, seconds):
        best = None
        for y in range(32):
            for z in range(4):
                d = abs((2 ** y) * (1 + z / 4.0) * self.time_unit - seconds)
                if best is None or d < best[0]:
                    best = (d, (z << 5) | y)
        return best[1]

    def tw_choices(self):
        vals = set()
        for y in range(32):
            for z in range(4):
                v = (2 ** y) * (1 + z / 4.0) * self.time_unit
                if 0.5 <= v <= 448:
                    vals.add(round(v, 3))
        return sorted(vals)

    def _decode_pl(self, v):
        pu = self.power_unit
        return dict(pl1=round((v & 0x7FFF) * pu, 3), pl1_en=bool(v >> 15 & 1),
                    pl1_clamp=bool(v >> 16 & 1), tw1=round(self.decode_tw((v >> 17) & 0x7F), 3),
                    pl2=round(((v >> 32) & 0x7FFF) * pu, 3), pl2_en=bool(v >> 47 & 1),
                    pl2_clamp=bool(v >> 48 & 1), lock=bool(v >> 63 & 1), raw=v)

    def _encode_pl(self, old, d, lock_key="lock"):
        pu = self.power_unit
        v = old & (0x7F << 49)  # keep PL2 time window
        v |= int(round(d["pl1"] / pu)) & 0x7FFF
        v |= int(bool(d["pl1_en"])) << 15 | int(bool(d["pl1_clamp"])) << 16
        v |= self.encode_tw(d["tw1"]) << 17
        v |= (int(round(d["pl2"] / pu)) & 0x7FFF) << 32
        v |= int(bool(d["pl2_en"])) << 47 | int(bool(d["pl2_clamp"])) << 48
        v |= int(bool(d.get(lock_key))) << 63
        return v

    def read_pl(self):
        return self._decode_pl(self.msr.read(0, MSR_PKG_POWER_LIMIT))

    def write_pl(self, d):
        old = self.msr.read(0, MSR_PKG_POWER_LIMIT)
        if old >> 63 & 1:
            raise MSRError("MSR 0x610 đã bị khóa (lock bit) bởi BIOS – không đổi được PL qua MSR.")
        self.msr.write(0, MSR_PKG_POWER_LIMIT, self._encode_pl(old, d))

    # MMIO copy of the power limits (MCHBAR + 0x59A0), what ThrottleStop calls "MMIO"
    def _mchbar(self):
        with open("/sys/bus/pci/devices/0000:00:00.0/config", "rb") as f:
            cfg = f.read(0x50)
        if len(cfg) < 0x50:
            raise MSRError("Không đọc được PCI config (cần root).")
        base = struct.unpack_from("<Q", cfg, 0x48)[0]
        if not base & 1:
            raise MSRError("MCHBAR chưa được bật.")
        return (base & 0x7FFFFF8000) + 0x59A0

    def _mmio(self, value=None):
        if self.simulate:
            if value is not None:
                self.msr.sim.mmio_pl = value
            return self.msr.sim.mmio_pl
        addr = self._mchbar()
        page, off = addr & ~0xFFF, addr & 0xFFF
        fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
        try:
            mm = mmap.mmap(fd, 4096, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=page)
            mv = memoryview(mm).cast("I")
            if value is not None:
                mv[off // 4] = value & 0xFFFFFFFF
                mv[off // 4 + 1] = (value >> 32) & 0xFFFFFFFF
            res = mv[off // 4] | (mv[off // 4 + 1] << 32)
            mv.release()
            mm.close()
            return res
        except (OSError, ValueError) as e:
            raise MSRError("Truy cập MMIO (/dev/mem) lỗi: %s. Có thể cần tham số kernel iomem=relaxed." % e)
        finally:
            os.close(fd)

    def read_mmio_pl(self):
        return self._decode_pl(self._mmio())

    def write_mmio_pl(self, d):
        old = self._mmio()
        if old >> 63 & 1:
            raise MSRError("MMIO power limit đã bị khóa.")
        self._mmio(self._encode_pl(old, d, "mmio_lock"))

    def read_pp0(self):
        v = self.msr.safe(0, MSR_PP0_POWER_LIMIT, 0)
        return (v & 0x7FFF) * self.power_unit, bool(v >> 15 & 1)

    def read_pp0_full(self):
        v = self.msr.safe(0, MSR_PP0_POWER_LIMIT, 0)
        return dict(watts=(v & 0x7FFF) * self.power_unit, enabled=bool(v >> 15 & 1),
                    tw=round(self.decode_tw((v >> 17) & 0x7F), 3), locked=bool(v >> 31 & 1))

    def write_pp0(self, watts, enabled, tw=None, lock=False):
        old = self.msr.read(0, MSR_PP0_POWER_LIMIT)
        if old >> 31 & 1:
            raise MSRError("PP0 power limit đã bị khóa.")
        v = (old & ~0xFFFF) | (int(round(watts / self.power_unit)) & 0x7FFF) | (int(enabled) << 15)
        if tw:
            v = (v & ~(0x7F << 17)) | (self.encode_tw(tw) << 17)
        if lock:
            v |= 1 << 31
        self.msr.write(0, MSR_PP0_POWER_LIMIT, v)

    def read_current_limit(self):
        v = self.msr.safe(0, MSR_VR_CURRENT, 0)
        return (v & 0x1FFF) / 8.0, bool(v >> 31 & 1)

    def write_current_limit(self, amps):
        old = self.msr.read(0, MSR_VR_CURRENT)
        if old >> 31 & 1:
            raise MSRError("VR current limit đã bị khóa.")
        self.msr.write(0, MSR_VR_CURRENT, (old & ~0x1FFF) | (int(amps * 8) & 0x1FFF))

    # ------------------------------------------------ TCC / turbo ratios
    def read_tcc(self):
        return (self.msr.read(0, MSR_TEMP_TARGET) >> 24) & 0x3F

    def tcc_locked(self):
        return bool(self.msr.safe(0, MSR_TEMP_TARGET, 0) >> 31 & 1)

    def write_tcc(self, offset):
        self.msr.rmw(MSR_TEMP_TARGET, 0x3F << 24, (int(offset) & 0x3F) << 24, all_cpus=False)

    def read_turbo_ratios(self):
        v = self.msr.read(0, MSR_TURBO_RATIO)
        return [(v >> (8 * i)) & 0xFF for i in range(8)]

    def write_turbo_ratios(self, ratios):
        v = 0
        for i, r in enumerate(ratios[:8]):
            v |= (int(r) & 0xFF) << (8 * i)
        self.msr.write(0, MSR_TURBO_RATIO, v)

    # ------------------------------------------------ simple switches
    def _intel_pstate(self, name):
        return "/sys/devices/system/cpu/intel_pstate/" + name

    def get_turbo_disabled(self):
        nt = _rd(self._intel_pstate("no_turbo"))
        if nt is not None and not self.simulate:
            return nt == "1"
        return bool(self.msr.read(0, MSR_MISC_ENABLE) >> 38 & 1)

    def set_turbo_disabled(self, disabled):
        p = self._intel_pstate("no_turbo")
        if os.path.exists(p) and not self.simulate:
            _wr(p, "1" if disabled else "0")
        else:
            self.msr.rmw(MSR_MISC_ENABLE, 1 << 38, int(disabled) << 38)

    def get_bit(self, reg, bit):
        return bool(self.msr.read(0, reg) >> bit & 1)

    def set_bit(self, reg, bit, on, all_cpus=True):
        self.msr.rmw(reg, 1 << bit, int(bool(on)) << bit, all_cpus)

    def get_bd_prochot(self):
        return self.get_bit(MSR_POWER_CTL, 0)

    def set_bd_prochot(self, on):
        self.set_bit(MSR_POWER_CTL, 0, on, all_cpus=False)

    def get_c1e(self):
        return self.get_bit(MSR_POWER_CTL, 1)

    def set_c1e(self, on):
        self.set_bit(MSR_POWER_CTL, 1, on)

    def get_speedstep(self):
        return self.get_bit(MSR_MISC_ENABLE, 16)

    def set_speedstep(self, on):
        self.set_bit(MSR_MISC_ENABLE, 16, on)

    def get_clock_mod(self):
        v = self.msr.read(0, MSR_CLOCK_MOD)
        if not v >> 4 & 1:
            return 100.0
        return ((v >> 1) & 0x7) * 12.5 or 100.0

    def set_clock_mod(self, duty):
        if duty >= 100:
            self.msr.rmw(MSR_CLOCK_MOD, 0x1F, 0)
        else:
            step = max(1, min(7, int(round(duty / 12.5))))
            self.msr.rmw(MSR_CLOCK_MOD, 0x1F, (1 << 4) | (step << 1))

    def set_multiplier(self, ratio):
        self.msr.rmw(MSR_PERF_CTL, 0xFF00, (int(ratio) & 0xFF) << 8)

    def get_multiplier(self):
        return (self.msr.read(0, MSR_PERF_CTL) >> 8) & 0xFF

    # Speed Shift (HWP)
    def _policies(self):
        return sorted(glob.glob("/sys/devices/system/cpu/cpufreq/policy[0-9]*"))

    def get_hwp(self):
        v = self.msr.safe(0, MSR_HWP_REQ, 0)
        return dict(min=v & 0xFF, max=(v >> 8) & 0xFF, epp=(v >> 24) & 0xFF)

    def hwp_caps(self):
        v = self.msr.safe(0, MSR_HWP_CAP, 0)
        return dict(highest=v & 0xFF, guaranteed=(v >> 8) & 0xFF, efficient=(v >> 16) & 0xFF,
                    lowest=(v >> 24) & 0xFF)

    def cap_ratio(self, ratio):
        """Limit the clock to `ratio` x 100 MHz while Speed Shift (HWP) is active."""
        h = self.get_hwp()
        mn = min(h["min"] or self.min_ratio, int(ratio))
        self.set_hwp(None, mn, int(ratio))
        self.capped = True

    def uncap(self):
        if getattr(self, "capped", False):
            h, caps = self.get_hwp(), self.hwp_caps()
            self.set_hwp(None, h["min"] or caps["lowest"] or self.min_ratio, caps["highest"] or self.max_turbo)
            self.capped = False

    def set_hwp(self, epp, mn, mx):
        """Prefer intel_pstate sysfs (so the kernel does not overwrite us); fall back to MSR."""
        msgs = []
        pols = [] if self.simulate else self._policies()
        used_sysfs = False
        if pols and os.path.exists(pols[0] + "/energy_performance_preference"):
            names = {0: "performance", 128: "balance_performance", 192: "balance_power", 255: "power"}
            try:
                for p in pols:
                    if epp is not None:
                        try:
                            _wr(p + "/energy_performance_preference", int(epp))
                        except OSError:
                            near = min(names, key=lambda k: abs(k - epp))
                            _wr(p + "/energy_performance_preference", names[near])
                    try:  # min first in case the new max is below the old min
                        _wr(p + "/scaling_min_freq", int(mn) * 100000)
                    except OSError:
                        pass
                    _wr(p + "/scaling_max_freq", int(mx) * 100000)
                    _wr(p + "/scaling_min_freq", int(mn) * 100000)
                used_sysfs = True
            except OSError as e:
                msgs.append("sysfs EPP lỗi (%s), chuyển sang ghi MSR" % e.strerror)
        if not used_sysfs:
            if not self.hwp:
                raise MSRError("Speed Shift (HWP) chưa được bật bởi kernel/BIOS.")
            val = (int(mn) & 0xFF) | ((int(mx) & 0xFF) << 8) | ((int(epp or 0) & 0xFF) << 24)
            self.msr.rmw(MSR_HWP_REQ, 0x0000FFFF if epp is None else 0xFF00FFFF, val)
        return msgs

    # ------------------------------------------------ Linux "power plan"
    def governors(self):
        if self.simulate:
            return ["performance", "powersave"]
        pols = self._policies()
        g = _rd(pols[0] + "/scaling_available_governors", "") if pols else ""
        return g.split()

    def set_governor(self, gov):
        if self.simulate or not gov:
            return
        for p in self._policies():
            if _rd(p + "/scaling_governor") != gov:
                _wr(p + "/scaling_governor", gov)

    def set_power_profile(self, name):
        """power-profiles-daemon (GNOME/KDE 'Power Mode'): performance / balanced / power-saver."""
        if self.simulate or not name or getattr(self, "_ppd", None) == name:
            return
        try:
            r = subprocess.run(["powerprofilesctl", "set", name], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise MSRError("powerprofilesctl không chạy được: %s" % e)
        if r.returncode != 0:
            raise MSRError("powerprofilesctl: %s" % (r.stderr.strip() or r.returncode))
        self._ppd = name

    # ------------------------------------------------ limit reasons
    def read_limits(self):
        return {k: self.msr.safe(0, r, 0) for k, r in
                (("core", MSR_CORE_PERF_LIMIT), ("gpu", MSR_GT_PERF_LIMIT), ("ring", MSR_RING_PERF_LIMIT))}

    def clear_limit_logs(self):
        for r in (MSR_CORE_PERF_LIMIT, MSR_GT_PERF_LIMIT, MSR_RING_PERF_LIMIT):
            try:
                self.msr.write(0, r, 0)
            except MSRError:
                pass

    # ------------------------------------------------ C-state limit
    def read_cst_limit(self):
        v = self.msr.safe(0, MSR_PKG_CST_CONFIG, 0)
        return v & 0xF, bool(v >> 15 & 1)

    DEMOTION_BITS = [(25, "C3 auto demotion"), (26, "C1 auto demotion"),
                     (27, "C3 undemotion"), (28, "C1 undemotion")]

    def read_demotion(self):
        v = self.msr.safe(0, MSR_PKG_CST_CONFIG, 0)
        return {b: bool(v >> b & 1) for b, _ in self.DEMOTION_BITS}

    def write_demotion(self, bit, on):
        if self.read_cst_limit()[1]:
            raise MSRError("MSR 0xE2 bị khóa bởi BIOS.")
        self.set_bit(MSR_PKG_CST_CONFIG, bit, on)

    def write_cst_limit(self, limit):
        lim, locked = self.read_cst_limit()
        if locked:
            raise MSRError("MSR 0xE2 (C-state limit) bị khóa bởi BIOS.")
        self.msr.rmw(MSR_PKG_CST_CONFIG, 0xF, int(limit) & 0xF)

    # ------------------------------------------------ raw sample
    def read_raw(self):
        s = {"t": time.time(), "cpu": {}}
        sf = self.msr.safe
        for c in self.cpus:
            s["cpu"][c] = dict(tsc=sf(c, MSR_TSC, 0), mperf=sf(c, MSR_MPERF, 0),
                               aperf=sf(c, MSR_APERF, 0), therm=sf(c, MSR_THERM_STATUS, 0),
                               perf=sf(c, MSR_PERF_STATUS, 0), mod=sf(c, MSR_CLOCK_MOD, 0),
                               c3=sf(c, MSR_CORE_C3, 0), c6=sf(c, MSR_CORE_C6, 0),
                               c7=sf(c, MSR_CORE_C7, 0))
        s["e_pkg"] = sf(0, MSR_PKG_ENERGY)
        s["e_pp0"] = sf(0, MSR_PP0_ENERGY)
        s["e_pp1"] = sf(0, MSR_PP1_ENERGY)
        s["e_dram"] = sf(0, MSR_DRAM_ENERGY)
        s["pkg_therm"] = sf(0, MSR_PKG_THERM_STATUS, 0)
        s["pc"] = {name: sf(0, reg) for name, reg in PKG_CSTATES}
        s["limits"] = self.read_limits()
        return s

    # ------------------------------------------------ snapshot / restore
    def snapshot(self):
        snap = {}
        for reg in (MSR_CLOCK_MOD, MSR_PERF_CTL, MSR_HWP_REQ, MSR_MISC_ENABLE, MSR_POWER_CTL,
                    MSR_PKG_POWER_LIMIT, MSR_TEMP_TARGET, MSR_TURBO_RATIO, MSR_PP0_POWER_LIMIT,
                    MSR_VR_CURRENT, MSR_UNCORE_RATIO, MSR_CTDP_CONTROL, MSR_PKG_CST_CONFIG):
            v = self.msr.safe(0, reg)
            if v is not None:
                snap[reg] = v
        snap["volt"] = {}
        for key, plane, _ in PLANES:
            try:
                snap["volt"][plane] = self.read_vf(plane)
            except MSRError:
                pass
        snap["governor"] = None if self.simulate else _rd((self._policies() or ["/nonexistent"])[0] + "/scaling_governor")
        snap["no_turbo"] = None if self.simulate else _rd(self._intel_pstate("no_turbo"))
        try:
            snap["mmio"] = self._mmio()
        except Exception:
            snap["mmio"] = None
        return snap

    def restore(self, snap):
        errs = []
        try:
            self.uncap()
        except (MSRError, OSError) as e:
            errs.append(str(e))
        per_thread = (MSR_CLOCK_MOD, MSR_PERF_CTL, MSR_HWP_REQ, MSR_MISC_ENABLE)
        for reg, v in snap.items():
            if not isinstance(reg, int):
                continue
            try:
                if reg == MSR_PKG_POWER_LIMIT and self.msr.read(0, reg) >> 63 & 1:
                    continue
                if reg in (MSR_PKG_CST_CONFIG,) and self.msr.read(0, reg) >> 15 & 1:
                    continue
                if reg in (MSR_CTDP_CONTROL, MSR_PP0_POWER_LIMIT) and self.msr.read(0, reg) >> 31 & 1:
                    continue
                if reg in per_thread:
                    self.msr.write_all(reg, v)
                else:
                    self.msr.write(0, reg, v)
            except MSRError as e:
                errs.append(str(e))
        for plane, vf in snap.get("volt", {}).items():
            try:
                self.write_vf(plane, vf["offset_mv"], vf["static"], vf["target_v"], vf["ratio"])
            except MSRError as e:
                errs.append(str(e))
        if snap.get("governor"):
            try:
                self.set_governor(snap["governor"])
            except OSError:
                pass
        if snap.get("no_turbo") is not None:
            try:
                _wr(self._intel_pstate("no_turbo"), snap["no_turbo"])
            except OSError:
                pass
        if snap.get("mmio") is not None:
            try:
                self._mmio(snap["mmio"])
            except Exception:
                pass
        return errs


# --------------------------------------------------------- monitoring --
class Monitor:
    def __init__(self, ctl):
        self.ctl = ctl
        self.prev = None
        self.maxtemp = {}
        self.last = None
        self.pmin = self.pmax = None
        self.vmin, self.vmax = {}, {}
        self.vhist = []  # (max VID, avg FID) per sample, newest last

    def reset_max(self):
        self.maxtemp = {}
        self.pmin = self.pmax = None
        self.vmin, self.vmax = {}, {}

    def update(self):
        raw = self.ctl.read_raw()
        res = self.compute(self.prev, raw) if self.prev else None
        self.prev = raw
        if res:
            self.last = res
        return res

    def compute(self, a, b):
        ctl = self.ctl
        dt = max(1e-3, b["t"] - a["t"])
        out = {"cpus": [], "dt": dt}
        cc = {"c3": [], "c6": [], "c7": []}
        for c in ctl.cpus:
            p, q = a["cpu"][c], b["cpu"][c]
            dtsc = max(1, q["tsc"] - p["tsc"])
            dm = max(1, q["mperf"] - p["mperf"])
            da = max(0, q["aperf"] - p["aperf"])
            ratio = ctl.base_ratio * da / dm
            c0 = min(100.0, 100.0 * dm / dtsc)
            temp = ctl.tjmax - ((q["therm"] >> 16) & 0x7F)
            self.maxtemp[c] = max(self.maxtemp.get(c, 0), temp)
            mod = q["mod"]
            modp = ((mod >> 1) & 7) * 12.5 if (mod >> 4 & 1) and (mod >> 1) & 7 else 100.0
            vid = ((q["perf"] >> 32) & 0xFFFF) / 8192.0
            if vid > 0:
                self.vmin[c] = min(self.vmin.get(c, vid), vid)
                self.vmax[c] = max(self.vmax.get(c, vid), vid)
            row = dict(cpu=c, core=ctl.core_of.get(c, c), fid=ratio, mhz=ratio * 100.0, c0=c0,
                       mod=modp, temp=temp, max=self.maxtemp[c], vid=vid,
                       vmin=self.vmin.get(c, vid), vmax=self.vmax.get(c, vid))
            for k in ("c3", "c6", "c7"):
                row[k] = min(100.0, 100.0 * max(0, q[k] - p[k]) / dtsc)
                cc[k].append(row[k])
            out["cpus"].append(row)
        rows = out["cpus"]
        out["avg_fid"] = sum(r["fid"] for r in rows) / len(rows)
        out["avg_c0"] = sum(r["c0"] for r in rows) / len(rows)
        out["vid"] = max(r["vid"] for r in rows)
        self.vhist.append((out["vid"], out["avg_fid"]))
        del self.vhist[:-300]
        out["core_cstates"] = {k: sum(v) / len(v) for k, v in cc.items()}
        out["pkg_temp"] = ctl.tjmax - ((b["pkg_therm"] >> 16) & 0x7F)
        for k in ("pkg", "pp0", "pp1", "dram"):
            ea, eb = a["e_" + k], b["e_" + k]
            out["w_" + k] = None if ea is None or eb is None else \
                ((eb - ea) & 0xFFFFFFFF) * ctl.energy_unit / dt
        dtsc0 = max(1, b["cpu"][ctl.cpus[0]]["tsc"] - a["cpu"][ctl.cpus[0]]["tsc"])
        out["bclk"] = dtsc0 / dt / ctl.base_ratio / 1e6
        if out["w_pkg"] is not None:
            self.pmin = out["w_pkg"] if self.pmin is None else min(self.pmin, out["w_pkg"])
            self.pmax = out["w_pkg"] if self.pmax is None else max(self.pmax, out["w_pkg"])
        out["pmin"], out["pmax"] = self.pmin, self.pmax
        out["pc"] = {}
        for name, _ in PKG_CSTATES:
            x, y = a["pc"].get(name), b["pc"].get(name)
            out["pc"][name] = None if x is None or y is None else min(100.0, 100.0 * max(0, y - x) / dtsc0)
        out["limits"] = b["limits"]
        lc = b["limits"]["core"]
        out["flags"] = dict(prochot=bool(lc & 0b11), edp=bool(lc & (0b111 << 6)),
                            pl1=bool(lc >> 10 & 1), pl2=bool(lc >> 11 & 1))
        return out


# ------------------------------------------------------- configuration --
PROFILE_NAMES = ["Performance", "Game", "Internet", "Battery"]


def blank_profile(name):
    return {
        "name": name,
        "clock_mod": {"enabled": False, "duty": 100.0},
        "set_multiplier": {"enabled": False, "ratio": 41},
        "speed_shift": {"enabled": False, "epp": 128, "min": 8, "max": 41},
        "disable_turbo": False,
        "bd_prochot": True,
        "speedstep": True,
        "c1e": True,
        "fivr": {"enabled": False, "link_core_cache": True,
                 "planes": {k: {"apply": k in ("core", "cache"), "mv": 0, "static": False, "target_v": 0.0}
                            for k, _, _ in PLANES}},
        "tpl": {"enabled": False, "pl1": 45.0, "pl1_en": True, "pl1_clamp": False, "tw1": 28.0,
                "pl2": 90.0, "pl2_en": True, "pl2_clamp": False, "lock": False, "mmio_sync": False,
                "pp0_enabled": False, "pp0": 0.0, "pp0_tw": 1.0, "pp0_lock": False, "mmio_lock": False,
                "current_enabled": False, "current": 112.0, "ctdp_enabled": False, "ctdp_level": 0},
        "tcc": {"enabled": False, "offset": 0},
        "turbo_ratio": {"enabled": False, "ratios": [41, 40, 39, 39, 39, 39, 39, 39]},
        "power_saver": {"enabled": False, "c0": 40.0},
        "cache_ratio": {"enabled": False, "min": 8, "max": 37},
        "power_plan": {"governor": "", "ppd": ""},
        "cstates": {"enabled": False, "limit": 8},
    }


def profile_from_hw(ctl, name):
    p = blank_profile(name)
    g = lambda f, d: _try(f, d)
    p["clock_mod"]["duty"] = g(ctl.get_clock_mod, 100.0)
    p["set_multiplier"]["ratio"] = g(ctl.get_multiplier, ctl.max_turbo) or ctl.max_turbo
    h = g(ctl.get_hwp, None)
    if h:
        p["speed_shift"].update(epp=h["epp"], min=h["min"] or ctl.min_ratio, max=h["max"] or ctl.max_turbo)
    p["disable_turbo"] = g(ctl.get_turbo_disabled, False)
    p["bd_prochot"] = g(ctl.get_bd_prochot, True)
    p["speedstep"] = g(ctl.get_speedstep, True)
    p["c1e"] = g(ctl.get_c1e, True)
    pl = g(ctl.read_pl, None)
    if pl:
        for k in ("pl1", "pl1_en", "pl1_clamp", "tw1", "pl2", "pl2_en", "pl2_clamp"):
            p["tpl"][k] = pl[k]
    pp0, _ = g(ctl.read_pp0, (0.0, False))
    p["tpl"]["pp0"] = pp0
    cur, _ = g(ctl.read_current_limit, (112.0, False))
    p["tpl"]["current"] = cur
    p["tcc"]["offset"] = g(ctl.read_tcc, 0)
    p["turbo_ratio"]["ratios"] = g(ctl.read_turbo_ratios, p["turbo_ratio"]["ratios"])
    for k, plane, _ in PLANES:
        vf = g(lambda: ctl.read_vf(plane), None)
        if vf:
            p["fivr"]["planes"][k].update(mv=round(vf["offset_mv"], 1), static=vf["static"],
                                          target_v=round(vf["target_v"], 3))
    cr = g(ctl.read_cache_ratio, None)
    if cr:
        p["cache_ratio"].update(min=cr[0], max=cr[1])
    p["cstates"]["limit"] = g(ctl.read_cst_limit, (8, False))[0]
    p["tpl"]["ctdp_level"] = g(ctl.read_ctdp, {"current": 0})["current"]
    return p


def _try(f, default):
    try:
        return f()
    except Exception:
        return default


DEFAULT_OPTIONS = {
    "interval_ms": 1000, "reapply_s": 5, "temp_alarm": 95, "alarm_profile": -1,
    "fahrenheit": False, "log_enabled": False, "log_path": "/var/log/tslinux/tslinux.csv",
    "ac_profile": -1, "battery_profile": -1, "apply_at_boot": False,
    "start_minimized": False, "more_data": False, "turned_on": False,
    "low_batt_pct": 20, "low_batt_profile": -1, "dc_turnoff_s": 0,
    "gpu_monitor": False, "gpu_alarm": 87, "run_program": "",
    "hotkeys_enabled": False,
    "hotkeys": {"profile1": "ctrl+alt+1", "profile2": "ctrl+alt+2", "profile3": "ctrl+alt+3",
                "profile4": "ctrl+alt+4", "toggle": "ctrl+alt+0", "show": "ctrl+alt+t"},
    "on_top": False, "minimize_on_close": False, "title_info": True, "dark": False,
    "safe_start": True, "stop_data": False, "bench_scores": {},
    "theme_mode": "system", "seed": "teal",
}


def config_path(simulate):
    if simulate or os.geteuid() != 0:
        return os.environ.get("TSLINUX_CONFIG", USER_CONFIG)
    return os.environ.get("TSLINUX_CONFIG", SYS_CONFIG)


def load_config(ctl, simulate):
    path = config_path(simulate)
    cfg = None
    try:
        with open(path) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        pass
    if not cfg or "profiles" not in cfg:
        hw = profile_from_hw(ctl, PROFILE_NAMES[0])
        profs = []
        for n in PROFILE_NAMES:
            q = copy.deepcopy(hw)
            q["name"] = n
            profs.append(q)
        cfg = {"version": 1, "active_profile": 0, "profiles": profs}
    opts = copy.deepcopy(DEFAULT_OPTIONS)
    raw = cfg.get("options", {})
    opts.update(raw)
    if "theme_mode" not in raw and raw.get("dark"):
        opts["theme_mode"] = "dark"
    cfg["options"] = opts
    # fill keys added in newer versions
    for i, p in enumerate(cfg["profiles"]):
        base = blank_profile(p.get("name", PROFILE_NAMES[i % 4]))
        _deep_fill(p, base)
    cfg["_path"] = path
    return cfg


def _deep_fill(dst, src):
    for k, v in src.items():
        if k not in dst:
            dst[k] = copy.deepcopy(v)
        elif isinstance(v, dict) and isinstance(dst[k], dict):
            _deep_fill(dst[k], v)


def save_config(cfg):
    path = cfg["_path"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


# ----------------------------------------------------- apply a profile --
def apply_profile(ctl, prof, skip_fivr=False):
    """Apply everything in a profile. Returns a list of error/notice strings."""
    msgs = []

    def do(label, fn):
        try:
            r = fn()
            if isinstance(r, list):
                msgs.extend("%s: %s" % (label, m) for m in r)
        except (MSRError, OSError) as e:
            msgs.append("%s: %s" % (label, e))

    cm = prof["clock_mod"]
    do("Clock Modulation", lambda: ctl.set_clock_mod(cm["duty"] if cm["enabled"] else 100))
    if prof["set_multiplier"]["enabled"]:
        def mult():
            ctl.set_multiplier(prof["set_multiplier"]["ratio"])
            if ctl.hwp and not prof["speed_shift"]["enabled"]:
                # HWP ignores PERF_CTL: pin the clock through the HWP max ratio instead
                ctl.cap_ratio(prof["set_multiplier"]["ratio"])
        do("Set Multiplier", mult)
    elif ctl.hwp and not prof["speed_shift"]["enabled"]:
        do("Set Multiplier", ctl.uncap)
    ss = prof["speed_shift"]
    if ss["enabled"]:
        do("Speed Shift", lambda: ctl.set_hwp(ss["epp"], ss["min"], ss["max"]))
    do("Disable Turbo", lambda: ctl.set_turbo_disabled(prof["disable_turbo"]))
    do("BD PROCHOT", lambda: ctl.set_bd_prochot(prof["bd_prochot"]))
    do("SpeedStep", lambda: ctl.set_speedstep(prof["speedstep"]))
    do("C1E", lambda: ctl.set_c1e(prof["c1e"]))

    fv = prof["fivr"]
    if fv["enabled"] and not skip_fivr:
        planes = fv["planes"]
        if fv.get("link_core_cache"):
            planes["cache"]["mv"] = planes["core"]["mv"]
            planes["cache"]["apply"] = planes["core"]["apply"]
        for key, plane, name in PLANES:
            pc = planes[key]
            if pc["apply"]:
                def wv(plane=plane, pc=pc):
                    if not ctl.write_vf(plane, pc["mv"], pc.get("static", False), pc.get("target_v", 0.0)):
                        return ["giá trị đọc lại không khớp – undervolt có thể bị BIOS/microcode khóa"]
                do("FIVR " + name, wv)

    tp = prof["tpl"]
    if tp["enabled"]:
        do("Power Limit (MSR)", lambda: ctl.write_pl(tp))
        if tp.get("mmio_sync"):
            do("Power Limit (MMIO)", lambda: ctl.write_mmio_pl(tp))
        if tp.get("pp0_enabled"):
            do("PP0 Limit", lambda: ctl.write_pp0(tp["pp0"], True, tp.get("pp0_tw"), tp.get("pp0_lock")))
        if tp.get("ctdp_enabled"):
            def ctdp():
                if ctl.read_ctdp()["current"] != tp["ctdp_level"]:
                    ctl.write_ctdp(tp["ctdp_level"])
            do("Config TDP", ctdp)
        if tp.get("current_enabled"):
            do("Current Limit", lambda: ctl.write_current_limit(tp["current"]))
    if prof["tcc"]["enabled"]:
        def tcc():
            if not ctl.tcc_writable:
                return ["CPU báo TCC offset không cho phép ghi"]
            ctl.write_tcc(prof["tcc"]["offset"])
        do("TCC Offset", tcc)
    if prof["turbo_ratio"]["enabled"]:
        do("Turbo Ratio", lambda: ctl.write_turbo_ratios(prof["turbo_ratio"]["ratios"]))
    cr = prof["cache_ratio"]
    if cr["enabled"]:
        do("Cache Ratio", lambda: ctl.write_cache_ratio(cr["min"], cr["max"]))
    cs = prof["cstates"]
    if cs["enabled"]:
        def cst():
            lim, locked = ctl.read_cst_limit()
            if lim != cs["limit"]:
                if locked:
                    return ["C-state limit bị BIOS khóa"]
                ctl.write_cst_limit(cs["limit"])
        do("C-State Limit", cst)
    pp = prof["power_plan"]
    if pp.get("governor"):
        do("Governor", lambda: ctl.set_governor(pp["governor"]))
    if pp.get("ppd"):
        do("Power Profile", lambda: ctl.set_power_profile(pp["ppd"]))
    return msgs


def on_ac_power():
    for p in glob.glob("/sys/class/power_supply/*"):
        if _rd(p + "/type") == "Mains":
            return _rd(p + "/online") == "1"
    return None


def battery_percent():
    for p in glob.glob("/sys/class/power_supply/*"):
        if _rd(p + "/type") == "Battery":
            c = _rd(p + "/capacity")
            if c and c.isdigit():
                return int(c)
    return None


def battery_info():
    """Returns dict(percent, watts, status) or None."""
    for p in glob.glob("/sys/class/power_supply/*"):
        if _rd(p + "/type") != "Battery":
            continue
        cap = _rd(p + "/capacity")
        pw = _rd(p + "/power_now")
        if pw and pw.lstrip("-").isdigit():
            watts = abs(int(pw)) / 1e6
        else:
            cur, vol = _rd(p + "/current_now"), _rd(p + "/voltage_now")
            watts = abs(int(cur)) * int(vol) / 1e12 if (cur and vol and cur.lstrip("-").isdigit()
                                                          and vol.isdigit()) else None
        vn = _rd(p + "/voltage_now")
        return dict(percent=int(cap) if cap and cap.isdigit() else None, watts=watts,
                    status=_rd(p + "/status", "?"), volts=int(vn) / 1e6 if vn and vn.isdigit() else None)
    return None


def uptime_str():
    try:
        sec = int(float(open("/proc/uptime").read().split()[0]))
    except (OSError, ValueError, IndexError):
        return "?"
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m, sec = divmod(sec, 60)
    return ("%dd " % d if d else "") + "%02d:%02d:%02d" % (h, m, sec)


class SysInfo:
    """Slow-changing info gathered in a background thread: GPUs and RAM speed."""

    def __init__(self, simulate, nvidia=False):
        self.sim = simulate
        self.nvidia = nvidia
        self.gpu = {}
        self.ddr = None
        threading.Thread(target=self._ddr, daemon=True).start()
        threading.Thread(target=self._loop, daemon=True).start()

    def _ddr(self):
        if self.sim:
            self.ddr = "DDR4-2667"
            return
        try:
            out = subprocess.run(["dmidecode", "-t", "17"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            return
        typ, spd = None, None
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("Type:") and "Unknown" not in line and not typ:
                typ = line.split(":", 1)[1].strip()
            if line.startswith(("Configured Memory Speed:", "Configured Clock Speed:")) and "Unknown" not in line:
                spd = line.split(":", 1)[1].strip().split()[0]
        if spd:
            self.ddr = "%s-%s" % (typ or "RAM", spd)

    @staticmethod
    def _nvidia_asleep():
        for d in glob.glob("/sys/bus/pci/devices/*"):
            if _rd(d + "/vendor") == "0x10de" and (_rd(d + "/class", "") or "").startswith("0x03"):
                return _rd(d + "/power/runtime_status") == "suspended"
        return None  # no NVIDIA card

    def _loop(self):
        while True:
            g = {}
            if self.sim:
                g["igpu_mhz"] = random.choice([300, 350, 450, 1100])
                if self.nvidia:
                    g["nv"] = dict(temp=52 + random.randint(-2, 2), watts=8.5, mhz=1200, util=12)
            else:
                for f in glob.glob("/sys/class/drm/card*/gt_act_freq_mhz") + \
                        glob.glob("/sys/class/drm/card*/device/tile0/gt0/freq0/act_freq"):
                    v = _rd(f)
                    if v and v.isdigit():
                        g["igpu_mhz"] = int(v)
                        break
                for h in glob.glob("/sys/class/hwmon/hwmon*"):
                    if _rd(h + "/name") == "amdgpu":
                        t = _rd(h + "/temp1_input")
                        if t and t.isdigit():
                            g["amd_temp"] = int(t) / 1000.0
                if self.nvidia:
                    asleep = self._nvidia_asleep()
                    if asleep:
                        g["nv"] = "sleep"
                    elif asleep is False:
                        try:
                            out = subprocess.run(
                                ["nvidia-smi", "--query-gpu=temperature.gpu,power.draw,clocks.gr,utilization.gpu",
                                 "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5).stdout
                            t, w, mhz, u = [x.strip() for x in out.splitlines()[0].split(",")]
                            g["nv"] = dict(temp=float(t), watts=_try(lambda: float(w), None),
                                           mhz=_try(lambda: int(mhz), None), util=_try(lambda: int(u), None))
                        except Exception:
                            pass
            self.gpu = g
            time.sleep(2)

    def gpu_temp(self):
        nv = self.gpu.get("nv")
        if isinstance(nv, dict):
            return nv["temp"]
        return self.gpu.get("amd_temp")

    def gpu_text(self):
        parts = []
        if "igpu_mhz" in self.gpu:
            parts.append("iGPU %d MHz" % self.gpu["igpu_mhz"])
        nv = self.gpu.get("nv")
        if nv == "sleep":
            parts.append("NVIDIA ngủ")
        elif isinstance(nv, dict):
            parts.append("NVIDIA %.0f°C %s %s" % (nv["temp"], "%.1f W" % nv["watts"] if nv["watts"] else "",
                                                 "%d MHz" % nv["mhz"] if nv["mhz"] else ""))
        if "amd_temp" in self.gpu:
            parts.append("AMD GPU %.0f°C" % self.gpu["amd_temp"])
        return "  ".join(parts)


def pick_profile(cfg):
    o = cfg["options"]
    ac = on_ac_power()
    if ac is False and o.get("low_batt_profile", -1) >= 0:
        b = battery_percent()
        if b is not None and b <= o.get("low_batt_pct", 20):
            return o["low_batt_profile"]
    if ac is True and o["ac_profile"] >= 0:
        return o["ac_profile"]
    if ac is False and o["battery_profile"] >= 0:
        return o["battery_profile"]
    return cfg["active_profile"]


def fivr_values(prof):
    fv = prof["fivr"]
    return json.dumps([fv["enabled"]] + [fv["planes"][k] for k, _, _ in PLANES], sort_keys=True)


def mark_fivr_pending(simulate):
    if simulate:
        return
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(FIVR_MARKER, "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


def clear_fivr_pending():
    try:
        os.remove(FIVR_MARKER)
    except OSError:
        pass


# --------------------------------------------------------------- bench --
class Bench:
    """CPU benchmark in the spirit of TS Bench: fixed amount of hashing work split over threads."""
    SIZES = {"32M": 32, "64M": 64, "128M": 128, "256M": 256, "512M": 512, "1024M": 1024}

    def __init__(self, size="64M", threads=None):
        self.total = self.SIZES.get(size, 64) * 250_000
        self.threads = threads or os.cpu_count() or 4
        self.done = 0
        self.lock = threading.Lock()
        self.stop_flag = False
        self.start_t = self.end_t = None
        self.running = False

    def _worker(self, share):
        chunk = 50_000
        left = share
        while left > 0 and not self.stop_flag:
            n = min(chunk, left)
            hashlib.pbkdf2_hmac("sha256", b"tslinux", b"bench-salt", n)
            left -= n
            with self.lock:
                self.done += n

    def start(self):
        self.running = True
        self.start_t = time.time()
        share = self.total // self.threads
        self.ts = [threading.Thread(target=self._worker, args=(share,), daemon=True)
                   for _ in range(self.threads)]
        for t in self.ts:
            t.start()
        threading.Thread(target=self._join, daemon=True).start()

    def _join(self):
        for t in self.ts:
            t.join()
        self.end_t = time.time()
        self.running = False

    def progress(self):
        return min(1.0, self.done / float(self.total))

    def elapsed(self):
        return (self.end_t or time.time()) - (self.start_t or time.time())


# ----------------------------------------------------------------- CLI --
def cmd_status(ctl):
    print("%s %s — %s" % (APP, VERSION, ctl.model))
    for w in ctl.warnings():
        print("! " + w)
    print("Base ratio %d, max turbo %d, TjMax %d°C, TDP %.0f W, HWP %s" %
          (ctl.base_ratio, ctl.max_turbo, ctl.tjmax, ctl.tdp, "on" if ctl.hwp else "off"))
    mon = Monitor(ctl)
    mon.update()
    time.sleep(1.0)
    r = mon.update()
    print("\nCPU core  FID   MHz    C0%   Mod   °C   VID")
    for row in r["cpus"]:
        print("%3d %4d %5.1f %6.0f %6.1f %5.1f %4d %6.4f" % (row["cpu"], row["core"], row["fid"], row["mhz"],
                                                         row["c0"], row["mod"], row["temp"], row["vid"]))
    print("\nPackage %d°C, power %s W" % (r["pkg_temp"], "%.1f" % r["w_pkg"] if r["w_pkg"] is not None else "?"))
    pl = _try(ctl.read_pl, None)
    if pl:
        print("PL1 %.1f W (%.2f s)  PL2 %.1f W  lock=%s" % (pl["pl1"], pl["tw1"], pl["pl2"], pl["lock"]))
    print("BD PROCHOT=%s  C1E=%s  SpeedStep=%s  Turbo disabled=%s  TCC offset=%s" % (
        _try(ctl.get_bd_prochot, "?"), _try(ctl.get_c1e, "?"), _try(ctl.get_speedstep, "?"),
        _try(ctl.get_turbo_disabled, "?"), _try(ctl.read_tcc, "?")))
    print("FIVR: " + ", ".join("%s %+.1f mV" % (n, _try(lambda: ctl.read_offset(p), float("nan")))
                                for _, p, n in PLANES))
    act = [n for b, n in LIMIT_BITS if r["limits"]["core"] >> b & 1]
    print("Limit reasons (core): " + (", ".join(act) or "none"))


def cmd_apply(ctl, cfg, profile=None, skip_fivr=False):
    idx = profile if profile is not None else pick_profile(cfg)
    prof = cfg["profiles"][idx]
    msgs = apply_profile(ctl, prof, skip_fivr=skip_fivr)
    print("Applied profile %d (%s)" % (idx + 1, prof["name"]))
    for m in msgs:
        print("  ! " + m)
    return msgs


def cmd_daemon(ctl, simulate, boot=False):
    cmdline = _rd("/proc/cmdline", "")
    if "tslinux.noapply" in cmdline:
        print("tslinux.noapply có trong cmdline – bỏ qua.")
        return
    cfg = load_config(ctl, simulate)
    if boot and not cfg["options"].get("apply_at_boot"):
        print("apply_at_boot = false – daemon không áp dụng gì.")
        return
    skip_fivr = False
    if boot and cfg["options"].get("safe_start", True) and os.path.exists(FIVR_MARKER):
        print("Phát hiện lần undervolt trước chưa được xác nhận ổn định (có thể đã treo máy) – "
              "bỏ qua FIVR ở lần khởi động này.")
        skip_fivr = True
        clear_fivr_pending()
    mtime = 0
    last_idx = None
    while True:
        try:
            m = os.path.getmtime(cfg["_path"])
            if m != mtime:
                mtime = m
                cfg = load_config(ctl, simulate)
            if cfg["options"].get("turned_on", True):
                idx = pick_profile(cfg)
                msgs = apply_profile(ctl, cfg["profiles"][idx], skip_fivr=skip_fivr)
                if idx != last_idx:
                    print("profile %d (%s) applied" % (idx + 1, cfg["profiles"][idx]["name"]), flush=True)
                    for x in msgs:
                        print("  ! " + x, flush=True)
                    last_idx = idx
        except Exception as e:  # keep the daemon alive
            print("error: %s" % e, flush=True)
        time.sleep(max(1, cfg["options"].get("reapply_s", 5)))


# ========================================================== controller ==
class Controller:
    """UI-independent behaviour shared by the GUIs: applying profiles, Turn On/Off, Power Saver,
    AC / battery / low-battery rules, alarms, resume detection, CSV log, hotkeys, bench stats.
    Every public method takes self.lock, so UI callbacks and the monitor thread can both call in."""

    def __init__(self, ctl, simulate, notify=None):
        self.ctl = ctl
        self.simulate = simulate
        self.cfg = load_config(ctl, simulate)
        self.opts = self.cfg["options"]
        self.notify = notify or (lambda msg, warn=False: None)
        self.on_profile_changed = lambda: None
        self.on_hotkey_show = lambda: None
        self.on_turned = lambda: None
        self.lock = threading.RLock()
        self.mon = Monitor(ctl)
        self.sys = SysInfo(simulate, self.opts["gpu_monitor"])
        self.snapshot = ctl.snapshot()
        self.last_apply = 0
        self.last_tick = time.time()
        self.auto_state = self._auto_state()
        self.battery_since = None
        self.alarm_active = False
        self.ps_active = False
        self.log_fh = None
        self.confirmed_fivr = fivr_values(self.prof())
        self.bench = None
        self.bench_stats = None
        self.hk = None
        self.last = None
        self.extra = {}

    def start(self):
        for w in self.ctl.warnings():
            self.notify(w, True)
        if self.opts["turned_on"]:
            self.apply_now(show=True)
        self.start_hotkeys()

    # ---------------------------------------------------- basics
    def prof(self):
        return self.cfg["profiles"][self.cfg["active_profile"]]

    def T(self, c):
        return c * 9 / 5 + 32 if self.opts["fahrenheit"] else c

    def unit(self):
        return "°F" if self.opts["fahrenheit"] else "°C"

    def save(self):
        try:
            save_config(self.cfg)
        except OSError as e:
            self.notify("Không lưu được cấu hình: %s" % e, True)

    def _auto_state(self):
        ac = on_ac_power()
        b = battery_percent()
        return ac, (ac is False and b is not None and b <= self.opts.get("low_batt_pct", 20))

    # ---------------------------------------------------- actions
    def commit(self):
        """Save the profile after an edit and apply it if TSLinux is turned on."""
        with self.lock:
            self.save()
            if self.opts["turned_on"]:
                return self.apply_now(show=True)
            self.notify("Đã lưu. Bật 'Turn On' để áp dụng lên CPU.")
            return []

    def switch_profile(self, i, reason=""):
        with self.lock:
            cmd = self.opts.get("run_program", "").strip()
            if cmd:
                try:
                    env = dict(os.environ, TSLINUX_PROFILE=str(i + 1),
                               TSLINUX_PROFILE_NAME=self.cfg["profiles"][i]["name"])
                    subprocess.Popen(cmd, shell=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError as e:
                    self.notify("Run Program lỗi: %s" % e, True)
            self.cfg["active_profile"] = i
            self.ps_active = False
            self.save()
            if self.opts["turned_on"]:
                self.apply_now(show=False)
            self.notify("Profile %d — %s%s" % (i + 1, self.prof()["name"], (" (%s)" % reason) if reason else ""))
        self.on_profile_changed()

    def toggle_on(self):
        with self.lock:
            self.opts["turned_on"] = not self.opts["turned_on"]
            self.save()
            if self.opts["turned_on"]:
                self.snapshot = self.ctl.snapshot()
                self.apply_now(show=True)
            else:
                self.ps_active = False
                errs = self.ctl.restore(self.snapshot)
                self.notify("Đã tắt và khôi phục giá trị gốc." + (" Lỗi: " + "; ".join(errs) if errs else ""),
                            bool(errs))
        self.on_turned()

    def _ps_cap(self):
        try:
            if self.ctl.hwp:
                self.ctl.cap_ratio(self.ctl.min_ratio)
            else:
                self.ctl.set_multiplier(self.ctl.min_ratio)
        except (MSRError, OSError) as e:
            self.notify("Power Saver: %s" % e, True)

    def apply_now(self, show=False):
        with self.lock:
            p = self.prof()
            fv = fivr_values(p)
            if p["fivr"]["enabled"] and fv != self.confirmed_fivr and self.opts.get("safe_start", True):
                mark_fivr_pending(self.simulate)
                t = threading.Timer(120, self._confirm_fivr, args=(fv,))
                t.daemon = True
                t.start()
            msgs = apply_profile(self.ctl, p)
            if self.ps_active:
                self._ps_cap()
            self.last_apply = time.time()
            if show:
                if msgs:
                    self.notify(" | ".join(msgs), True)
                else:
                    self.notify("Đã áp dụng profile %d — %s" % (self.cfg["active_profile"] + 1, p["name"]))
            return msgs

    def _confirm_fivr(self, fv):
        with self.lock:
            if fivr_values(self.prof()) == fv:
                self.confirmed_fivr = fv
                clear_fivr_pending()

    def sync_profiles(self):
        with self.lock:
            for i in range(1, 4):
                name = self.cfg["profiles"][i]["name"]
                self.cfg["profiles"][i] = copy.deepcopy(self.cfg["profiles"][0])
                self.cfg["profiles"][i]["name"] = name
            self.save()
        self.on_profile_changed()

    def options_changed(self):
        """Call after editing self.opts from a settings screen."""
        with self.lock:
            if self.log_fh:
                self.log_fh.close()
                self.log_fh = None
            self.sys.nvidia = self.opts["gpu_monitor"]
            self.auto_state = None
            self.start_hotkeys()
            self.save()

    # ---------------------------------------------------- hotkeys
    def start_hotkeys(self):
        if self.hk:
            self.hk.stop = True
            self.hk = None
        if self.opts["hotkeys_enabled"] and not self.simulate:
            self.hk = HotkeyListener(self.opts["hotkeys"], self._hotkey)

    def _hotkey(self, name):
        try:
            if name.startswith("profile"):
                self.switch_profile(int(name[-1]) - 1, "hotkey")
            elif name == "toggle":
                self.toggle_on()
            elif name == "show":
                self.on_hotkey_show()
        except Exception as e:
            self.notify("Hotkey lỗi: %s" % e, True)

    # ---------------------------------------------------- bench
    def start_bench(self, size, threads):
        with self.lock:
            if self.bench and self.bench.running:
                return False
            self.bench = Bench(size, int(threads))
            self.bench.size = size
            self.bench_stats = dict(n=0, fid=0.0, max_t=0, w=0.0)
            self.bench.start()
            return True

    def bench_summary(self):
        bs = self.bench_stats or {}
        return dict(fid=bs["fid"] / bs["n"] if bs.get("n") else 0.0, max_t=bs.get("max_t", 0), w=bs.get("w", 0.0))

    def finish_bench(self):
        """Call once when the running bench ends. Returns (history line, new_record)."""
        with self.lock:
            b = self.bench
            s = self.bench_summary()
            key = "%s x%d" % (b.size, b.threads)
            line = "%s %s %-11s %.3f s  FID %.2f  %d%s" % (
                datetime.datetime.now().strftime("%H:%M:%S"), "DỪNG" if b.stop_flag else "XONG", key,
                b.elapsed(), s["fid"], self.T(s["max_t"]), self.unit())
            scores = self.opts.setdefault("bench_scores", {})
            record = False
            if not b.stop_flag and (key not in scores or b.elapsed() < scores[key]["time"]):
                scores[key] = dict(time=round(b.elapsed(), 3), fid=round(s["fid"], 2), temp=int(s["max_t"]),
                                   profile=self.cfg["active_profile"] + 1,
                                   date=datetime.datetime.now().strftime("%Y-%m-%d"))
                self.save()
                record = True
            self.bench_stats = None
            return line, record

    # ---------------------------------------------------- periodic work
    def tick(self):
        """One monitoring step. Returns the Monitor result (or None); extra info is in self.extra."""
        with self.lock:
            return self._tick()

    def _tick(self):
        o = self.opts
        now = time.time()
        gap = now - self.last_tick
        self.last_tick = now
        if gap > max(10.0, 3 * o["interval_ms"] / 1000.0):
            self.mon.prev = None
            if o["turned_on"]:
                self.apply_now(show=False)
                self.notify("Phát hiện resume/sleep (%.0f s) – đã áp dụng lại profile." % gap)
        st = self._auto_state()
        if st != self.auto_state:
            self.auto_state = st
            target = pick_profile(self.cfg)
            if target != self.cfg["active_profile"]:
                self.switch_profile(target, "pin yếu" if st[1] else ("AC" if st[0] else "pin"))
        ac = st[0]
        if ac is False:
            self.battery_since = self.battery_since or now
            if o["dc_turnoff_s"] > 0 and o["turned_on"] and now - self.battery_since >= o["dc_turnoff_s"]:
                self.toggle_on()
                self.notify("Đã Turn Off sau %d s dùng pin." % o["dc_turnoff_s"])
        else:
            self.battery_since = None
        if o["turned_on"] and now - self.last_apply >= max(1, o["reapply_s"]):
            self.apply_now(show=False)

        bi = battery_info()
        self.extra = dict(ac=ac, bat=bi, stop_data=o["stop_data"], gpu_text=self.sys.gpu_text(),
                          gpu_temp=self.sys.gpu_temp(), ddr=self.sys.ddr, uptime=uptime_str())
        if o["stop_data"]:
            return None
        r = self.mon.update()
        if not r:
            return None
        p = self.prof()
        ps = p["power_saver"]
        if o["turned_on"] and ps["enabled"]:
            if r["avg_c0"] < ps["c0"] and not self.ps_active:
                self.ps_active = True
                self._ps_cap()
            elif r["avg_c0"] > ps["c0"] + 10 and self.ps_active:
                self.ps_active = False
                self.apply_now(show=False)
        elif self.ps_active:
            self.ps_active = False
            if o["turned_on"]:
                self.apply_now(show=False)

        alarm = o["temp_alarm"]
        gt = self.extra["gpu_temp"]
        flags = dict(r["flags"])
        flags["ps"] = self.ps_active
        cpu_alarm = r["pkg_temp"] >= alarm
        gpu_alarm = bool(o["gpu_monitor"] and gt is not None and gt >= o["gpu_alarm"])
        flags["alarm"] = cpu_alarm or gpu_alarm
        if flags["alarm"] and not self.alarm_active:
            self.alarm_active = True
            what = ("CPU %.0f%s" % (self.T(r["pkg_temp"]), self.unit())) if cpu_alarm else ("GPU %.0f°C" % gt)
            self.notify("CẢNH BÁO nhiệt độ: %s" % what, True)
            ap = o.get("alarm_profile", -1)
            if ap >= 0 and ap != self.cfg["active_profile"]:
                self.switch_profile(ap, "alarm")
        elif not flags["alarm"] and r["pkg_temp"] < alarm - 5 and (gt is None or gt < o["gpu_alarm"] - 5):
            self.alarm_active = False
        self.extra["flags"] = flags
        self.extra["title"] = "%.0f%s  %.2f GHz  %s  —  %s" % (
            self.T(r["pkg_temp"]), self.unit(), r["avg_fid"] / 10.0,
            "%.1f W" % r["w_pkg"] if r["w_pkg"] is not None else "–", APP)
        if o["log_enabled"]:
            self.write_log(r, bi, gt)
        if self.bench_stats is not None:
            bs = self.bench_stats
            bs["n"] += 1
            bs["fid"] += r["avg_fid"]
            bs["max_t"] = max(bs["max_t"], r["pkg_temp"])
            bs["w"] = max(bs["w"], r["w_pkg"] or 0)
        self.last = r
        return r

    def write_log(self, r, bi, gt):
        try:
            if not self.log_fh:
                path = self.opts["log_path"]
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                new = not os.path.exists(path)
                self.log_fh = open(path, "a", buffering=1)
                if new:
                    self.log_fh.write("time,profile,fid,c0,mod,pkg_temp,vid,pkg_w,pp0_w,gpu_w,"
                                      "gpu_temp,battery_pct,battery_w,flags\n")
            fl = "+".join(k for k, v in r["flags"].items() if v)
            self.log_fh.write("%s,%d,%.2f,%.1f,%.1f,%d,%.4f,%.2f,%.2f,%.2f,%s,%s,%s,%s\n" % (
                datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), self.cfg["active_profile"] + 1,
                r["avg_fid"], r["avg_c0"], r["cpus"][0]["mod"], r["pkg_temp"], r["vid"],
                r["w_pkg"] or 0, r["w_pp0"] or 0, r["w_pp1"] or 0, "" if gt is None else "%.0f" % gt,
                "" if not bi or bi["percent"] is None else bi["percent"],
                "" if not bi or not bi["watts"] else "%.2f" % bi["watts"], fl))
        except OSError as e:
            self.opts["log_enabled"] = False
            self.notify("Không ghi được log: %s" % e, True)

    def close(self):
        with self.lock:
            if self.hk:
                self.hk.stop = True
            if self.bench:
                self.bench.stop_flag = True
            if self.log_fh:
                self.log_fh.close()
                self.log_fh = None
            self.save()


# ============================================================= hotkeys ==
KEYCODES = {str(i): 1 + i for i in range(1, 10)}
KEYCODES["0"] = 11
for _i, _c in enumerate("qwertyuiop"):
    KEYCODES[_c] = 16 + _i
for _i, _c in enumerate("asdfghjkl"):
    KEYCODES[_c] = 30 + _i
for _i, _c in enumerate("zxcvbnm"):
    KEYCODES[_c] = 44 + _i
for _i in range(1, 11):
    KEYCODES["f%d" % _i] = 58 + _i
KEYCODES.update({"f11": 87, "f12": 88, "pause": 119, "home": 102, "end": 107, "insert": 110})
MODKEYS = {29: "ctrl", 97: "ctrl", 56: "alt", 100: "alt", 42: "shift", 54: "shift", 125: "super", 126: "super"}
HOTKEY_ACTIONS = [("profile1", "Profile 1"), ("profile2", "Profile 2"), ("profile3", "Profile 3"),
                  ("profile4", "Profile 4"), ("toggle", "Turn On / Off"), ("show", "Hiện / ẩn cửa sổ")]


class HotkeyListener:
    """System-wide hotkeys read straight from /dev/input (works on X11 and Wayland, needs root).
    Only key-down events that match a configured combination are acted on; nothing is stored."""
    FMT = "llHHi"

    def __init__(self, combos, callback):
        self.map = {}
        for name, txt in combos.items():
            k = self.parse(txt)
            if k:
                self.map[k] = name
        self.cb = callback
        self.stop = False
        self.error = None
        self.devices = []
        threading.Thread(target=self.run, daemon=True).start()

    @staticmethod
    def parse(txt):
        parts = [x for x in (txt or "").lower().replace(" ", "").split("+") if x]
        mods = frozenset(x for x in parts if x in ("ctrl", "alt", "shift", "super"))
        keys = [x for x in parts if x not in mods]
        if len(keys) != 1 or keys[0] not in KEYCODES:
            return None
        return mods, KEYCODES[keys[0]]

    @staticmethod
    def keyboards():
        devs = []
        for d in sorted(glob.glob("/sys/class/input/event*")):
            words = (_rd(d + "/device/capabilities/key", "") or "").split()
            if not words:
                continue
            low = int(words[-1], 16)
            if low >> 30 & 1 and low >> 2 & 1:  # has KEY_A and KEY_1 -> a real keyboard
                devs.append("/dev/input/" + os.path.basename(d))
        return devs

    def run(self):
        import select
        fds = {}
        for path in self.keyboards():
            try:
                fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = path
            except OSError:
                pass
        self.devices = list(fds.values())
        if not fds:
            self.error = "không mở được bàn phím trong /dev/input (cần root)"
            return
        size = struct.calcsize(self.FMT)
        held = set()
        try:
            while not self.stop:
                ready, _, _ = select.select(list(fds), [], [], 1.0)
                for fd in ready:
                    try:
                        data = os.read(fd, size * 64)
                    except OSError:
                        continue
                    for i in range(0, len(data) - size + 1, size):
                        _, _, typ, code, val = struct.unpack_from(self.FMT, data, i)
                        if typ != 1:
                            continue
                        if code in MODKEYS:
                            (held.add if val else held.discard)(code)
                        elif val == 1:
                            name = self.map.get((frozenset(MODKEYS[c] for c in held), code))
                            if name:
                                self.cb(name)
        finally:
            for fd in fds:
                os.close(fd)


# ================================================================= GUI ==
def run_gui(ctl, simulate):
    import tkinter as tk
    from tkinter import ttk, messagebox
    import queue

    cfg = load_config(ctl, simulate)

    class App:
        def __init__(self, root):
            self.root = root
            self.cfg = cfg
            self.opts = cfg["options"]
            self.mon = Monitor(ctl)
            self.sys = SysInfo(simulate, self.opts["gpu_monitor"])
            self.dialogs = {}
            self.snapshot = ctl.snapshot()
            self.last_apply = 0
            self.last_tick = time.time()
            self.auto_state = self._auto_state()
            self.battery_since = None
            self.alarm_active = False
            self.ps_active = False
            self.log_fh = None
            self._loading = False
            self._pending = None
            self.confirmed_fivr = fivr_values(self.prof())
            self.bench = None
            self.bench_stats = None
            self.hk = None
            self.hk_queue = queue.Queue()
            root.title("%s %s — %s" % (APP, VERSION, ctl.model))
            root.protocol("WM_DELETE_WINDOW", self.on_close_button)
            self.build()
            self.apply_theme()
            self.load_widgets()
            for w in ctl.warnings():
                self.notice(w, warn=True)
            if self.opts["turned_on"]:
                self.apply_now(show=True)
            root.attributes("-topmost", bool(self.opts["on_top"]))
            if self.opts["start_minimized"]:
                root.iconify()
            for i in range(4):
                root.bind("<Control-Key-%d>" % (i + 1), lambda e, i=i: self.switch_profile(i))
            self.start_hotkeys()
            root.after(200, self.tick)
            root.after(150, self.poll_hotkeys)

        # ---------------------------------------------------- helpers
        def prof(self):
            return self.cfg["profiles"][self.cfg["active_profile"]]

        def T(self, c):
            return c * 9 / 5 + 32 if self.opts["fahrenheit"] else c

        def unit(self):
            return "°F" if self.opts["fahrenheit"] else "°C"

        def notice(self, text, warn=False):
            self.msg_var.set(text)
            self.msg_lbl.configure(foreground="#e53935" if warn else ("#7fd17f" if self.opts["dark"] else "#205020"))

        def save(self):
            try:
                save_config(self.cfg)
            except OSError as e:
                self.notice("Không lưu được cấu hình: %s" % e, warn=True)

        def _auto_state(self):
            ac = on_ac_power()
            b = battery_percent()
            low = ac is False and b is not None and b <= self.opts.get("low_batt_pct", 20)
            return ac, low

        # ---------------------------------------------------- layout
        def build(self):
            r = self.root
            style = ttk.Style()
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
            style.configure("Ind.TLabel", padding=(6, 2), relief="groove", anchor="center")
            main = ttk.Frame(r, padding=6)
            main.grid(sticky="nsew")
            r.columnconfigure(0, weight=1)
            r.rowconfigure(0, weight=1)

            left = ttk.Frame(main)
            left.grid(row=0, column=0, sticky="nw", padx=(0, 8))
            self.v = {}

            def chk(row, key, text, cmd=None):
                var = tk.BooleanVar()
                self.v[key] = var
                ttk.Checkbutton(left, text=text, variable=var, command=cmd or self.on_change).grid(
                    row=row, column=0, sticky="w", pady=1)
                return var

            def spin(row, key, lo, hi, inc=1):
                var = tk.DoubleVar() if isinstance(inc, float) else tk.IntVar()
                self.v[key] = var
                sp = ttk.Spinbox(left, from_=lo, to=hi, increment=inc, width=6, textvariable=var,
                                 command=self.on_change)
                sp.grid(row=row, column=1, sticky="w")
                sp.bind("<Return>", lambda e: self.on_change())
                sp.bind("<FocusOut>", lambda e: self.on_change())

            chk(0, "clock_mod", "Clock Modulation")
            self.v["duty"] = tk.StringVar()
            cb = ttk.Combobox(left, textvariable=self.v["duty"], width=6, state="readonly",
                              values=["%.1f%%" % (i * 12.5) for i in range(8, 0, -1)])
            cb.grid(row=0, column=1, sticky="w")
            cb.bind("<<ComboboxSelected>>", lambda e: self.on_change())
            chk(1, "set_mult", "Set Multiplier")
            spin(1, "ratio", ctl.min_ratio, max(ctl.max_turbo, 50))
            chk(2, "speed_shift", "Speed Shift - EPP")
            spin(2, "epp", 0, 255)
            chk(3, "power_saver", "Power Saver  (C0% <)")
            spin(3, "ps_c0", 5, 95, 5.0)
            chk(4, "disable_turbo", "Disable Turbo")
            chk(5, "bd_prochot", "BD PROCHOT")
            chk(6, "speedstep", "SpeedStep")
            chk(7, "c1e", "C1E")
            chk(8, "more", "More Data", self.on_more)
            chk(9, "log", "Log File", self.on_log)
            chk(10, "stop_data", "Stop Data", self.on_stop_data)
            self.v["more"].set(self.opts["more_data"])
            self.v["log"].set(self.opts["log_enabled"])
            self.v["stop_data"].set(self.opts["stop_data"])

            pf = ttk.LabelFrame(left, text="Profile", padding=4)
            pf.grid(row=11, column=0, columnspan=2, sticky="ew", pady=(8, 0))
            self.prof_var = tk.IntVar(value=self.cfg["active_profile"])
            self.prof_btns = []
            for i in range(4):
                b = ttk.Radiobutton(pf, text="%d  %s" % (i + 1, self.cfg["profiles"][i]["name"]),
                                    value=i, variable=self.prof_var,
                                    command=lambda: self.switch_profile(self.prof_var.get()))
                b.grid(row=i, column=0, sticky="w")
                self.prof_btns.append(b)

            right = ttk.Frame(main)
            right.grid(row=0, column=1, sticky="nsew")
            main.columnconfigure(1, weight=1)
            main.rowconfigure(0, weight=1)
            cols = ("cpu", "core", "fid", "mhz", "c0", "mod", "temp", "max", "vid", "c3", "c6", "c7")
            heads = ("CPU", "Core", "FID", "MHz", "C0%", "Mod", "°C", "Max", "VID", "C3%", "C6%", "C7%")
            self.tree = ttk.Treeview(right, columns=cols, show="headings", height=len(ctl.cpus))
            for c, h in zip(cols, heads):
                self.tree.heading(c, text=h)
                self.tree.column(c, width=58 if c not in ("cpu", "core") else 40, anchor="e")
            self.tree.tag_configure("hot", foreground="#e53935")
            self.tree.grid(row=0, column=0, sticky="nsew")
            right.columnconfigure(0, weight=1)
            right.rowconfigure(0, weight=1)
            self.rows = {c: self.tree.insert("", "end", values=(c,)) for c in ctl.cpus}
            self.on_more(save=False)

            pk = ttk.Frame(right)
            pk.grid(row=1, column=0, sticky="ew", pady=(6, 0))
            self.pkg_var = tk.StringVar(value="…")
            self.info_var = tk.StringVar(value="")
            ttk.Label(pk, textvariable=self.pkg_var, font=("TkFixedFont", 10)).grid(row=0, column=0, columnspan=7, sticky="w")
            ttk.Label(pk, textvariable=self.info_var, font=("TkFixedFont", 9)).grid(row=1, column=0, columnspan=7, sticky="w")
            self.ind = {}
            for i, (k, t) in enumerate((("prochot", "PROCHOT"), ("edp", "EDP OTHER"), ("pl1", "PL1"),
                                        ("pl2", "PL2"), ("ps", "PWR SAVER"), ("alarm", "ALARM"))):
                lab = ttk.Label(pk, text=t, style="Ind.TLabel", width=10)
                lab.grid(row=2, column=i, padx=2, pady=4)
                self.ind[k] = lab

            bf = ttk.Frame(main)
            bf.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
            buttons = [("Save", self.on_save), ("Options", self.dlg_options), ("TS Bench", self.dlg_bench),
                       ("C10", self.dlg_c10), ("TPL", self.dlg_tpl), ("FIVR", self.dlg_fivr),
                       ("Limits", self.dlg_limits), ("Voltage", self.dlg_voltage), ("Reset Max", self.mon.reset_max)]
            for i, (t, f) in enumerate(buttons):
                ttk.Button(bf, text=t, command=f, width=9).grid(row=0, column=i, padx=2)
            self.onoff = tk.Button(bf, width=10, command=self.toggle_on, relief="raised")
            self.onoff.grid(row=0, column=len(buttons), padx=(10, 2))
            ttk.Button(bf, text="Thoát", command=self.on_exit, width=7).grid(row=0, column=len(buttons) + 1, padx=2)
            self.update_onoff()

            self.msg_var = tk.StringVar()
            self.msg_lbl = ttk.Label(main, textvariable=self.msg_var, wraplength=860, justify="left")
            self.msg_lbl.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))

        def apply_theme(self):
            dark = self.opts["dark"]
            bg, fg, field, sel = ("#2b2b2b", "#e6e6e6", "#383838", "#4a6984") if dark else \
                                 ("#dcdad5", "#000000", "#ffffff", "#4a6984")
            st = ttk.Style()
            st.configure(".", background=bg, foreground=fg, fieldbackground=field)
            st.configure("Treeview", background=field, fieldbackground=field, foreground=fg)
            st.configure("Treeview.Heading", background=bg, foreground=fg)
            st.map("Treeview", background=[("selected", sel)])
            st.map("TCheckbutton", background=[("active", bg)])
            st.map("TRadiobutton", background=[("active", bg)])
            st.configure("TCombobox", fieldbackground=field, foreground=fg)
            st.configure("TSpinbox", fieldbackground=field, foreground=fg)
            self.root.configure(bg=bg)
            self.root.option_add("*Background", bg)
            self.root.option_add("*Foreground", fg)
            self.root.option_add("*Listbox.Background", field)

        def update_onoff(self):
            on = self.opts["turned_on"]
            self.onoff.configure(text="Turn Off" if on else "Turn On",
                                 bg="#3c9a3c" if on else "#a33", fg="white", activebackground="#666")

        # ---------------------------------------------------- widgets <-> profile
        def load_widgets(self):
            self._loading = True
            p = self.prof()
            v = self.v
            v["clock_mod"].set(p["clock_mod"]["enabled"])
            v["duty"].set("%.1f%%" % p["clock_mod"]["duty"])
            v["set_mult"].set(p["set_multiplier"]["enabled"])
            v["ratio"].set(p["set_multiplier"]["ratio"])
            v["speed_shift"].set(p["speed_shift"]["enabled"])
            v["epp"].set(p["speed_shift"]["epp"])
            v["power_saver"].set(p["power_saver"]["enabled"])
            v["ps_c0"].set(p["power_saver"]["c0"])
            v["disable_turbo"].set(p["disable_turbo"])
            v["bd_prochot"].set(p["bd_prochot"])
            v["speedstep"].set(p["speedstep"])
            v["c1e"].set(p["c1e"])
            self.prof_var.set(self.cfg["active_profile"])
            self._loading = False

        def widgets_to_profile(self):
            p = self.prof()
            v = self.v
            try:
                p["clock_mod"]["enabled"] = v["clock_mod"].get()
                p["clock_mod"]["duty"] = float(str(v["duty"].get()).rstrip("%") or 100)
                p["set_multiplier"]["enabled"] = v["set_mult"].get()
                p["set_multiplier"]["ratio"] = int(v["ratio"].get())
                p["speed_shift"]["enabled"] = v["speed_shift"].get()
                p["speed_shift"]["epp"] = max(0, min(255, int(v["epp"].get())))
                p["power_saver"]["enabled"] = v["power_saver"].get()
                p["power_saver"]["c0"] = max(1.0, min(99.0, float(v["ps_c0"].get())))
                p["disable_turbo"] = v["disable_turbo"].get()
                p["bd_prochot"] = v["bd_prochot"].get()
                p["speedstep"] = v["speedstep"].get()
                p["c1e"] = v["c1e"].get()
            except (tk.TclError, ValueError):
                self.notice("Giá trị nhập không hợp lệ.", warn=True)
                return False
            return True

        def on_change(self):
            if self._loading:
                return
            if self._pending:
                self.root.after_cancel(self._pending)
            self._pending = self.root.after(250, self._commit_change)

        def _commit_change(self):
            self._pending = None
            if self.widgets_to_profile():
                self.save()
                if self.opts["turned_on"]:
                    self.apply_now(show=True)

        def on_save(self):
            if self.widgets_to_profile():
                self.save()
                if self.opts["turned_on"]:
                    self.apply_now(show=True)
                else:
                    self.notice("Đã lưu. Bấm 'Turn On' để áp dụng lên CPU.")

        def on_more(self, save=True):
            more = self.v["more"].get()
            base = ("cpu", "core", "fid", "mhz", "c0", "mod", "temp", "max")
            self.tree["displaycolumns"] = base + (("vid", "c3", "c6", "c7") if more else ())
            if save:
                self.opts["more_data"] = more
                self.save()

        def on_log(self):
            self.opts["log_enabled"] = self.v["log"].get()
            if not self.opts["log_enabled"] and self.log_fh:
                self.log_fh.close()
                self.log_fh = None
            self.save()

        def on_stop_data(self):
            self.opts["stop_data"] = self.v["stop_data"].get()
            self.mon.prev = None
            self.save()

        def switch_profile(self, i, reason=""):
            cmd = self.opts.get("run_program", "").strip()
            if cmd:
                try:
                    env = dict(os.environ, TSLINUX_PROFILE=str(i + 1),
                               TSLINUX_PROFILE_NAME=self.cfg["profiles"][i]["name"])
                    subprocess.Popen(cmd, shell=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError as e:
                    self.notice("Run Program lỗi: %s" % e, warn=True)
            self.cfg["active_profile"] = i
            self.ps_active = False
            self.load_widgets()
            self.save()
            if self.opts["turned_on"]:
                self.apply_now(show=True)
            self.notice("Profile %d — %s%s" % (i + 1, self.prof()["name"], (" (%s)" % reason) if reason else ""))
            for d in list(self.dialogs.values()):
                if hasattr(d, "reload"):
                    d.reload()

        def toggle_on(self):
            self.opts["turned_on"] = not self.opts["turned_on"]
            self.save()
            self.update_onoff()
            if self.opts["turned_on"]:
                self.snapshot = ctl.snapshot()
                self.apply_now(show=True)
            else:
                self.ps_active = False
                errs = ctl.restore(self.snapshot)
                self.notice("Đã tắt và khôi phục giá trị gốc." + (" Lỗi: " + "; ".join(errs) if errs else ""),
                            warn=bool(errs))

        def _ps_cap(self):
            try:
                if ctl.hwp:
                    ctl.cap_ratio(ctl.min_ratio)
                else:
                    ctl.set_multiplier(ctl.min_ratio)
            except (MSRError, OSError) as e:
                self.notice("Power Saver: %s" % e, warn=True)

        def apply_now(self, show=False):
            p = self.prof()
            fv = fivr_values(p)
            if p["fivr"]["enabled"] and fv != self.confirmed_fivr and self.opts.get("safe_start", True):
                mark_fivr_pending(simulate)
                self.root.after(120000, lambda fv=fv: self._confirm_fivr(fv))
            msgs = apply_profile(ctl, p)
            if self.ps_active:
                self._ps_cap()
            self.last_apply = time.time()
            if show:
                if msgs:
                    self.notice(" | ".join(msgs), warn=True)
                else:
                    self.notice("Đã áp dụng profile %d — %s" % (self.cfg["active_profile"] + 1, p["name"]))
            return msgs

        def _confirm_fivr(self, fv):
            if fivr_values(self.prof()) == fv:
                self.confirmed_fivr = fv
                clear_fivr_pending()

        # ---------------------------------------------------- hotkeys
        def start_hotkeys(self):
            if self.hk:
                self.hk.stop = True
                self.hk = None
            if self.opts["hotkeys_enabled"] and not simulate:
                self.hk = HotkeyListener(self.opts["hotkeys"], self.hk_queue.put)

        def poll_hotkeys(self):
            try:
                while True:
                    name = self.hk_queue.get_nowait()
                    if name.startswith("profile"):
                        self.switch_profile(int(name[-1]) - 1, "hotkey")
                    elif name == "toggle":
                        self.toggle_on()
                    elif name == "show":
                        if self.root.state() in ("iconic", "withdrawn"):
                            self.root.deiconify()
                            self.root.lift()
                        else:
                            self.root.iconify()
            except queue.Empty:
                pass
            if self.hk and self.hk.error:
                self.notice("Hotkey: " + self.hk.error, warn=True)
                self.hk.error = None
            self.root.after(150, self.poll_hotkeys)

        # ---------------------------------------------------- periodic update
        def tick(self):
            try:
                self._tick()
            except Exception as e:
                self.notice("Lỗi cập nhật: %s" % e, warn=True)
            self.root.after(max(250, int(self.opts["interval_ms"])), self.tick)

        def _tick(self):
            o = self.opts
            now = time.time()
            gap = now - self.last_tick
            self.last_tick = now
            if gap > max(10.0, 3 * o["interval_ms"] / 1000.0):
                self.mon.prev = None
                if o["turned_on"]:
                    self.apply_now(show=False)
                    self.notice("Phát hiện resume/sleep (%.0f s) – đã áp dụng lại profile." % gap)

            # automatic profile changes: AC / battery / low battery
            st = self._auto_state()
            if st != self.auto_state:
                self.auto_state = st
                target = pick_profile(self.cfg)
                if target != self.cfg["active_profile"]:
                    self.switch_profile(target, "pin yếu" if st[1] else ("AC" if st[0] else "pin"))
            ac = st[0]
            if ac is False:
                self.battery_since = self.battery_since or now
                if o["dc_turnoff_s"] > 0 and o["turned_on"] and now - self.battery_since >= o["dc_turnoff_s"]:
                    self.toggle_on()
                    self.notice("Đã Turn Off sau %d s dùng pin (Options)." % o["dc_turnoff_s"])
            else:
                self.battery_since = None

            if o["turned_on"] and now - self.last_apply >= max(1, o["reapply_s"]):
                self.apply_now(show=False)

            if o["stop_data"]:
                self.pkg_var.set("Stop Data — đã dừng theo dõi")
                return
            r = self.mon.update()
            if not r:
                return
            p = self.prof()

            # Power Saver: drop to the lowest multiplier while the CPU is mostly idle
            ps = p["power_saver"]
            if o["turned_on"] and ps["enabled"]:
                if r["avg_c0"] < ps["c0"] and not self.ps_active:
                    self.ps_active = True
                    self._ps_cap()
                elif r["avg_c0"] > ps["c0"] + 10 and self.ps_active:
                    self.ps_active = False
                    self.apply_now(show=False)
            elif self.ps_active:
                self.ps_active = False
                if o["turned_on"]:
                    self.apply_now(show=False)

            alarm = o["temp_alarm"]
            u = self.unit()
            for row in r["cpus"]:
                vals = (row["cpu"], row["core"], "%.2f" % row["fid"], "%.0f" % row["mhz"],
                        "%.1f" % row["c0"], "%.1f" % row["mod"], "%.0f" % self.T(row["temp"]),
                        "%.0f" % self.T(row["max"]), "%.4f" % row["vid"],
                        "%.1f" % row["c3"], "%.1f" % row["c6"], "%.1f" % row["c7"])
                self.tree.item(self.rows[row["cpu"]], values=vals, tags=("hot",) if row["temp"] >= alarm else ())
            w = lambda x: "%.1f W" % x if x is not None else "–"
            self.pkg_var.set("PKG %3.0f%s  Pow %s (min %s / max %s)  Cores %s  GPU %s  DRAM %s  VID %.4f V"
                             % (self.T(r["pkg_temp"]), u, w(r["w_pkg"]), w(r["pmin"]), w(r["pmax"]),
                                w(r["w_pp0"]), w(r["w_pp1"]), w(r["w_dram"]), r["vid"]))
            bi = battery_info()
            bat = ""
            if bi:
                bat = "Pin %s%% %s %s" % (bi["percent"] if bi["percent"] is not None else "?",
                                          w(bi["watts"]) if bi["watts"] else "", bi["status"])
            info = ["BCLK %.2f" % r["bclk"], "FID %.2f" % r["avg_fid"], "C0 %.1f%%" % r["avg_c0"],
                    self.sys.ddr or "", "Up %s" % uptime_str(), self.sys.gpu_text(),
                    ("AC" if ac else bat) if ac is not None else ""]
            self.info_var.set("   ".join(x for x in info if x))

            gt = self.sys.gpu_temp()
            fl = dict(r["flags"])
            fl["ps"] = self.ps_active
            cpu_alarm = r["pkg_temp"] >= alarm
            gpu_alarm = o["gpu_monitor"] and gt is not None and gt >= o["gpu_alarm"]
            fl["alarm"] = cpu_alarm or gpu_alarm
            for k, lab in self.ind.items():
                lab.configure(background="#e53935" if fl.get(k) else ("#555" if o["dark"] else "#d8d8d8"),
                              foreground="white" if fl.get(k) else ("#ccc" if o["dark"] else "#444"))
            if fl["alarm"] and not self.alarm_active:
                self.alarm_active = True
                what = ("CPU %.0f%s" % (self.T(r["pkg_temp"]), u)) if cpu_alarm else ("GPU %.0f°C" % gt)
                self.notice("CẢNH BÁO nhiệt độ: %s" % what, warn=True)
                ap = o.get("alarm_profile", -1)
                if ap >= 0 and ap != self.cfg["active_profile"]:
                    self.switch_profile(ap, "alarm")
            elif not fl["alarm"] and r["pkg_temp"] < alarm - 5 and (gt is None or gt < o["gpu_alarm"] - 5):
                self.alarm_active = False

            if o["title_info"]:
                self.root.title("%.0f%s  %.2f GHz  %s  —  %s" % (
                    self.T(r["pkg_temp"]), u, r["avg_fid"] / 10.0, w(r["w_pkg"]), APP))
            if o["log_enabled"]:
                self.write_log(r, bi, gt)
            if self.bench_stats is not None:
                bs = self.bench_stats
                bs["n"] += 1
                bs["fid"] += r["avg_fid"]
                bs["max_t"] = max(bs["max_t"], r["pkg_temp"])
                bs["w"] = max(bs["w"], r["w_pkg"] or 0)
            for d in list(self.dialogs.values()):
                if hasattr(d, "refresh"):
                    try:
                        d.refresh(r)
                    except tk.TclError:
                        pass

        def write_log(self, r, bi, gt):
            try:
                if not self.log_fh:
                    path = self.opts["log_path"]
                    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                    new = not os.path.exists(path)
                    self.log_fh = open(path, "a", buffering=1)
                    if new:
                        self.log_fh.write("time,profile,fid,c0,mod,pkg_temp,vid,pkg_w,pp0_w,gpu_w,"
                                          "gpu_temp,battery_pct,battery_w,flags\n")
                fl = "+".join(k for k, v in r["flags"].items() if v)
                self.log_fh.write("%s,%d,%.2f,%.1f,%.1f,%d,%.4f,%.2f,%.2f,%.2f,%s,%s,%s,%s\n" % (
                    datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), self.cfg["active_profile"] + 1,
                    r["avg_fid"], r["avg_c0"], r["cpus"][0]["mod"], r["pkg_temp"], r["vid"],
                    r["w_pkg"] or 0, r["w_pp0"] or 0, r["w_pp1"] or 0, "" if gt is None else "%.0f" % gt,
                    "" if not bi or bi["percent"] is None else bi["percent"],
                    "" if not bi or not bi["watts"] else "%.2f" % bi["watts"], fl))
            except OSError as e:
                self.opts["log_enabled"] = False
                self.v["log"].set(False)
                self.notice("Không ghi được log: %s" % e, warn=True)

        def on_close_button(self):
            if self.opts["minimize_on_close"]:
                self.root.iconify()
            else:
                self.on_exit()

        def on_exit(self):
            if self.hk:
                self.hk.stop = True
            if self.log_fh:
                self.log_fh.close()
            self.save()
            self.root.destroy()

        # ---------------------------------------------------- dialogs
        def _dialog(self, key, title):
            d = self.dialogs.get(key)
            if d is not None and d.winfo_exists():
                d.lift()
                return None
            d = tk.Toplevel(self.root)
            d.title(title)
            d.transient(self.root)
            d.resizable(False, False)
            d.configure(bg="#2b2b2b" if self.opts["dark"] else "#dcdad5")

            def close():
                self.dialogs.pop(key, None)
                d.destroy()
            d.protocol("WM_DELETE_WINDOW", close)
            d.close = close
            self.dialogs[key] = d
            return d

        # ---- FIVR
        def dlg_fivr(self):
            d = self._dialog("fivr", "FIVR Control")
            if d is None:
                return
            app = self
            fr = ttk.Frame(d, padding=8)
            fr.grid()
            v = {"enabled": tk.BooleanVar(), "link": tk.BooleanVar()}
            ttk.Checkbutton(fr, text="Turbo FIVR Control — bật điều khiển điện áp cho profile này",
                            variable=v["enabled"]).grid(row=0, column=0, columnspan=7, sticky="w")
            for j, t in enumerate(("Plane", "Unlock", "Offset Voltage (mV)", "", "Chế độ", "Target (V)", "Đang chạy")):
                ttk.Label(fr, text=t).grid(row=1, column=j, padx=3)
            hw_lbl = {}
            for i, (key, plane, name) in enumerate(PLANES):
                v[key + "_apply"] = tk.BooleanVar()
                v[key + "_mv"] = tk.IntVar()
                v[key + "_mode"] = tk.StringVar()
                v[key + "_tgt"] = tk.DoubleVar()
                ttk.Label(fr, text=name).grid(row=2 + i, column=0, sticky="w")
                ttk.Checkbutton(fr, variable=v[key + "_apply"]).grid(row=2 + i, column=1)
                lo = -250 if key in ("core", "cache", "gpu") else -150
                tk.Scale(fr, from_=lo, to=100, orient="horizontal", length=220, showvalue=False,
                         variable=v[key + "_mv"], resolution=1, highlightthickness=0).grid(row=2 + i, column=2)
                ttk.Spinbox(fr, from_=-500, to=200, width=5, textvariable=v[key + "_mv"]).grid(row=2 + i, column=3)
                ttk.Combobox(fr, textvariable=v[key + "_mode"], values=["Adaptive", "Static"], width=8,
                             state="readonly").grid(row=2 + i, column=4, padx=3)
                ttk.Spinbox(fr, from_=0, to=1.6, increment=0.005, width=6, format="%.3f",
                            textvariable=v[key + "_tgt"]).grid(row=2 + i, column=5)
                hw_lbl[key] = ttk.Label(fr, text="—", width=24)
                hw_lbl[key].grid(row=2 + i, column=6, padx=3)
            ttk.Checkbutton(fr, text="Link Core & Cache (từ Skylake 2 plane này dùng chung)",
                            variable=v["link"]).grid(row=8, column=0, columnspan=7, sticky="w")
            ttk.Label(fr, foreground="#888", wraplength=700, justify="left",
                      text="Adaptive + Target 0 = điện áp gốc + offset (cách undervolt thông thường). Adaptive + Target > 0 "
                           "= 'Extra Turbo Voltage'. Static = khóa cứng điện áp ở Target (chỉ CPU mở khóa mới nhận). "
                           "Trên 8750H thường chỉ dùng Offset.").grid(row=9, column=0, columnspan=7, sticky="w")

            mid = ttk.Frame(fr)
            mid.grid(row=10, column=0, columnspan=7, sticky="ew", pady=6)
            tr = ttk.LabelFrame(mid, text="Turbo Ratio Limits", padding=4)
            tr.grid(row=0, column=0, sticky="nw")
            v["tr_en"] = tk.BooleanVar()
            ttk.Checkbutton(tr, text="Enable" + ("" if ctl.turbo_ratio_writable else " (CPU báo không cho ghi)"),
                            variable=v["tr_en"]).grid(row=0, column=0, columnspan=4, sticky="w")
            for i in range(8):
                v["tr%d" % i] = tk.IntVar()
                ttk.Label(tr, text="%d Core" % (i + 1)).grid(row=1 + i // 4, column=(i % 4) * 2, sticky="e")
                ttk.Spinbox(tr, from_=8, to=60, width=4, textvariable=v["tr%d" % i]).grid(
                    row=1 + i // 4, column=(i % 4) * 2 + 1, padx=(2, 8))
            cr = ttk.LabelFrame(mid, text="Cache Ratio (ring)", padding=4)
            cr.grid(row=0, column=1, sticky="nw", padx=8)
            v["cr_en"] = tk.BooleanVar()
            v["cr_min"] = tk.IntVar()
            v["cr_max"] = tk.IntVar()
            ttk.Checkbutton(cr, text="Enable", variable=v["cr_en"]).grid(row=0, column=0, columnspan=2, sticky="w")
            ttk.Label(cr, text="Min").grid(row=1, column=0)
            ttk.Spinbox(cr, from_=4, to=60, width=4, textvariable=v["cr_min"]).grid(row=1, column=1)
            ttk.Label(cr, text="Max").grid(row=2, column=0)
            ttk.Spinbox(cr, from_=4, to=60, width=4, textvariable=v["cr_max"]).grid(row=2, column=1)
            sf = ttk.LabelFrame(mid, text="Speed Shift Min / Max", padding=4)
            sf.grid(row=0, column=2, sticky="nw")
            caps = ctl.hwp_caps()
            v["ss_min"] = tk.IntVar()
            v["ss_max"] = tk.IntVar()
            ttk.Label(sf, text="Min").grid(row=0, column=0)
            ttk.Spinbox(sf, from_=1, to=60, width=4, textvariable=v["ss_min"]).grid(row=0, column=1)
            ttk.Label(sf, text="Max").grid(row=1, column=0)
            ttk.Spinbox(sf, from_=1, to=60, width=4, textvariable=v["ss_max"]).grid(row=1, column=1)
            ttk.Label(sf, text="HWP %s\n%d / %d / %d / %d" % ("bật" if ctl.hwp else "TẮT", caps["lowest"],
                      caps["efficient"], caps["guaranteed"], caps["highest"]), foreground="#888").grid(row=2, column=0, columnspan=2)

            status = tk.StringVar()
            ttk.Label(fr, textvariable=status, wraplength=700, foreground="#e53935").grid(
                row=11, column=0, columnspan=7, sticky="w", pady=4)
            ttk.Label(fr, wraplength=700, foreground="#888",
                      text="Hạ từng bước 10–20 mV rồi chạy TS Bench. Safe Start: nếu máy treo, lần boot sau sẽ tự bỏ "
                           "qua FIVR. Thêm 'tslinux.noapply' vào kernel cmdline để tắt hẳn khi boot.").grid(
                row=12, column=0, columnspan=7, sticky="w")

            def reload():
                p = app.prof()
                f = p["fivr"]
                v["enabled"].set(f["enabled"])
                v["link"].set(f["link_core_cache"])
                for key, _, _ in PLANES:
                    pl = f["planes"][key]
                    v[key + "_apply"].set(pl["apply"])
                    v[key + "_mv"].set(int(round(pl["mv"])))
                    v[key + "_mode"].set("Static" if pl.get("static") else "Adaptive")
                    v[key + "_tgt"].set(pl.get("target_v", 0.0))
                v["tr_en"].set(p["turbo_ratio"]["enabled"])
                for i in range(8):
                    v["tr%d" % i].set(p["turbo_ratio"]["ratios"][i])
                v["cr_en"].set(p["cache_ratio"]["enabled"])
                v["cr_min"].set(p["cache_ratio"]["min"])
                v["cr_max"].set(p["cache_ratio"]["max"])
                v["ss_min"].set(p["speed_shift"]["min"])
                v["ss_max"].set(p["speed_shift"]["max"])
                d.title("FIVR Control — Profile %d" % (app.cfg["active_profile"] + 1))
                read_hw()

            def read_hw():
                for key, plane, _ in PLANES:
                    try:
                        vf = ctl.read_vf(plane)
                        txt = "%+.1f mV %s" % (vf["offset_mv"], "Static" if vf["static"] else "Adapt")
                        if vf["target_v"]:
                            txt += " %.3fV" % vf["target_v"]
                        hw_lbl[key].configure(text=txt)
                    except MSRError:
                        hw_lbl[key].configure(text="lỗi")

            def collect():
                p = app.prof()
                f = p["fivr"]
                f["enabled"] = v["enabled"].get()
                f["link_core_cache"] = v["link"].get()
                for key, _, _ in PLANES:
                    f["planes"][key].update(apply=v[key + "_apply"].get(), mv=int(v[key + "_mv"].get()),
                                            static=v[key + "_mode"].get() == "Static",
                                            target_v=round(float(v[key + "_tgt"].get()), 3))
                if f["link_core_cache"]:
                    f["planes"]["cache"].update(f["planes"]["core"])
                p["turbo_ratio"]["enabled"] = v["tr_en"].get()
                p["turbo_ratio"]["ratios"] = [int(v["tr%d" % i].get()) for i in range(8)]
                p["cache_ratio"].update(enabled=v["cr_en"].get(), min=int(v["cr_min"].get()),
                                        max=int(v["cr_max"].get()))
                p["speed_shift"]["min"] = int(v["ss_min"].get())
                p["speed_shift"]["max"] = int(v["ss_max"].get())

            def apply():
                try:
                    collect()
                except (tk.TclError, ValueError):
                    status.set("Giá trị không hợp lệ.")
                    return
                f = app.prof()["fivr"]
                core = f["planes"]["core"]["mv"]
                if f["enabled"] and core < -150 and not messagebox.askyesno(
                        APP, "Offset core %d mV khá sâu, dễ gây treo máy. Tiếp tục?" % core, parent=d):
                    return
                if f["enabled"] and any(f["planes"][k]["apply"] and f["planes"][k]["static"] for k, _, _ in PLANES):
                    if not messagebox.askyesno(APP, "Chế độ Static khóa cứng điện áp. Đặt sai có thể làm máy không "
                                               "khởi động/hỏng CPU. Người dùng tự chịu rủi ro. Tiếp tục?", parent=d):
                        return
                app.save()
                reload()
                if not app.opts["turned_on"]:
                    status.set("Đã lưu. Bấm 'Turn On' ở cửa sổ chính để áp dụng.")
                    return
                msgs = app.apply_now(show=True)
                read_hw()
                status.set(" | ".join(msgs) if msgs else "Đã áp dụng.")

            def zero():
                for key, _, _ in PLANES:
                    v[key + "_mv"].set(0)
                    v[key + "_mode"].set("Adaptive")
                    v[key + "_tgt"].set(0.0)

            bf = ttk.Frame(fr)
            bf.grid(row=13, column=0, columnspan=7, pady=(8, 0))
            ttk.Button(bf, text="Apply", command=apply).grid(row=0, column=0, padx=3)
            ttk.Button(bf, text="Đọc phần cứng", command=read_hw).grid(row=0, column=1, padx=3)
            ttk.Button(bf, text="Zero Offset", command=zero).grid(row=0, column=2, padx=3)
            ttk.Button(bf, text="Đóng", command=d.close).grid(row=0, column=3, padx=3)
            d.reload = reload
            reload()

        # ---- TPL
        def dlg_tpl(self):
            d = self._dialog("tpl", "Turbo Power Limits")
            if d is None:
                return
            app = self
            fr = ttk.Frame(d, padding=8)
            fr.grid()
            bools = ("enabled", "pl1_en", "pl1_clamp", "pl2_en", "pl2_clamp", "lock", "mmio_sync", "mmio_lock",
                     "pp0_enabled", "pp0_lock", "current_enabled", "ctdp_enabled")
            v = {k: tk.BooleanVar() for k in bools + ("tcc_en",)}
            for k in ("pl1", "pl2", "pp0", "current"):
                v[k] = tk.DoubleVar()
            for k in ("tw1", "pp0_tw", "ctdp", "gov", "ppd"):
                v[k] = tk.StringVar()
            v["tcc"] = tk.IntVar()
            tws = [("%g" % x) for x in ctl.tw_choices()]
            row = 0
            ttk.Checkbutton(fr, text="Áp dụng Power Limits cho profile này", variable=v["enabled"]).grid(
                row=row, column=0, columnspan=5, sticky="w")
            row += 1
            hw = tk.StringVar()
            ttk.Label(fr, textvariable=hw, foreground="#888").grid(row=row, column=0, columnspan=5, sticky="w")
            row += 1
            ttk.Label(fr, text="Long Power PL1 (W)").grid(row=row, column=0, sticky="w")
            ttk.Spinbox(fr, from_=1, to=200, width=7, textvariable=v["pl1"]).grid(row=row, column=1)
            ttk.Checkbutton(fr, text="Enable", variable=v["pl1_en"]).grid(row=row, column=2)
            ttk.Checkbutton(fr, text="Clamp", variable=v["pl1_clamp"]).grid(row=row, column=3)
            row += 1
            ttk.Label(fr, text="Turbo Time Limit (s)").grid(row=row, column=0, sticky="w")
            ttk.Combobox(fr, textvariable=v["tw1"], width=8, values=tws).grid(row=row, column=1)
            row += 1
            ttk.Label(fr, text="Short Power PL2 (W)").grid(row=row, column=0, sticky="w")
            ttk.Spinbox(fr, from_=1, to=250, width=7, textvariable=v["pl2"]).grid(row=row, column=1)
            ttk.Checkbutton(fr, text="Enable", variable=v["pl2_en"]).grid(row=row, column=2)
            ttk.Checkbutton(fr, text="Clamp", variable=v["pl2_clamp"]).grid(row=row, column=3)
            row += 1
            ttk.Checkbutton(fr, text="Lock MSR (khóa tới khi khởi động lại!)", variable=v["lock"]).grid(
                row=row, column=0, columnspan=3, sticky="w")
            row += 1
            ttk.Checkbutton(fr, text="Sync MMIO (MCHBAR)", variable=v["mmio_sync"]).grid(row=row, column=0, sticky="w")
            ttk.Checkbutton(fr, text="Lock MMIO", variable=v["mmio_lock"]).grid(row=row, column=1, sticky="w")
            mmio = tk.StringVar()
            ttk.Label(fr, textvariable=mmio, foreground="#888").grid(row=row, column=2, columnspan=3, sticky="w")
            row += 1
            ttk.Separator(fr).grid(row=row, column=0, columnspan=5, sticky="ew", pady=6)
            row += 1
            ttk.Checkbutton(fr, text="PP0 Power Limit (W)", variable=v["pp0_enabled"]).grid(row=row, column=0, sticky="w")
            ttk.Spinbox(fr, from_=0, to=200, width=7, textvariable=v["pp0"]).grid(row=row, column=1)
            ttk.Label(fr, text="Time (s)").grid(row=row, column=2)
            ttk.Combobox(fr, textvariable=v["pp0_tw"], width=7, values=tws).grid(row=row, column=3)
            ttk.Checkbutton(fr, text="Lock", variable=v["pp0_lock"]).grid(row=row, column=4)
            row += 1
            ttk.Checkbutton(fr, text="PP0 Current Limit / PL4 (A)", variable=v["current_enabled"]).grid(
                row=row, column=0, sticky="w")
            ttk.Spinbox(fr, from_=10, to=255, width=7, textvariable=v["current"]).grid(row=row, column=1)
            row += 1
            ttk.Checkbutton(fr, text="PROCHOT Offset / TCC (°C)", variable=v["tcc_en"]).grid(row=row, column=0, sticky="w")
            ttk.Spinbox(fr, from_=0, to=63, width=7, textvariable=v["tcc"]).grid(row=row, column=1)
            tcc_lbl = ttk.Label(fr, text="")
            tcc_lbl.grid(row=row, column=2, columnspan=3, sticky="w")
            row += 1
            ct = _try(ctl.read_ctdp, None)
            lv = ["%d: %.0f W ×%d" % (l["level"], l["watts"], l["ratio"]) for l in (ct["levels"] if ct else [])]
            ttk.Checkbutton(fr, text="TDP Level (Config TDP)", variable=v["ctdp_enabled"]).grid(row=row, column=0, sticky="w")
            ttk.Combobox(fr, textvariable=v["ctdp"], values=lv, width=14, state="readonly").grid(row=row, column=1, columnspan=2, sticky="w")
            ttk.Label(fr, text=("(BIOS khóa)" if ct and ct["locked"] else "") + ("" if len(lv) > 1 else " CPU chỉ có 1 mức"),
                      foreground="#888").grid(row=row, column=3, columnspan=2, sticky="w")
            row += 1
            ttk.Separator(fr).grid(row=row, column=0, columnspan=5, sticky="ew", pady=6)
            row += 1
            ttk.Label(fr, text="Power plan (Linux) cho profile này:").grid(row=row, column=0, columnspan=3, sticky="w")
            row += 1
            ttk.Label(fr, text="CPU governor").grid(row=row, column=0, sticky="w")
            ttk.Combobox(fr, textvariable=v["gov"], values=["(giữ nguyên)"] + ctl.governors(), width=14,
                         state="readonly").grid(row=row, column=1, columnspan=2, sticky="w")
            row += 1
            ttk.Label(fr, text="Power profile (ppd)").grid(row=row, column=0, sticky="w")
            ttk.Combobox(fr, textvariable=v["ppd"], values=["(giữ nguyên)", "performance", "balanced", "power-saver"],
                         width=14, state="readonly").grid(row=row, column=1, columnspan=2, sticky="w")
            row += 1
            status = tk.StringVar()
            ttk.Label(fr, textvariable=status, wraplength=520, foreground="#e53935").grid(
                row=row, column=0, columnspan=5, sticky="w", pady=4)
            row += 1

            def read_hw():
                try:
                    pl = ctl.read_pl()
                    hw.set("MSR 0x610: PL1 %.1f W / %.2f s, PL2 %.1f W %s   |   TDP %.0f W" % (
                        pl["pl1"], pl["tw1"], pl["pl2"], "— ĐÃ KHÓA" if pl["lock"] else "", ctl.tdp))
                except MSRError as e:
                    hw.set(str(e))
                try:
                    m = ctl.read_mmio_pl()
                    mmio.set("MMIO: PL1 %.0f / PL2 %.0f W%s" % (m["pl1"], m["pl2"], " (khóa)" if m["lock"] else ""))
                except Exception:
                    mmio.set("không đọc được MMIO")

            def reload():
                p = app.prof()
                t = p["tpl"]
                for k in bools:
                    v[k].set(t[k])
                for k in ("pl1", "pl2", "pp0", "current"):
                    v[k].set(t[k])
                v["tw1"].set("%g" % t["tw1"])
                v["pp0_tw"].set("%g" % t["pp0_tw"])
                v["tcc_en"].set(p["tcc"]["enabled"])
                v["tcc"].set(p["tcc"]["offset"])
                match = [x for x in lv if x.startswith("%d:" % t["ctdp_level"])]
                v["ctdp"].set(match[0] if match else "")
                v["gov"].set(p["power_plan"]["governor"] or "(giữ nguyên)")
                v["ppd"].set(p["power_plan"]["ppd"] or "(giữ nguyên)")
                tcc_lbl.configure(text="→ throttle ở %d°C%s%s" % (
                    ctl.tjmax - p["tcc"]["offset"], "" if ctl.tcc_writable else " (CPU không cho ghi)",
                    " (đã khóa)" if _try(ctl.tcc_locked, False) else ""))
                d.title("Turbo Power Limits — Profile %d" % (app.cfg["active_profile"] + 1))
                read_hw()

            def apply():
                p = app.prof()
                t = p["tpl"]
                try:
                    for k in bools:
                        t[k] = v[k].get()
                    for k in ("pl1", "pl2", "pp0", "current"):
                        t[k] = float(v[k].get())
                    t["tw1"] = float(v["tw1"].get())
                    t["pp0_tw"] = float(v["pp0_tw"].get())
                    if v["ctdp"].get():
                        t["ctdp_level"] = int(v["ctdp"].get().split(":")[0])
                    p["tcc"]["enabled"] = v["tcc_en"].get()
                    p["tcc"]["offset"] = max(0, min(63, int(v["tcc"].get())))
                    g, q = v["gov"].get(), v["ppd"].get()
                    p["power_plan"]["governor"] = "" if g.startswith("(") else g
                    p["power_plan"]["ppd"] = "" if q.startswith("(") else q
                except (tk.TclError, ValueError):
                    status.set("Giá trị không hợp lệ.")
                    return
                if t["enabled"] and (t["lock"] or t["mmio_lock"] or (t["pp0_enabled"] and t["pp0_lock"])):
                    if not messagebox.askyesno(APP, "Lock sẽ khóa giới hạn tới lần khởi động lại. Tiếp tục?", parent=d):
                        for k in ("lock", "mmio_lock", "pp0_lock"):
                            t[k] = False
                app.save()
                if app.opts["turned_on"]:
                    msgs = app.apply_now(show=True)
                    status.set(" | ".join(msgs) if msgs else "Đã áp dụng.")
                else:
                    status.set("Đã lưu. Bấm 'Turn On' để áp dụng.")
                reload()

            bf = ttk.Frame(fr)
            bf.grid(row=row, column=0, columnspan=5, pady=(8, 0))
            ttk.Button(bf, text="Apply", command=apply).grid(row=0, column=0, padx=3)
            ttk.Button(bf, text="Đọc phần cứng", command=read_hw).grid(row=0, column=1, padx=3)
            ttk.Button(bf, text="Đóng", command=d.close).grid(row=0, column=2, padx=3)
            d.reload = reload
            reload()

        # ---- Limits
        def dlg_limits(self):
            d = self._dialog("limits", "Limit Reasons")
            if d is None:
                return
            fr = ttk.Frame(d, padding=8)
            fr.grid()
            cells = {}
            for j, t in enumerate(("CORE", "GPU", "RING")):
                ttk.Label(fr, text=t, font=("TkDefaultFont", 9, "bold")).grid(row=0, column=j + 1, padx=6)
            for i, (bit, name) in enumerate(LIMIT_BITS):
                ttk.Label(fr, text=name).grid(row=i + 1, column=0, sticky="w")
                for j, k in enumerate(("core", "gpu", "ring")):
                    lab = tk.Label(fr, text="  ", width=6, relief="groove", bg="#d8d8d8")
                    lab.grid(row=i + 1, column=j + 1, padx=4, pady=1)
                    cells[(k, bit)] = lab
            ttk.Label(fr, text="Đỏ = đang giới hạn,  Vàng = đã xảy ra (log)").grid(
                row=20, column=0, columnspan=4, sticky="w", pady=(6, 0))
            bf = ttk.Frame(fr)
            bf.grid(row=21, column=0, columnspan=4, pady=6)
            ttk.Button(bf, text="Xóa log", command=ctl.clear_limit_logs).grid(row=0, column=0, padx=3)
            ttk.Button(bf, text="Đóng", command=d.close).grid(row=0, column=1, padx=3)

            def refresh(r):
                lim = r["limits"]
                for (k, bit), lab in cells.items():
                    val = lim.get(k, 0)
                    lab.configure(bg="#e53935" if val >> bit & 1 else ("#fdd835" if val >> (bit + 16) & 1 else "#d8d8d8"))
            d.refresh = refresh
            if self.mon.last:
                refresh(self.mon.last)

        # ---- Voltage
        def dlg_voltage(self):
            d = self._dialog("voltage", "Voltage")
            if d is None:
                return
            app = self
            dark = self.opts["dark"]
            fr = ttk.Frame(d, padding=8)
            fr.grid()
            ttk.Label(fr, text="CPU Core VID (điện áp thực CPU báo, MSR 0x198)",
                      font=("TkDefaultFont", 9, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
            cols = ("core", "cpus", "vid", "vmin", "vmax", "fid")
            tv = ttk.Treeview(fr, columns=cols, show="headings", height=len(set(ctl.core_of.values())) + 1)
            for c, h, w in zip(cols, ("Core", "Luồng", "VID (V)", "Min", "Max", "FID"), (50, 70, 80, 80, 80, 60)):
                tv.heading(c, text=h)
                tv.column(c, width=w, anchor="e")
            tv.grid(row=1, column=0, columnspan=2, sticky="ew")
            cores = {}
            for c in ctl.cpus:
                cores.setdefault(ctl.core_of.get(c, c), []).append(c)
            items = {k: tv.insert("", "end") for k in sorted(cores)}
            items["pkg"] = tv.insert("", "end")

            ttk.Label(fr, text="FIVR (giá trị CPU đang dùng)", font=("TkDefaultFont", 9, "bold")).grid(
                row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))
            pv = ttk.Treeview(fr, columns=("plane", "off", "mode", "tgt", "prof"), show="headings", height=len(PLANES))
            for c, h, w in zip(("plane", "off", "mode", "tgt", "prof"),
                               ("Plane", "Offset", "Chế độ", "Target", "Profile đặt"), (110, 90, 80, 70, 100)):
                pv.heading(c, text=h)
                pv.column(c, width=w, anchor="e" if c != "plane" else "w")
            pv.grid(row=3, column=0, columnspan=2, sticky="ew")
            prow = {key: pv.insert("", "end") for key, _, _ in PLANES}

            bat = tk.StringVar()
            ttk.Label(fr, textvariable=bat).grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))
            ttk.Label(fr, text="VID max (xanh) và FID trung bình (cam) theo thời gian",
                      font=("TkDefaultFont", 9, "bold")).grid(row=5, column=0, columnspan=2, sticky="w", pady=(8, 0))
            W, H = 470, 150
            cv = tk.Canvas(fr, width=W, height=H, bg="#1e1e1e" if dark else "white", highlightthickness=1,
                           highlightbackground="#888")
            cv.grid(row=6, column=0, columnspan=2)
            bf = ttk.Frame(fr)
            bf.grid(row=7, column=0, columnspan=2, pady=6)
            ttk.Button(bf, text="Reset Min/Max", command=self.mon.reset_max).grid(row=0, column=0, padx=3)
            ttk.Button(bf, text="Đóng", command=d.close).grid(row=0, column=1, padx=3)
            state = {"n": 0}

            def read_planes():
                prof = app.prof()["fivr"]
                for key, plane, _ in PLANES:
                    pp = prof["planes"][key]
                    want = ("%+d mV" % pp["mv"]) if (prof["enabled"] and pp["apply"]) else "—"
                    try:
                        vf = ctl.read_vf(plane)
                        pv.item(prow[key], values=(dict((k, n) for k, _, n in PLANES)[key], "%+.1f mV" % vf["offset_mv"],
                                                   "Static" if vf["static"] else "Adaptive",
                                                   "%.3f V" % vf["target_v"] if vf["target_v"] else "—", want))
                    except MSRError:
                        pv.item(prow[key], values=(key, "lỗi", "", "", want))

            def draw():
                cv.delete("all")
                hist = app.mon.vhist[-(W // 2):]
                grid = "#444" if dark else "#ddd"
                for i in range(1, 4):
                    cv.create_line(0, H * i / 4, W, H * i / 4, fill=grid)
                if len(hist) < 2:
                    return
                vs = [h[0] for h in hist]
                lo, hi = min(vs), max(vs)
                pad = max(0.02, (hi - lo) * 0.15)
                lo, hi = lo - pad, hi + pad
                fmax = max(1.0, max(h[1] for h in hist) * 1.1)
                step = W / float(len(hist) - 1)
                vpts, fpts = [], []
                for i, (v, f) in enumerate(hist):
                    x = i * step
                    vpts += [x, H - (v - lo) / (hi - lo) * H]
                    fpts += [x, H - f / fmax * H]
                cv.create_line(*fpts, fill="#f39c12", width=1)
                cv.create_line(*vpts, fill="#2e86de", width=2)
                tc = "#ddd" if dark else "#333"
                cv.create_text(4, 4, anchor="nw", text="%.3f V" % hi, fill=tc, font=("TkFixedFont", 8))
                cv.create_text(4, H - 4, anchor="sw", text="%.3f V" % lo, fill=tc, font=("TkFixedFont", 8))
                cv.create_text(W - 4, 4, anchor="ne", text="VID %.4f V  FID %.1f" % hist[-1], fill=tc,
                               font=("TkFixedFont", 8))

            def refresh(r):
                by_cpu = {row["cpu"]: row for row in r["cpus"]}
                for core, cl in sorted(cores.items()):
                    rows = [by_cpu[c] for c in cl if c in by_cpu]
                    if not rows:
                        continue
                    tv.item(items[core], values=(core, ",".join(map(str, cl)), "%.4f" % max(x["vid"] for x in rows),
                                                 "%.4f" % min(x["vmin"] for x in rows),
                                                 "%.4f" % max(x["vmax"] for x in rows),
                                                 "%.2f" % max(x["fid"] for x in rows)))
                allr = r["cpus"]
                tv.item(items["pkg"], values=("PKG", "", "%.4f" % r["vid"], "%.4f" % min(x["vmin"] for x in allr),
                                              "%.4f" % max(x["vmax"] for x in allr), "%.2f" % r["avg_fid"]))
                bi = battery_info()
                bat.set("Pin: %.3f V  %s" % (bi["volts"], bi["status"]) if bi and bi.get("volts") else
                        "Pin: không có thông tin điện áp")
                if state["n"] % 3 == 0:
                    read_planes()
                state["n"] += 1
                draw()
            d.refresh = refresh
            d.reload = read_planes
            read_planes()
            if self.mon.last:
                refresh(self.mon.last)

        # ---- C10 (C-states)
        def dlg_c10(self):
            d = self._dialog("c10", "C-States")
            if d is None:
                return
            app = self
            fr = ttk.Frame(d, padding=8)
            fr.grid()
            labs = {}
            ttk.Label(fr, text="Package C States", font=("TkDefaultFont", 9, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
            for i, (name, _) in enumerate(PKG_CSTATES):
                ttk.Label(fr, text=name).grid(row=i + 1, column=0, sticky="w")
                labs[name] = ttk.Label(fr, text="—", width=9, anchor="e")
                labs[name].grid(row=i + 1, column=1)
            ttk.Label(fr, text="Core C States (TB)", font=("TkDefaultFont", 9, "bold")).grid(row=0, column=2, columnspan=2, padx=(20, 0), sticky="w")
            for i, k in enumerate(("c3", "c6", "c7")):
                ttk.Label(fr, text=k.upper()).grid(row=i + 1, column=2, padx=(20, 0), sticky="w")
                labs[k] = ttk.Label(fr, text="—", width=9, anchor="e")
                labs[k].grid(row=i + 1, column=3)
            lim, locked = ctl.read_cst_limit()
            p = self.prof()
            cs_en = tk.BooleanVar(value=p["cstates"]["enabled"])
            cv = tk.StringVar(value=CST_LIMITS[p["cstates"]["limit"]] if p["cstates"]["limit"] < len(CST_LIMITS) else "C10")
            ttk.Separator(fr).grid(row=9, column=0, columnspan=4, sticky="ew", pady=6)
            ttk.Checkbutton(fr, text="Package C State limit (lưu vào profile)", variable=cs_en).grid(
                row=10, column=0, columnspan=3, sticky="w")
            ttk.Combobox(fr, textvariable=cv, values=CST_LIMITS, width=8,
                         state="disabled" if locked else "readonly").grid(row=10, column=3)
            st = tk.StringVar(value=("Package C State - Locked (BIOS)" if locked else "Hiện tại: %s" %
                                     (CST_LIMITS[lim] if lim < len(CST_LIMITS) else lim)))
            ttk.Label(fr, textvariable=st, foreground="#888").grid(row=11, column=0, columnspan=4, sticky="w")
            dem = ctl.read_demotion()
            dv = {}
            ttk.Label(fr, text="Demotion / Undemotion (áp dụng ngay)").grid(row=12, column=0, columnspan=4, sticky="w", pady=(6, 0))
            for i, (bit, name) in enumerate(ctl.DEMOTION_BITS):
                dv[bit] = tk.BooleanVar(value=dem.get(bit, False))

                def tog(bit=bit):
                    try:
                        ctl.write_demotion(bit, dv[bit].get())
                    except MSRError as e:
                        st.set(str(e))
                        dv[bit].set(not dv[bit].get())
                ttk.Checkbutton(fr, text=name, variable=dv[bit], command=tog,
                                state="disabled" if locked else "normal").grid(row=13 + i // 2, column=(i % 2) * 2,
                                                                               columnspan=2, sticky="w")

            def save():
                q = app.prof()
                q["cstates"]["enabled"] = cs_en.get()
                q["cstates"]["limit"] = CST_LIMITS.index(cv.get())
                app.save()
                if app.opts["turned_on"]:
                    msgs = app.apply_now(show=True)
                    st.set(" | ".join(msgs) if msgs else "Đã áp dụng limit %s" % cv.get())
                else:
                    st.set("Đã lưu. Bấm 'Turn On' để áp dụng.")
            bf = ttk.Frame(fr)
            bf.grid(row=16, column=0, columnspan=4, pady=6)
            ttk.Button(bf, text="Apply", command=save).grid(row=0, column=0, padx=3)
            ttk.Button(bf, text="Đóng", command=d.close).grid(row=0, column=1, padx=3)

            def refresh(r):
                for name, _ in PKG_CSTATES:
                    x = r["pc"].get(name)
                    labs[name].configure(text="—" if x is None else "%.1f %%" % x)
                for k in ("c3", "c6", "c7"):
                    labs[k].configure(text="%.1f %%" % r["core_cstates"][k])
            d.refresh = refresh
            if self.mon.last:
                refresh(self.mon.last)

        # ---- Options
        def dlg_options(self):
            d = self._dialog("options", "Options")
            if d is None:
                return
            app = self
            o = self.opts
            nb = ttk.Notebook(d)
            nb.grid(padx=6, pady=6)
            v = {}
            names = ["(không)"] + ["%d %s" % (i + 1, q["name"]) for i, q in enumerate(self.cfg["profiles"])]
            pages = {}
            rows = {}

            def page(title):
                f = ttk.Frame(nb, padding=8)
                nb.add(f, text=title)
                pages[title] = f
                rows[title] = 0
                return title

            def line(pg, label, make):
                f = pages[pg]
                ttk.Label(f, text=label).grid(row=rows[pg], column=0, sticky="w", pady=2)
                make(f).grid(row=rows[pg], column=1, sticky="w", pady=2)
                rows[pg] += 1

            def check(pg, key, label):
                v[key] = tk.BooleanVar(value=o[key])
                ttk.Checkbutton(pages[pg], text=label, variable=v[key]).grid(row=rows[pg], column=0, columnspan=2, sticky="w")
                rows[pg] += 1

            def prof_combo(pg, key, label):
                v[key] = tk.StringVar(value=names[o[key] + 1])
                line(pg, label, lambda f: ttk.Combobox(f, textvariable=v[key], values=names, state="readonly", width=18))

            def num(pg, key, label, lo, hi, inc=1):
                v[key] = tk.IntVar(value=o[key])
                line(pg, label, lambda f: ttk.Spinbox(f, from_=lo, to=hi, increment=inc, width=8, textvariable=v[key]))

            g = page("Chung")
            for i in range(4):
                v["name%d" % i] = tk.StringVar(value=self.cfg["profiles"][i]["name"])
                line(g, "Tên profile %d" % (i + 1), lambda f, i=i: ttk.Entry(f, textvariable=v["name%d" % i], width=20))
            num(g, "interval_ms", "Timer (ms)", 250, 10000, 250)
            num(g, "reapply_s", "Áp dụng lại mỗi (s)", 1, 600)
            v["log_path"] = tk.StringVar(value=o["log_path"])
            line(g, "File log (CSV)", lambda f: ttk.Entry(f, textvariable=v["log_path"], width=32))
            check(g, "apply_at_boot", "Áp dụng khi boot (systemd service tslinux)")
            check(g, "safe_start", "Safe Start: bỏ qua undervolt khi boot nếu lần trước bị treo")
            ttk.Button(pages[g], text="Sync Profiles: đặt profile 2–4 giống Profile 1",
                       command=lambda: sync()).grid(row=rows[g], column=0, columnspan=2, sticky="w", pady=(8, 0))
            rows[g] += 1

            a = page("Alarm & Pin")
            num(a, "temp_alarm", "Báo động nhiệt CPU (°C)", 50, 105)
            check(a, "gpu_monitor", "Theo dõi GPU NVIDIA (nvidia-smi, không đánh thức dGPU đang ngủ)")
            num(a, "gpu_alarm", "Báo động nhiệt GPU (°C)", 50, 105)
            prof_combo(a, "alarm_profile", "Khi báo động chuyển sang")
            prof_combo(a, "ac_profile", "AC Profile (cắm sạc)")
            prof_combo(a, "battery_profile", "Battery Profile")
            num(a, "low_batt_pct", "Low Battery %", 1, 99)
            prof_combo(a, "low_batt_profile", "Low Battery Profile")
            num(a, "dc_turnoff_s", "Turn Off sau N giây dùng pin (0 = không)", 0, 86400, 10)
            v["run_program"] = tk.StringVar(value=o["run_program"])
            line(a, "Run Program trước khi đổi profile", lambda f: ttk.Entry(f, textvariable=v["run_program"], width=32))
            ttk.Label(pages[a], text="Lệnh chạy bằng root, có biến TSLINUX_PROFILE và TSLINUX_PROFILE_NAME.",
                      foreground="#888").grid(row=rows[a], column=0, columnspan=2, sticky="w")
            rows[a] += 1

            h = page("Hot Keys")
            check(h, "hotkeys_enabled", "Bật phím tắt toàn hệ thống (đọc /dev/input, chạy được trên X11 và Wayland)")
            for key, label in HOTKEY_ACTIONS:
                v["hk_" + key] = tk.StringVar(value=o["hotkeys"].get(key, ""))
                line(h, label, lambda f, key=key: ttk.Entry(f, textvariable=v["hk_" + key], width=18))
            ttk.Label(pages[h], foreground="#888", wraplength=420, justify="left",
                      text="Cú pháp: ctrl+alt+1, super+f5, ctrl+shift+p… Để trống để tắt. Chỉ phím trùng tổ hợp mới được "
                           "xử lý, không có phím nào được lưu lại.").grid(row=rows[h], column=0, columnspan=2, sticky="w")
            rows[h] += 1

            ui = page("Giao diện")
            for key, label in (("fahrenheit", "Hiển thị °F"), ("start_minimized", "Start Minimized"),
                               ("minimize_on_close", "Minimize on Close (thoát bằng nút Thoát)"),
                               ("on_top", "On Top (luôn nổi trên cùng)"),
                               ("title_info", "Task Bar: hiện nhiệt độ / GHz / W trên tiêu đề cửa sổ"),
                               ("dark", "Giao diện tối")):
                check(ui, key, label)

            def sync():
                if messagebox.askyesno(APP, "Đặt Profile 2, 3, 4 giống hệt Profile 1 (giữ tên)?", parent=d):
                    for i in range(1, 4):
                        name = app.cfg["profiles"][i]["name"]
                        app.cfg["profiles"][i] = copy.deepcopy(app.cfg["profiles"][0])
                        app.cfg["profiles"][i]["name"] = name
                    app.save()
                    app.load_widgets()

            def save():
                try:
                    for i in range(4):
                        app.cfg["profiles"][i]["name"] = v["name%d" % i].get().strip() or PROFILE_NAMES[i]
                        app.prof_btns[i].configure(text="%d  %s" % (i + 1, app.cfg["profiles"][i]["name"]))
                    for key in ("interval_ms", "reapply_s", "temp_alarm", "gpu_alarm", "low_batt_pct", "dc_turnoff_s"):
                        o[key] = int(v[key].get())
                    o["interval_ms"] = max(250, o["interval_ms"])
                    o["reapply_s"] = max(1, o["reapply_s"])
                    for key in ("alarm_profile", "ac_profile", "battery_profile", "low_batt_profile"):
                        o[key] = names.index(v[key].get()) - 1
                    o["log_path"] = v["log_path"].get().strip() or DEFAULT_OPTIONS["log_path"]
                    o["run_program"] = v["run_program"].get().strip()
                    for key in ("apply_at_boot", "safe_start", "gpu_monitor", "hotkeys_enabled", "fahrenheit",
                                "start_minimized", "minimize_on_close", "on_top", "title_info", "dark"):
                        o[key] = v[key].get()
                    bad = []
                    for key, label in HOTKEY_ACTIONS:
                        txt = v["hk_" + key].get().strip().lower()
                        if txt and not HotkeyListener.parse(txt):
                            bad.append(txt)
                        o["hotkeys"][key] = txt
                    if bad:
                        messagebox.showwarning(APP, "Phím tắt không hợp lệ: " + ", ".join(bad), parent=d)
                except (tk.TclError, ValueError):
                    messagebox.showerror(APP, "Giá trị không hợp lệ.", parent=d)
                    return
                if app.log_fh:
                    app.log_fh.close()
                    app.log_fh = None
                app.sys.nvidia = o["gpu_monitor"]
                app.root.attributes("-topmost", bool(o["on_top"]))
                if not o["title_info"]:
                    app.root.title("%s %s — %s" % (APP, VERSION, ctl.model))
                app.apply_theme()
                app.start_hotkeys()
                app.auto_state = None  # re-evaluate AC / battery rules on next tick
                app.save()
                d.close()
            bf = ttk.Frame(d)
            bf.grid(pady=(0, 8))
            ttk.Button(bf, text="Lưu", command=save).grid(row=0, column=0, padx=3)
            ttk.Button(bf, text="Hủy", command=d.close).grid(row=0, column=1, padx=3)

        # ---- TS Bench
        def dlg_bench(self):
            d = self._dialog("bench", "TS Bench")
            if d is None:
                return
            app = self
            scores = self.opts.setdefault("bench_scores", {})
            fr = ttk.Frame(d, padding=8)
            fr.grid()
            size = tk.StringVar(value="64M")
            threads = tk.IntVar(value=os.cpu_count() or 12)
            ttk.Label(fr, text="Kích thước").grid(row=0, column=0, sticky="w")
            ttk.Combobox(fr, textvariable=size, values=list(Bench.SIZES), state="readonly", width=8).grid(row=0, column=1, sticky="w")
            ttk.Label(fr, text="Số luồng").grid(row=1, column=0, sticky="w")
            ttk.Spinbox(fr, from_=1, to=256, width=8, textvariable=threads).grid(row=1, column=1, sticky="w")
            pb = ttk.Progressbar(fr, length=380, maximum=1000)
            pb.grid(row=2, column=0, columnspan=3, pady=6)
            res = tk.StringVar(value="Sẵn sàng.")
            ttk.Label(fr, textvariable=res, font=("TkFixedFont", 10)).grid(row=3, column=0, columnspan=3, sticky="w")
            ttk.Label(fr, text="Lịch sử").grid(row=4, column=0, sticky="w")
            hist = tk.Listbox(fr, height=5, width=64, font=("TkFixedFont", 9))
            hist.grid(row=5, column=0, columnspan=3)
            ttk.Label(fr, text="High Scores (nhanh nhất)").grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))
            hs = tk.Listbox(fr, height=6, width=64, font=("TkFixedFont", 9))
            hs.grid(row=7, column=0, columnspan=3)

            def show_scores():
                hs.delete(0, "end")
                for k in sorted(scores, key=lambda k: (Bench.SIZES.get(k.split()[0], 0), scores[k]["time"])):
                    s = scores[k]
                    hs.insert("end", "%-12s %8.3f s  FID %5.2f  %3d°C  profile %d  %s" % (
                        k, s["time"], s["fid"], s["temp"], s["profile"], s["date"]))
            show_scores()

            def start():
                if app.bench and app.bench.running:
                    return
                app.bench = Bench(size.get(), int(threads.get()))
                app.bench_stats = dict(n=0, fid=0.0, max_t=0, w=0.0)
                app.bench.start()
                poll()

            def stop():
                if app.bench:
                    app.bench.stop_flag = True

            def clear():
                if messagebox.askyesno(APP, "Clear All High Scores?", parent=d):
                    scores.clear()
                    app.save()
                    show_scores()

            def poll():
                b = app.bench
                if not d.winfo_exists() or b is None:
                    return
                pb["value"] = b.progress() * 1000
                bs = app.bench_stats or {}
                fid = bs["fid"] / bs["n"] if bs.get("n") else 0
                res.set("Thời gian %.3f s   FID TB %.2f   Max %d%s   Max %.1f W" % (
                    b.elapsed(), fid, app.T(bs.get("max_t", 0)), app.unit(), bs.get("w", 0)))
                if b.running:
                    d.after(200, poll)
                    return
                tag = "DỪNG" if b.stop_flag else "XONG"
                key = "%s x%d" % (size.get(), b.threads)
                hist.insert(0, "%s %s %-11s %.3f s  FID %.2f  %d%s" % (
                    datetime.datetime.now().strftime("%H:%M:%S"), tag, key, b.elapsed(), fid,
                    app.T(bs.get("max_t", 0)), app.unit()))
                if not b.stop_flag and (key not in scores or b.elapsed() < scores[key]["time"]):
                    scores[key] = dict(time=round(b.elapsed(), 3), fid=round(fid, 2), temp=int(bs.get("max_t", 0)),
                                       profile=app.cfg["active_profile"] + 1,
                                       date=datetime.datetime.now().strftime("%Y-%m-%d"))
                    app.save()
                    show_scores()
                app.bench_stats = None
            bf = ttk.Frame(fr)
            bf.grid(row=8, column=0, columnspan=3, pady=6)
            ttk.Button(bf, text="Start", command=start).grid(row=0, column=0, padx=3)
            ttk.Button(bf, text="Stop", command=stop).grid(row=0, column=1, padx=3)
            ttk.Button(bf, text="Clear Scores", command=clear).grid(row=0, column=2, padx=3)
            ttk.Button(bf, text="Đóng", command=lambda: (stop(), d.close())).grid(row=0, column=3, padx=3)

    root = tk.Tk()
    App(root)
    root.mainloop()


def run_material_gui(simulate):
    """Start the Material 3 (Flet) interface if Flet and ui/main.py are available."""
    here = os.path.dirname(os.path.abspath(__file__))
    ui = os.path.join(here, "ui", "main.py")
    try:
        import flet  # noqa: F401
    except ImportError:
        return False
    if not os.path.exists(ui):
        return False
    if simulate:
        os.environ["TSLINUX_SIMULATE"] = "1"
    import runpy
    sys.path.insert(0, here)
    runpy.run_path(ui, run_name="__main__")
    return True


# ---------------------------------------------------------------- main --
def main():
    ap = argparse.ArgumentParser(description="%s %s — ThrottleStop-style tuning for Intel CPUs on Linux" % (APP, VERSION))
    ap.add_argument("command", nargs="?", default="gui", choices=["gui", "gui-tk", "status", "apply", "daemon"])
    ap.add_argument("--simulate", action="store_true", help="dùng CPU giả lập, không đụng phần cứng")
    ap.add_argument("--profile", type=int, help="số profile 1-4 (cho lệnh apply)")
    ap.add_argument("--boot", action="store_true", help="(daemon) chỉ chạy khi apply_at_boot bật")
    ap.add_argument("--no-fivr", action="store_true", help="(apply) bỏ qua undervolt")
    a = ap.parse_args()
    try:
        ctl = CPUControl(simulate=a.simulate)
    except MSRError as e:
        msg = "%s: %s\nThử chạy với sudo, hoặc dùng --simulate để xem giao diện." % (APP, e)
        print(msg, file=sys.stderr)
        if a.command == "gui":
            try:
                import tkinter as tk
                from tkinter import messagebox
                r = tk.Tk()
                r.withdraw()
                messagebox.showerror(APP, msg)
            except Exception:
                pass
        sys.exit(1)
    if a.command == "status":
        cmd_status(ctl)
    elif a.command == "apply":
        cfg = load_config(ctl, a.simulate)
        idx = None if a.profile is None else max(0, min(3, a.profile - 1))
        msgs = cmd_apply(ctl, cfg, idx, skip_fivr=a.no_fivr)
        sys.exit(1 if msgs else 0)
    elif a.command == "daemon":
        cmd_daemon(ctl, a.simulate, boot=a.boot)
    elif a.command == "gui" and run_material_gui(a.simulate):
        pass
    else:
        run_gui(ctl, a.simulate)


if __name__ == "__main__":
    main()
