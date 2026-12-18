# SPDX-License-Identifier: AGPL-3.0-or-later
"""The tinkerglass try-out tool: channels, analog.conf, commands and scan results."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import tryout as t  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


def test_band_table_matches_the_daemon():
    src = (REPO / "device" / "rk_analogd.c").read_text(encoding="utf-8")
    names = re.search(r'BAND_NAMES\[\] = "([A-Z]+)"', src).group(1)
    rows = re.findall(r"\{([\d,\s]+)\},\s*/\* ([A-Z]) \*/", src.split("BAND_FREQ[7][8]")[1][:800])
    assert names == t.BANDS
    assert {b: tuple(int(x) for x in r.split(",")) for r, b in rows} == t.BAND_FREQ


@pytest.mark.parametrize("text, band, ch, freq", [
    ("R5", "R", 5, 5806), ("f4", "F", 4, 5800), ("E 1", "E", 1, 5705),
    ("5806", "R", 5, 5806), ("5600", None, 0, 5600),
])
def test_parse_channel(text, band, ch, freq):
    c = t.parse_channel(text)
    assert (c.band, c.ch, c.freq) == (band, ch, freq)


@pytest.mark.parametrize("text", ["R9", "Z1", "hello", "L1", "6003", "4900"])
def test_parse_channel_refuses(text):
    with pytest.raises(ValueError):
        t.parse_channel(text)


def test_conf_keeps_other_settings_and_is_zero_based():
    old = "mode=1\nband=R\nchannel=4\nfreq_mhz=5806\nlocked=1\nrf_assist=0\nstd=pal\nscan_all=1\n"
    kv = t.parse_kv(t.render_conf(old, t.parse_channel("F4")))
    assert (kv["band"], kv["channel"], kv["freq_mhz"], kv["locked"]) == ("F", "3", "5800", "1")
    assert (kv["rf_assist"], kv["std"], kv["scan_all"]) == ("0", "pal", "1")
    assert list(kv) == t.CONF_ORDER


def test_conf_keeps_keys_this_tool_does_not_know():
    """The mod's newer settings (topbar= from the RAVEN top bar) survive a channel change."""
    old = "mode=1\nband=R\nchannel=4\nfreq_mhz=5806\nlocked=1\ntopbar=off\n"
    kv = t.parse_kv(t.render_conf(old, t.parse_channel("R5")))
    assert kv["topbar"] == "off"
    assert list(kv) == t.CONF_ORDER + ["topbar"]


def test_conf_from_nothing_and_a_plain_frequency():
    kv = t.parse_kv(t.render_conf("", t.parse_channel("5600"), std="ntsc"))
    assert (kv["band"], kv["channel"], kv["freq_mhz"], kv["std"]) == ("R", "4", "5600", "ntsc")


def test_tune_command_is_what_the_channel_list_sends():
    conf = t.render_conf("rf_assist=1\nstd=auto\n", t.parse_channel("E2"))
    assert t.tune_command(conf, t.parse_channel("E2")) == (
        "set-search-hold 1\nset-dc-cal 1\nset-std auto\nset-mode analog band E ch 2 freq 5685\n")


def test_scan_results_parse_like_the_mod():
    text = ("# band ch freq_mhz nf_hex rms est_dbm hit\n"
            "R 5 5806 0x0a00 812.50 -41 1\nF 4 5800 0x09f8 120.00 -88 0\nbad line\n")
    hits, err = t.parse_scan(text)
    assert err == 0
    assert [(h.band, h.ch, h.freq, h.dbm, h.hit) for h in hits] == [("R", 5, 5806, -41, True), ("F", 4, 5800, -88, False)]
    assert t.parse_scan("# error=3\n# band ch\n")[1] == 3


def test_octal_text_round_trips():
    s = "set-mode analog band R ch 5 freq 5806\n'\"$x"
    decoded = re.sub(r"\\0([0-7]{3})", lambda m: chr(int(m.group(1), 8)), t.sh_octal(s))
    assert decoded == s


def test_sync_covers_every_file_the_mod_builds_from():
    plan = {dst.relative_to(Path("m")).as_posix() for _, dst in t.sync_plan(REPO, Path("m"))}
    for need in ("mod.json", "analog_view.c", "analog_channels.c", "native_ui/entry.c", "assets/NOTICE", "assets/icon.rgba",
                 "receiver/device/rk_analogd.c", "receiver/device/rk_cvbs_demod.c",
                 "receiver/device/rk_cvbs_stream.h", "receiver/device/rk_smart_color.h",
                 "receiver/device/rk_decode_math.h",
                 "receiver/device/fm_cvbs_demod.h",
                 "receiver/s2/rk_s2_hook.c", "receiver/s2/rk_canvas.h", "receiver/s2/rk_demod_mode.h",
                 "receiver/s2/profiles/g3_1600.json", "receiver/s2/demods/fm_quad/quad.c"):
        assert need in plan, need


def test_tinkerglass_side_is_complete():
    url, pin = t.upstream()
    assert url.startswith("https://github.com/tinkerglass-org/") and len(pin) == 40
    patch = (REPO / "tinkerglass" / "core.patch").read_text(encoding="utf-8")
    touched = re.findall(r"^diff --git a/(\S+)", patch, re.M)
    assert touched and all(f.startswith("device/") for f in touched), touched
    import json
    mod = json.loads((REPO / "tinkerglass" / t.MOD / "mod.json").read_text(encoding="utf-8"))
    assert "assets/NOTICE" in mod["assets"]
    assert t.HOOK_ASSET in mod["assets"]
    assert mod["build"]["bins"]["rk_analogd"]["src"] == ["receiver/device/rk_analogd.c",
                                                         "receiver/device/rk_cvbs_demod.c"]
