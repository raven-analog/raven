# SPDX-License-Identifier: AGPL-3.0-or-later
"""Try Raven main on DJI Goggles 3 that already run tinkerglass.

The receiver runs as the tinkerglass mod ``twotoz_analog``. This tool does what we do by hand:

1. ``get``    clone upstream tinkerglass at the commit in ``tinkerglass/UPSTREAM`` and apply our
              core changes (``tinkerglass/core.patch``)
2. ``sync``   copy the mod shell (``tinkerglass/twotoz_analog``) and this checkout's receiver
              (daemon, decoder, S2 hook sources) into it and build the Sparrow2 hook
3. ``build``  ``tg dev build`` (needs the Android NDK)
4. ``push``   ``tg dev push twotoz_analog --bundle=...``: a RAM try on top of the tinkerglass
              already installed. Nothing is written to /system; a reboot (or ``undo``) restores it
5. ``start``  pick a channel and switch the goggles to analog

``go`` runs all five. ``channel``, ``scan``, ``status``, ``stop`` and ``undo`` work on a running try.

Run it from ``host/``:  ``python -m raven_analog.tryout --help``.
Only for fw 01.00.1600 (the S2 hook is built for that firmware), only on your own goggles.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

HOST_DIR = Path(__file__).resolve().parents[1]
REPO = HOST_DIR.parent

TG_SIDE = REPO / "tinkerglass"            # UPSTREAM, core.patch, twotoz_analog/ (the mod shell)
MOD = "twotoz_analog"
MENU_START = 1          # mod.json menu: 1 = "QuadFusion" (start analog view)
MENU_O4 = 2             #                2 = "Return to O4"
FW_BUILD_1600 = "10.00.67.17"   # ro.dji.build.version of fw 01.00.1600
IPC = "/dev/raven-analog"
CONF = f"/data/tinkerglass/data/{MOD}/analog.conf"
HOOK_ASSET = "assets/rk_s2_hook_g3_1600_fm_quad.bin"
HOOK_LIMIT = 24576

# Same table as the daemon (device/rk_analogd.c BAND_FREQ) and the mod (analog_conf.h).
BANDS = "ABEFRLH"
BAND_FREQ = {
    "A": (5865, 5845, 5825, 5805, 5785, 5765, 5745, 5725),
    "B": (5733, 5752, 5771, 5790, 5809, 5828, 5847, 5866),
    "E": (5705, 5685, 5665, 5645, 5885, 5905, 5925, 5945),
    "F": (5740, 5760, 5780, 5800, 5820, 5840, 5860, 5880),
    "R": (5658, 5695, 5732, 5769, 5806, 5843, 5880, 5917),
    "L": (5362, 5399, 5436, 5473, 5510, 5547, 5584, 5621),
    "H": (5653, 5703, 5753, 5803, 5853, 5903, 5953, 6003),
}
BAND_NAMES = {"A": "Boscam A", "B": "Boscam B", "E": "Boscam E", "F": "Fatshark",
              "R": "RaceBand", "L": "LowRace", "H": "Band H"}
TUNE_MIN, TUNE_MAX = 5470, 5969   # what the receiver tunes (the mod's channel list refuses others)

# What `sync` copies from this checkout into <tg>/mods/twotoz_analog/receiver/.
SYNC_FILES = {
    "device/rk_analogd.c": "device/rk_analogd.c",
    "device/rk_cvbs_demod.c": "device/rk_cvbs_demod.c",
    "device/rk_cvbs_stream.h": "device/rk_cvbs_stream.h",
    "device/rk_smart_color.h": "device/rk_smart_color.h",
    "device/rk_decode_math.h": "device/rk_decode_math.h",
    "device/rk_sync_probe.h": "device/rk_sync_probe.h",
    "third_party/opendji/sdr/fm_cvbs_demod.h": "device/fm_cvbs_demod.h",
}
SYNC_S2_GLOBS = ["*.h", "*.c", "*.ld", "*.sh", "*.md", "profiles/*.json", "demods/**/*"]


class TryoutError(RuntimeError):
    pass


def upstream() -> tuple[str, str]:
    """(repository URL, commit) that core.patch applies to."""
    lines = [l.strip() for l in (TG_SIDE / "UPSTREAM").read_text(encoding="utf-8").splitlines() if l.strip()]
    if len(lines) < 2 or not re.fullmatch(r"[0-9a-f]{40}", lines[1]):
        raise TryoutError(f"{TG_SIDE / 'UPSTREAM'} must hold a URL and a 40-hex commit")
    return lines[0], lines[1]


# --------------------------------------------------------------------------- channels

@dataclass(frozen=True)
class Channel:
    band: str | None    # None: a plain frequency
    ch: int             # 1..8, 0 with a plain frequency
    freq: int

    @property
    def label(self) -> str:
        return f"{self.band}{self.ch} ({self.freq} MHz)" if self.band else f"{self.freq} MHz"


def parse_channel(text: str) -> Channel:
    """'R5', 'f4', 'E 1' or a frequency '5806'. Raises ValueError with a readable reason."""
    t = text.strip().upper().replace(" ", "")
    m = re.fullmatch(r"([A-Z])([1-8])", t)
    if m:
        band, ch = m.group(1), int(m.group(2))
        if band not in BAND_FREQ:
            raise ValueError(f"unknown band {band!r}: use one of {', '.join(BANDS)}")
        freq = BAND_FREQ[band][ch - 1]
        c = Channel(band, ch, freq)
    elif re.fullmatch(r"\d{4}", t):
        freq = int(t)
        c = next((Channel(b, i + 1, f) for b in BANDS for i, f in enumerate(BAND_FREQ[b]) if f == freq),
                 Channel(None, 0, freq))
    else:
        raise ValueError(f"{text!r} is not a channel: give band+channel (R5, F4, E1) or MHz (5806)")
    if not TUNE_MIN <= c.freq <= TUNE_MAX:
        raise ValueError(f"{c.label} is outside {TUNE_MIN}-{TUNE_MAX} MHz, which this receiver tunes")
    return c


def channel_table() -> str:
    lines = ["band          " + "  ".join(f"  {i}  " for i in range(1, 9))]
    for b in BANDS:
        cells = [(f"{f}" if TUNE_MIN <= f <= TUNE_MAX else f"({f})").rjust(6) for f in BAND_FREQ[b]]
        lines.append(f"{b} {BAND_NAMES[b]:<10} " + " ".join(cells))
    lines.append(f"(in brackets: outside {TUNE_MIN}-{TUNE_MAX} MHz, not tunable)")
    return "\n".join(lines)


# --------------------------------------------------------------------------- analog.conf

CONF_DEFAULTS = {"mode": "1", "band": "R", "channel": "4", "freq_mhz": "5806", "locked": "0",
                 "rf_assist": "1", "std": "auto", "scan_all": "0"}
CONF_ORDER = list(CONF_DEFAULTS)


def parse_kv(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def render_conf(current: str, c: Channel, std: str | None = None) -> str:
    """The mod's analog.conf (rk_conf_save) with the channel set and every other value kept.
    channel= is 0-based there; a plain frequency keeps the old band/channel and sets freq_mhz."""
    kv = dict(CONF_DEFAULTS)
    kv.update(parse_kv(current))   # keys this tool doesn't know (topbar=, newer ones) are kept
    if c.band:
        kv["band"], kv["channel"] = c.band, str(c.ch - 1)
    kv["freq_mhz"], kv["locked"], kv["mode"] = str(c.freq), "1", "1"
    if std:
        kv["std"] = std
    order = CONF_ORDER + [k for k in kv if k not in CONF_DEFAULTS]
    return "".join(f"{k}={kv[k]}\n" for k in order)


def tune_command(conf_text: str, c: Channel) -> str:
    """The lines the mod's channel list sends to a running receiver (analog_channels.c)."""
    kv = {**CONF_DEFAULTS, **parse_kv(conf_text)}
    assist = 1 if kv.get("rf_assist", "1") != "0" else 0
    std = kv.get("std", "auto") if kv.get("std") in ("auto", "ntsc", "pal") else "auto"
    band = c.band or kv.get("band", "R")[:1]
    ch = c.ch or int(kv.get("channel", "4")) + 1
    return (f"set-search-hold {assist}\nset-dc-cal {assist}\nset-std {std}\n"
            f"set-mode analog band {band} ch {ch} freq {c.freq}\n")


# --------------------------------------------------------------------------- scan results

@dataclass(frozen=True)
class ScanHit:
    band: str
    ch: int
    freq: int
    rms: float
    dbm: int
    hit: bool


def parse_scan(text: str) -> tuple[list[ScanHit], int]:
    """scan-results.txt from rk_analogd: returns (entries, error code or 0)."""
    out, err = [], 0
    for line in text.splitlines():
        if line.startswith("# error="):
            err = int(line[8:].strip() or 0)
            continue
        tok = line.split()
        if len(tok) < 7 or line.startswith("#") or len(tok[0]) != 1:
            continue
        try:
            out.append(ScanHit(tok[0], int(tok[1]), int(tok[2]), float(tok[4]), int(tok[-2]), tok[-1] == "1"))
        except ValueError:
            continue
    return out, err


SCAN_ERRORS = {1: "Sparrow configuration unavailable", 2: "cannot set scan bandwidth",
               3: "Sparrow scan transport failed", 4: "no channel measurements",
               5: "cannot restore previous channel"}


# --------------------------------------------------------------------------- tools

def sh_octal(text: str) -> str:
    """Text as \\0NNN escapes for `printf '%b'`: no quoting problems in any Android shell."""
    return "".join(f"\\0{b:03o}" for b in text.encode())


class Adb:
    def __init__(self, exe: str):
        self.exe = exe

    def run(self, *args: str, check: bool = True, timeout: float = 60) -> str:
        try:
            r = subprocess.run([self.exe, *args], capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise TryoutError(f"adb not found ({self.exe}); install Android platform-tools or pass --adb")
        except subprocess.TimeoutExpired:
            raise TryoutError(f"adb {' '.join(args)[:60]} timed out")
        if check and r.returncode != 0:
            raise TryoutError(f"adb {' '.join(args)[:60]} failed: {(r.stderr or r.stdout).strip()[:300]}")
        return r.stdout.replace("\r\n", "\n")

    def sh(self, script: str, check: bool = True, timeout: float = 60) -> str:
        return self.run("shell", script, check=check, timeout=timeout)

    def write_file(self, path: str, text: str) -> None:
        """Atomic write through a temporary file, contents passed as octal escapes."""
        hexed = sh_octal(text)
        tmp = f"{path}.tryout.tmp"
        self.sh(f"printf '%b' '{hexed}' > '{tmp}' && mv -f '{tmp}' '{path}'")


def find_adb(explicit: str | None) -> str:
    if explicit:
        return explicit
    found = shutil.which("adb")
    if found:
        return found
    for root in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
                 os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk") if os.name == "nt" else None,
                 os.path.expanduser("~/Android/Sdk"), os.path.expanduser("~/Library/Android/sdk")):
        if root:
            p = Path(root) / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
            if p.is_file():
                return str(p)
    return "adb"


def find_ndk() -> str | None:
    env = os.environ.get("ANDROID_NDK_HOME")
    if env and Path(env).is_dir():
        return env
    roots = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
             os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk") if os.name == "nt" else None,
             os.path.expanduser("~/Android/Sdk"), os.path.expanduser("~/Library/Android/sdk")]
    for root in filter(None, roots):
        ndk = Path(root) / "ndk"
        if ndk.is_dir():
            versions = sorted((p for p in ndk.iterdir() if p.is_dir()), key=lambda p: p.name)
            if versions:
                return str(versions[-1])
    return None


def tg_cmd(tg_dir: Path) -> list[str]:
    if os.name == "nt":
        return [str(tg_dir / "tg.cmd")]
    return ["sh", str(tg_dir / "tg")]


def run_tg(tg_dir: Path, *args: str, adb: str | None = None, check: bool = True) -> int:
    if not (tg_dir / "tg").is_file():
        raise TryoutError(f"no tinkerglass checkout in {tg_dir}: run `get` first (or pass --tg)")
    env = dict(os.environ)
    ndk = find_ndk()
    if ndk:
        env.setdefault("ANDROID_NDK_HOME", ndk)
    if adb and os.path.dirname(adb):
        env["PATH"] = os.path.dirname(adb) + os.pathsep + env.get("PATH", "")
    print(f"$ tg {' '.join(args)}", flush=True)
    r = subprocess.run([*tg_cmd(tg_dir), *args], cwd=tg_dir, env=env)
    if check and r.returncode != 0:
        raise TryoutError(f"tg {' '.join(args)} failed (exit {r.returncode})")
    return r.returncode


def default_tg_dir() -> Path:
    return Path(os.environ.get("RAVEN_TG_DIR") or (REPO.parent / "tinkerglass-raven"))


# --------------------------------------------------------------------------- commands

def cmd_doctor(a) -> int:
    ok = True

    def line(good: bool, what: str, hint: str = "") -> None:
        nonlocal ok
        ok &= good
        print(f"  [{'ok' if good else '!!'}] {what}" + (f"\n        -> {hint}" if hint and not good else ""))

    print("PC")
    line(sys.version_info >= (3, 9), f"Python {sys.version.split()[0]}", "Python 3.9 or newer")
    line(shutil.which("git") is not None, "git", "install git")
    node = shutil.which("node")
    nv = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip() if node else ""
    major = int(nv.lstrip("v").split(".")[0]) if nv[:1] == "v" else 0
    line(major >= 24, f"Node {nv or 'not found'}", "Node.js 24 or newer (https://nodejs.org)")
    line(shutil.which("pnpm") is not None or (a.tg / "node_modules/.bin").is_dir(), "pnpm",
         "npm install -g pnpm (the tinkerglass CLI is installed with `pnpm install`)")
    ndk = find_ndk()
    line(ndk is not None, f"Android NDK {ndk or 'not found'}",
         "Android NDK r25+ (Android Studio SDK Manager, or unpack the zip and set ANDROID_NDK_HOME)")
    zig = subprocess.run([sys.executable, "-m", "ziglang", "version"], capture_output=True, text=True)
    line(zig.returncode == 0, f"zig (pip ziglang) {zig.stdout.strip()}", "pip install ziglang (builds the S2 hook)")
    have = (a.tg / "tg").is_file()
    print(f"  [{'ok' if have else '--'}] tinkerglass checkout {a.tg}" + ("" if have else " (not yet: `get` or `go` makes it)"))

    print("Goggles")
    adb = Adb(find_adb(a.adb))
    try:
        devs = [l for l in adb.run("devices").splitlines()[1:] if l.strip().endswith("device")]
    except TryoutError as e:
        line(False, str(e))
        return 1
    line(len(devs) == 1, f"adb sees {len(devs)} device(s)",
         "goggles on, USB to the PC; no ADB yet: `tg adb` in the tinkerglass checkout")
    if len(devs) != 1:
        return 1
    uid = adb.sh("id -u", check=False).strip()
    line(uid == "0", f"adb runs as {'root' if uid == '0' else 'uid ' + uid}", "tinkerglass ADB must be root")
    fw = adb.sh("getprop ro.dji.build.version", check=False).strip()
    line(fw == FW_BUILD_1600, f"firmware build {fw or '?'} (need {FW_BUILD_1600} = 01.00.1600)",
         "the S2 hook only fits fw 01.00.1600: do not continue on other firmware")
    tg_ver = adb.sh("ls /vendor/tinkerglass 2>/dev/null", check=False).split()
    line(bool(tg_ver), f"tinkerglass on the goggles: {', '.join(tg_ver) or 'not found'}",
         "install tinkerglass first (web app or `tg install`)")
    print("\nall good" if ok else "\nfix the [!!] lines first")
    return 0 if ok else 1


def git(tg: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "advice.detachedHead=false", *args],
                          cwd=tg, check=check, capture_output=not check, text=True)


def cmd_get(a) -> int:
    """Upstream tinkerglass at the pinned commit + core.patch. The checkout is the tool's own:
    re-running resets its tracked and untracked files (node_modules/ and out/ stay)."""
    url, pin = upstream()
    if not (a.tg / ".git").is_dir():
        print(f"cloning {url} into {a.tg}", flush=True)
        subprocess.run(["git", "-c", "core.autocrlf=false", "clone", "--no-checkout", url, str(a.tg)], check=True)
    git(a.tg, "config", "core.autocrlf", "false")
    if git(a.tg, "cat-file", "-e", f"{pin}^{{commit}}", check=False).returncode != 0:
        print(f"fetching {pin[:12]}", flush=True)
        git(a.tg, "fetch", "--quiet", url, pin)
    git(a.tg, "checkout", "--quiet", "--force", "--detach", pin)
    git(a.tg, "clean", "-fdq")
    git(a.tg, "apply", "--whitespace=nowarn", str(TG_SIDE / "core.patch"))
    print(f"tinkerglass {pin[:12]} + core.patch in {a.tg}", flush=True)
    pnpm = shutil.which("pnpm")
    if pnpm:
        subprocess.run([pnpm, "install"], cwd=a.tg, check=True)
    else:
        print("pnpm not found: install it (npm install -g pnpm) and run `pnpm install` in", a.tg)
    return 0


def sync_plan(repo: Path, mod_dir: Path) -> list[tuple[Path, Path]]:
    shell = repo / "tinkerglass" / MOD
    pairs = [(p, mod_dir / p.relative_to(shell)) for p in sorted(shell.rglob("*")) if p.is_file()]
    pairs.append((repo / "NOTICE", mod_dir / "assets" / "NOTICE"))
    pairs += [(repo / src, mod_dir / "receiver" / dst) for src, dst in SYNC_FILES.items()]
    for pat in SYNC_S2_GLOBS:
        for p in sorted((repo / "s2").glob(pat)):
            if p.is_file():
                pairs.append((p, mod_dir / "receiver" / "s2" / p.relative_to(repo / "s2")))
    return pairs


def build_hook(repo: Path) -> Path:
    cmd = [sys.executable, "-m", "raven_analog.s2build", "hook"]
    r = subprocess.run(cmd, cwd=repo / "host", capture_output=True, text=True)
    m = re.search(r"^built (.+?\.bin) \(", r.stdout, re.M)
    if r.returncode != 0 or not m:
        raise TryoutError("S2 hook build failed:\n" + (r.stdout + r.stderr)[-1500:])
    return Path(m.group(1))


def lf(data: bytes) -> bytes:
    return data if b"\0" in data[:8000] else data.replace(b"\r\n", b"\n")


def cmd_sync(a) -> int:
    mod_dir = a.tg / "mods" / MOD
    if not (a.tg / "tg").is_file():
        raise TryoutError(f"no tinkerglass checkout in {a.tg}: run `get` first")
    changed = 0
    for src, dst in sync_plan(REPO, mod_dir):
        if not src.is_file():
            raise TryoutError(f"missing {src}")
        data = lf(src.read_bytes())       # a Windows checkout has CRLF; the mod tree keeps LF
        if not dst.is_file() or lf(dst.read_bytes()) != data:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            changed += 1
    print(f"mod + receiver: {changed} file(s) updated from {REPO}")
    hook = build_hook(REPO)
    size = hook.stat().st_size
    if size > HOOK_LIMIT:
        raise TryoutError(f"hook is {size} B, over the {HOOK_LIMIT} B ITCM slot")
    dst = mod_dir / HOOK_ASSET
    same = dst.is_file() and dst.read_bytes() == hook.read_bytes()
    shutil.copyfile(hook, dst)
    from .s2build import build_cp_fusion
    cp_hook = build_cp_fusion()
    shutil.copyfile(cp_hook, mod_dir / "assets" / cp_hook.name)
    print(f"S2 hook: {size} B {'(unchanged)' if same else '-> ' + HOOK_ASSET}")
    rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True)
    print(f"synced from Raven {rev.stdout.strip() or '?'}")
    return 0


def bundle_path(tg_dir: Path) -> Path:
    zips = sorted((tg_dir / "out").glob("tinkerglass-*.zip"), key=lambda p: p.stat().st_mtime)
    if not zips:
        raise TryoutError(f"no bundle in {tg_dir / 'out'}: run `build` first")
    return zips[-1]


def cmd_build(a) -> int:
    if not find_ndk():
        raise TryoutError("no Android NDK found: install one or set ANDROID_NDK_HOME (see doctor)")
    run_tg(a.tg, "dev", "build", adb=find_adb(a.adb))
    print(f"bundle: {bundle_path(a.tg)}")
    return 0


def cmd_push(a) -> int:
    z = bundle_path(a.tg)
    run_tg(a.tg, "dev", "push", MOD, f"--bundle={z.relative_to(a.tg).as_posix()}", adb=find_adb(a.adb))
    print("RAM try running: a reboot (or `undo`) brings back your installed tinkerglass")
    return 0


def read_status(adb: Adb) -> dict[str, str]:
    return parse_kv(adb.sh(f"cat {IPC}/analog.status 2>/dev/null", check=False))


def daemon_running(adb: Adb) -> bool:
    return bool(adb.sh("pidof rk_analogd", check=False).strip())


def queue_command(adb: Adb, text: str) -> None:
    """Publish one command file like the mod does: wait for the slot to be free, then rename."""
    hexed = sh_octal(text)
    script = (f"d={IPC}; i=0; while [ -e $d/analog.cmd ] && [ $i -lt 100 ]; do sleep 0.05; i=$((i+1)); done; "
              f"[ -e $d/analog.cmd ] && {{ echo busy; exit 3; }}; t=$d/.command-tryout.$$; "
              f"printf '%b' '{hexed}' > $t && mv -f $t $d/analog.cmd && echo queued")
    out = adb.sh(script, check=False)
    if "queued" not in out:
        raise TryoutError("the receiver did not take the command (queue busy or daemon not running)")


STATUS_KEYS = [("mode", "mode"), ("freq_mhz", "MHz"), ("signal_db", "dBm"), ("hsync", "sync %"),
               ("st_fields", "fields/s"), ("st_blocks", "blocks/s"), ("gain_db", "gain dB"),
               ("demod", "demod"), ("standard", "std (1 NTSC, 2 PAL)"), ("st_req_err", "errors")]


def format_status(st: dict[str, str]) -> str:
    if not st:
        return "receiver not running"
    return "  ".join(f"{label}={st[k]}" for k, label in STATUS_KEYS if k in st)


def _int(st: dict[str, str], key: str) -> int:
    try:
        return int(st.get(key, "0") or 0)
    except ValueError:
        return 0


def wait_for_picture(adb: Adb, seconds: float, lock_seconds: float = 20) -> dict[str, str]:
    """Wait for the stream, then up to lock_seconds for line sync (the gain loop settles first)."""
    t0, st, streaming = time.time(), {}, None
    while time.time() - t0 < seconds:
        st = read_status(adb)
        if st.get("mode") == "analog" and _int(st, "st_blocks") > 0:
            streaming = streaming or time.time()
            if _int(st, "hsync") >= 50 or time.time() - streaming > lock_seconds:
                return st
        time.sleep(2)
    return st


def cmd_start(a) -> int:
    adb = Adb(find_adb(a.adb))
    conf = adb.sh(f"cat {CONF} 2>/dev/null", check=False)
    if a.channel:
        c = parse_channel(a.channel)
        adb.sh(f"mkdir -p {os.path.dirname(CONF)}")
        adb.write_file(CONF, render_conf(conf, c, a.std))
        print(f"channel {c.label}")
    else:
        kv = {**CONF_DEFAULTS, **parse_kv(conf)}
        print(f"channel {kv['band']}{int(kv['channel']) + 1} / {kv['freq_mhz']} MHz (from analog.conf)")
    run_tg(a.tg, "dev", "open", f"{MOD}.{MENU_START}", adb=adb.exe)
    st = wait_for_picture(adb, 60)
    print(format_status(st))
    if st.get("mode") != "analog":
        print(f"no stream yet: check `status`, or the log: adb shell cat {IPC}/rk_analogd.log")
        return 1
    if _int(st, "hsync") < 50:
        print("receiving, but no video on this channel yet: is the VTX on? `scan` shows where it is")
    else:
        print("video locked: the picture is on the goggles")
    return 0


def cmd_channel(a) -> int:
    adb = Adb(find_adb(a.adb))
    c = parse_channel(a.channel)
    conf = adb.sh(f"cat {CONF} 2>/dev/null", check=False)
    new_conf = render_conf(conf, c, a.std)
    if daemon_running(adb) and read_status(adb).get("mode") in ("analog", "scanning"):
        queue_command(adb, tune_command(new_conf, c))
        adb.write_file(CONF, new_conf)
        time.sleep(3)
        print(f"tuned to {c.label}")
        print(format_status(read_status(adb)))
    else:
        adb.write_file(CONF, new_conf)
        print(f"saved {c.label}; the receiver is not running: `start` switches to analog")
    return 0


def cmd_channels(a) -> int:
    print(channel_table())
    return 0


def cmd_scan(a) -> int:
    adb = Adb(find_adb(a.adb))
    if not daemon_running(adb):
        raise TryoutError("the receiver is not running: `start` first (any channel)")
    before = adb.sh(f"md5sum {IPC}/scan-results.txt 2>/dev/null", check=False).split()[:1]
    queue_command(adb, f"search {'all' if a.all else 'common'} no-tune\n")
    print("scanning (up to 60 s) ...", flush=True)
    t0 = time.time()
    while time.time() - t0 < 60:
        time.sleep(1.5)
        now = adb.sh(f"md5sum {IPC}/scan-results.txt 2>/dev/null", check=False).split()[:1]
        if now and now != before:
            break
    else:
        raise TryoutError("no scan result within 60 s")
    hits, err = parse_scan(adb.sh(f"cat {IPC}/scan-results.txt", check=False))
    if err:
        raise TryoutError(f"scan failed: {SCAN_ERRORS.get(err, 'unknown receiver error')} ({err})")
    hits.sort(key=lambda h: h.dbm, reverse=True)
    for h in hits[: a.top]:
        print(f"  {h.band}{h.ch}  {h.freq} MHz  {h.dbm:4d} dBm  {'<- signal' if h.hit else ''}")
    strong = [h for h in hits if h.hit]
    if strong:
        print(f"strongest: {strong[0].band}{strong[0].ch}; tune with: "
              f"python -m raven_analog.tryout channel {strong[0].band}{strong[0].ch}")
    else:
        print("no channel clearly above the noise: is the VTX on and on 5.8 GHz?")
    return 0


def cmd_status(a) -> int:
    adb = Adb(find_adb(a.adb))
    while True:
        print(format_status(read_status(adb)), flush=True)
        if not a.watch:
            return 0
        time.sleep(2)


def cmd_stop(a) -> int:
    run_tg(a.tg, "dev", "open", f"{MOD}.{MENU_O4}", adb=find_adb(a.adb))
    print("back to O4 (digital); the mod stays in the menu until a reboot or `undo`")
    return 0


def cmd_undo(a) -> int:
    run_tg(a.tg, "dev", "push", "--undo", adb=find_adb(a.adb))
    return 0


def cmd_go(a) -> int:
    if cmd_doctor(a) != 0 and not a.force:
        raise TryoutError("doctor found problems (fix them, or --force to try anyway)")
    for step in (cmd_get, cmd_sync, cmd_build, cmd_push):
        step(a)
    return cmd_start(a)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m raven_analog.tryout",
                                description="Try Raven main on Goggles 3 with tinkerglass (RAM only).")
    p.add_argument("--tg", type=Path, default=default_tg_dir(),
                   help="tinkerglass checkout (default: ../tinkerglass-raven next to Raven, "
                        "or $RAVEN_TG_DIR)")
    p.add_argument("--adb", help="adb executable (default: from PATH or the Android SDK)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="check the PC and the goggles")
    sub.add_parser("get", help="clone upstream tinkerglass at tinkerglass/UPSTREAM and apply core.patch")
    sub.add_parser("sync", help="copy this checkout's receiver into the mod and build the S2 hook")
    sub.add_parser("build", help="tg dev build (needs the Android NDK)")
    sub.add_parser("push", help="push the bundle to the goggles as a RAM try")
    for name, h in (("start", "switch to analog (optionally on CHANNEL)"),
                    ("go", "doctor + get + sync + build + push + start")):
        sp = sub.add_parser(name, help=h)
        sp.add_argument("channel", nargs="?", help="R5, F4, E1 ... or MHz (5806)")
        sp.add_argument("--std", choices=("auto", "ntsc", "pal"))
        if name == "go":
            sp.add_argument("--force", action="store_true", help="continue when doctor complains")
    sp = sub.add_parser("channel", help="change channel (live if analog is running)")
    sp.add_argument("channel", help="R5, F4, E1 ... or MHz (5806)")
    sp.add_argument("--std", choices=("auto", "ntsc", "pal"))
    sub.add_parser("channels", help="print the band/channel table")
    sp = sub.add_parser("scan", help="measure every channel and show where the signal is")
    sp.add_argument("--all", action="store_true", help="also bands L and H")
    sp.add_argument("--top", type=int, default=10, help="how many to list (default 10)")
    sp = sub.add_parser("status", help="receiver status")
    sp.add_argument("--watch", action="store_true", help="repeat every 2 s")
    sub.add_parser("stop", help="return to O4 (digital)")
    sub.add_parser("undo", help="drop the RAM try (same as a reboot)")
    a = p.parse_args(argv)
    try:
        return {"doctor": cmd_doctor, "get": cmd_get, "sync": cmd_sync, "build": cmd_build,
                "push": cmd_push, "start": cmd_start, "go": cmd_go, "channel": cmd_channel,
                "channels": cmd_channels, "scan": cmd_scan, "status": cmd_status, "stop": cmd_stop,
                "undo": cmd_undo}[a.cmd](a)
    except (TryoutError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
