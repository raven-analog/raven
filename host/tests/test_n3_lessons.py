# SPDX-License-Identifier: AGPL-3.0-or-later
"""N3 0900 guards taken from another implementation's live results (OpenN3Display, fw 0900).

Evidence level of the facts these tests pin: `reported by another implementation`
(OpenN3Display docs/ANALOG_RESEARCH.md §10-11, commit 016d653). The tests themselves are
host-tested only: they check our profile and the recovery script, not the goggles.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TG = ROOT / "tinkerglass" / "twotoz_analog"
N3 = json.loads((ROOT / "s2" / "profiles" / "n3_0900.json").read_text())


def _hex(v) -> int:
    return int(str(v), 0)


def _walk(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)
    else:
        yield obj


# ---- the receive chains -------------------------------------------------------------------

def test_n3_fuses_two_chains_not_four():
    """N3 0900 (za530_lite) clocks only RXDFE2/3: four-lane QuadFusion cannot apply there.
    The profile must say two lanes, so the fusion runs on RXDFE2/3 with chains 0/1 at zero
    weight (test_quad8_layout_accepts_the_n3_dead_low_pair)."""
    assert N3["lanes"] == 2
    assert N3["search_hold"]["rxdfe_tick_chain"] == 2


# ---- the quiet window ---------------------------------------------------------------------

# Stock N3 SHARERAM users (OpenN3Display live dumps): the four RXDFE DMA buffers the Eagle DSP
# RX-config message 0xc44b hands out (0x7320f000 + k*0x1e000, k = 0..3, ending at 0x73287000)
# and the live stock RXDFE buffer they found at 0x73202000..0x7323bfff.
N3_STOCK_BUSY = [(0x73202000, 0x73287000)]
N3_QUIET = (0x73340000, 0x733C0000)


def _ranges():
    cp = N3["cp"]
    ap = N3["ap_ring"]
    yield "cp ring", _hex(cp["ring_base"]), _hex(cp["ring_base"]) + _hex(cp["ring_length"])
    yield "ap ring", _hex(ap["base"]), _hex(ap["base"]) + _hex(ap["length"])
    yield "ap out", _hex(ap["out_base"]), _hex(ap["out_base"]) + _hex(ap["out_length"])


@pytest.mark.parametrize("name,lo,hi", list(_ranges()))
def test_n3_rings_stay_in_the_quiet_window(name, lo, hi):
    assert N3_QUIET[0] <= lo < hi <= N3_QUIET[1], name
    for blo, bhi in N3_STOCK_BUSY:
        assert hi <= blo or lo >= bhi, (name, hex(lo), hex(hi))


def test_n3_does_not_reuse_the_g3_ring():
    """The G3 ring base 0x732f0000 is not quiet on N3; only the profile's window is."""
    assert _hex(N3["cp"]["ring_base"]) != 0x732F0000
    assert _hex(N3["ap_ring"]["base"]) != 0x732F0000


# ---- patch sites proven harmful on N3 0900 -----------------------------------------------

# Each one broke reception live on N3 0900 (OpenN3Display): NOP of the DSP RX-config IPC call
# (periodic amplitude drop-outs), the l1c_bllk seize gate forced unconditional (hsync 0 %),
# and runtime L1C2 patches at the IPC dispatchers (stale M7 I-cache across retunes).
N3_FORBIDDEN = {0x73052E1C, 0x73052E1E, 0x71042104, 0x73029E74, 0x73029EBC, 0x73029E54}


def test_n3_profile_patches_none_of_the_known_bad_sites():
    used = set()
    for v in _walk(N3):
        if isinstance(v, str) and v.lower().startswith("0x"):
            used.add(int(v, 16))
    assert not (used & N3_FORBIDDEN), sorted(hex(a) for a in used & N3_FORBIDDEN)


def test_n3_never_writes_the_g3_rfic_shadows():
    """G3's RFIC shadow words 0x71273e20/24 are something else on N3 0900."""
    for v in _walk(N3):
        if isinstance(v, str) and v.lower().startswith("0x"):
            assert int(v, 16) not in (0x71273E20, 0x71273E24)


# ---- stock recovery on N3 -----------------------------------------------------------------

def _recovery_script(tmp: Path) -> str:
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no C compiler")
    src = tmp / "p.c"
    src.write_text('#include <stdio.h>\n#include "stock_recovery.h"\n'
                   "int main(void){fputs(stock_recovery,stdout);return 0;}\n")
    exe = tmp / "p"
    subprocess.run([cc, "-I", str(TG), str(src), "-o", str(exe)], check=True)
    return subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout


def _mock_device(tmp: Path, incremental: str) -> tuple[Path, dict]:
    if os.name != "posix" or not shutil.which("sh"):
        pytest.skip("needs a POSIX shell")
    st = tmp / "dev"
    for d in ("bin", "gpio", "usb/1-1", "ipc"):
        (st / d).mkdir(parents=True, exist_ok=True)
    (st / "gpio" / "direction").write_text("out\n")
    (st / "gpio" / "value").write_text("1\n")
    (st / "agent").write_text("running\n")
    (st / "prop").write_text("1\n")
    tools = {
        "getprop": f"""#!/bin/sh
case "$1" in
  ro.build.version.incremental) echo {incremental};;
  init.svc.dji_sdrs_agent) cat "$ST/agent";;
  dji.sdrs_agent_service) cat "$ST/prop";;
esac
""",
        # init stops/starts the agent; the receiver re-enumerates once the agent is back
        "setprop": """#!/bin/sh
echo "$2" > "$ST/prop"
if [ "$2" = 0 ]; then echo stopped > "$ST/agent"
else echo running > "$ST/agent"; echo 2ca3 > "$ST/usb/1-1/idVendor"; echo 1020 > "$ST/usb/1-1/idProduct"; fi
""",
        "id": "#!/bin/sh\necho 0\n",
        "sleep": "#!/bin/sh\nexit 0\n",
        # hidepid=2 on N3: pidof cannot see the agent; the N3 path must not depend on it
        "pidof": '#!/bin/sh\necho called > "$ST/pidof_called"; exit 1\n',
    }
    for name, body in tools.items():
        p = st / "bin" / name
        p.write_text(body)
        p.chmod(0o755)
    env = dict(os.environ, ST=str(st))
    return st, env


def _run(script: str, st: Path, env: dict) -> subprocess.CompletedProcess:
    s = (script.replace("PATH=/system/bin:/system/xbin", f"PATH={st}/bin:$PATH")
               .replace("gpio=/sys/class/gpio/gpio0", f"gpio={st}/gpio")
               .replace("usb=/sys/bus/usb/devices", f"usb={st}/usb"))
    (st / "rec.sh").write_text(s)
    return subprocess.run(["sh", str(st / "rec.sh"), str(st / "ipc")], env=env,
                          capture_output=True, text=True)


def test_stock_recovery_restores_digital_on_n3(tmp_path):
    """N3 used to exit with 'power-cycle to restore digital'. It now does the G3 sequence
    (agent off, gpio0 reset, agent on, 2ca3:1020 back), reading the agent from init.svc."""
    script = _recovery_script(tmp_path)
    assert "power-cycle" not in script
    st, env = _mock_device(tmp_path, "29024")
    r = _run(script, st, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "re-enumerated" in r.stdout
    assert (st / "gpio" / "value").read_text().strip() == "1"
    assert (st / "prop").read_text().strip() == "1"
    assert not (st / "pidof_called").exists()


def test_stock_recovery_refuses_unknown_builds(tmp_path):
    script = _recovery_script(tmp_path)
    st, env = _mock_device(tmp_path, "12345")
    r = _run(script, st, env)
    assert r.returncode != 0
    assert "unsupported" in r.stderr
    assert (st / "prop").read_text().strip() == "1"  # never touched the agent


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
