import pytest

from conftest import rules

CLEAN = [
    ("cdc.sv", "ok_sync2"),
    ("cdc.sv", "ok_sync3"),
    ("cdc.sv", "ok_sync_reset"),
    ("cdc.sv", "ok_gated_by_dst"),
    ("cdc.sv", "ok_pulse_sync"),
    ("cdc.sv", "ok_divided_clock"),
    ("cdc.sv", "ok_handshake"),
    ("cdc.sv", "ok_independent_bits"),
    ("cdc.sv", "ok_gray_bus"),
    ("cdc.sv", "ok_port_synchronized_twice"),
    ("cdc.sv", "ok_and_qualifier"),
    ("fifo.sv", "async_fifo"),
    ("fifo.sv", "async_fifo_regout"),
    ("reset_clock.sv", "ok_reset_sync"),
    ("reset_clock.sv", "ok_reset_cross_synced"),
    ("reset_clock.sv", "ok_clock_gate_latch"),
]

BROKEN = [
    ("cdc.sv", "bad_unsync", ["CDC-UNSYNC"]),
    ("cdc.sv", "bad_one_stage", ["CDC-UNSYNC"]),
    ("cdc.sv", "bad_tapped_sync", ["CDC-UNSYNC"]),
    ("cdc.sv", "bad_glitch", ["CDC-GLITCH"]),
    ("cdc.sv", "bad_glitch_reconvergent", ["CDC-GLITCH"]),
    ("cdc.sv", "bad_bus", ["CDC-BUS"]),
    ("cdc.sv", "bad_reconvergence", ["CDC-RECONV"]),
    ("cdc.sv", "bad_fanout", ["CDC-FANOUT"]),
    ("cdc.sv", "bad_unqualified_data", ["CDC-UNSYNC"]),
    ("cdc.sv", "bad_mem_write", ["CDC-UNSYNC"]),
    ("cdc.sv", "mixed_three_domains", ["CDC-UNSYNC"]),
    ("cdc.sv", "port_two_domains", ["CDC-PORT"]),
    ("cdc.sv", "bad_and_without_qualifier", ["CDC-UNSYNC"]),
    ("cdc.sv", "bad_and_late_qualifier", ["CDC-UNSYNC"]),
    ("fifo.sv", "async_fifo_binary_ptr", ["CDC-BUS"]),
    ("reset_clock.sv", "bad_reset_cross", ["RST-CROSS"]),
    ("reset_clock.sv", "bad_reset_glitch", ["RST-GLITCH"]),
    ("reset_clock.sv", "bad_clock_gate", ["CLK-GATE"]),
    ("reset_clock.sv", "bad_decoded_clock", ["CLK-GATE"]),
    ("reset_clock.sv", "clock_mux", ["CDC-UNSYNC", "CLK-MUX"]),
]


@pytest.mark.parametrize("src,top", CLEAN, ids=[c[1] for c in CLEAN])
def test_clean_designs_have_no_findings(check, src, top):
    res = check(src, top)
    assert rules(res) == [], [f.message for f in res.findings]


@pytest.mark.parametrize("src,top,expected", BROKEN, ids=[b[1] for b in BROKEN])
def test_broken_designs_are_reported(check, src, top, expected):
    res = check(src, top)
    assert rules(res) == expected, [f.message for f in res.findings]


def status(res):
    return sorted((c.src, c.dst, c.status) for c in res.crossings)


def test_synchronizer_is_listed_as_crossing(check):
    res = check("cdc.sv", "ok_sync2")
    assert status(res) == [("a_q", "u_sync.meta", "synchronized")]
    assert set(res.domains) == {"clk_a", "clk_b"}


def test_unsync_names_both_ends(check):
    res = check("cdc.sv", "bad_unsync")
    (f,) = [f for f in res.findings if f.rule == "CDC-UNSYNC"]
    assert (f.src, f.dst, f.src_domain, f.dst_domain) == ("a_q", "q", "clk_a", "clk_b")
    assert f.dst_loc.endswith("cdc.sv:%d" % line_of("cdc.sv", "always_ff @(posedge clk_b) q <= a_q;"))


def test_three_domains_only_bad_pair_reported(check):
    res = check("cdc.sv", "mixed_three_domains")
    errs = [f for f in res.findings if f.severity == "error"]
    assert [(f.src, f.dst_domain) for f in errs] == [("b_s2", "clk_c")]


def test_handshake_data_is_qualified(check):
    res = check("cdc.sv", "ok_handshake")
    st = {(c.src, c.dst): c.status for c in res.crossings}
    assert st[("data_a", "dout")] == "qualified"
    assert st[("req_a", "req_s1")] == "synchronized"
    assert st[("ack_b", "ack_s1")] == "synchronized"


def test_gray_bus_is_recognised(check):
    res = check("cdc.sv", "ok_gray_bus")
    (c,) = res.crossings
    assert c.status == "gray" and "proven over 16 reachable values" in c.detail


def test_fifo_crossings(check):
    res = check("fifo.sv", "async_fifo")
    st = {(c.src, c.dst): c.status for c in res.crossings}
    assert st == {("wgray", "wgray_r1"): "gray", ("rgray", "rgray_w1"): "gray"}
    res = check("fifo.sv", "async_fifo_regout")
    st = {(c.src, c.dst): c.status for c in res.crossings}
    assert st[("memory u_fifo.mem", "rdata_q")] == "qualified"


def test_divided_clock_shares_domain(check):
    res = check("cdc.sv", "ok_divided_clock")
    assert list(res.domains) == ["clk"]
    assert res.domains["clk"]["derived_clocks"] == ["div2"]
    assert res.crossings == []


def test_declared_synchronous_clocks(check):
    res = check("cdc.sv", "bad_unsync", synchronous=[["clk_a", "clk_b"]])
    assert rules(res) == []


def test_min_stages(check):
    assert rules(check("cdc.sv", "ok_sync_reset", min_stages=3)) == ["CDC-UNSYNC"]
    # ok_sync2 registers the synchronizer output once more: three flops in a row
    assert rules(check("cdc.sv", "ok_sync2", min_stages=3)) == []


def test_input_domain_declaration(check):
    res = check("cdc.sv", "port_two_domains", inputs={"d": "clk_a"})
    assert rules(res) == ["CDC-UNSYNC"]
    (f,) = [f for f in res.findings if f.rule == "CDC-UNSYNC"]
    assert (f.src, f.dst) == ("d", "qb")


def test_static_signal_is_ignored(check):
    assert rules(check("cdc.sv", "bad_unsync", static=["a_q"])) == []


def test_clock_mux_resolved_by_constant(check):
    res = check("reset_clock.sv", "clock_mux", constants={"sel": 0})
    assert rules(res) == []
    assert list(res.domains) == ["clk_a"]
    res = check("reset_clock.sv", "clock_mux", constants={"sel": 1})
    assert rules(res) == ["CDC-UNSYNC"]


def test_external_reset_is_a_note_only(check):
    res = check("fifo.sv", "async_fifo")
    assert "RST-UNSYNC" in rules(res, "info")
    # a two-flop chain is safe however its reset is released
    res = check("cdc.sv", "ok_sync_reset")
    assert rules(res, "info") == []


def test_declared_reset_domain(check):
    res = check("fifo.sv", "async_fifo", resets={"wrst_n": "wclk", "rrst_n": "rclk"})
    assert rules(res, "info") == []
    res = check("fifo.sv", "async_fifo", resets={"wrst_n": "rclk", "rrst_n": "rclk"})
    assert rules(res, "info") == ["RST-CROSS"]


def test_blackbox_clock_is_its_own_domain(check):
    res = check("reset_clock.sv", "pll_blackbox_user")
    assert len(res.domains) == 2
    assert rules(res) == ["CDC-UNSYNC"]
    assert any("black-box" in n for n in res.notes)


def test_verilog_frontend_agrees(check):
    for top, expected in (("ok_sync2", []), ("bad_bus", ["CDC-BUS"]), ("bad_glitch", ["CDC-GLITCH"])):
        assert rules(check("cdc.sv", top, frontend="verilog")) == expected


def line_of(fname, text):
    import os
    from conftest import DESIGNS
    with open(os.path.join(DESIGNS, fname), encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if text in line:
                return n
    raise AssertionError(text)
