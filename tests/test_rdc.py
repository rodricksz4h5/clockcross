import json

import pytest

from clockcross.cli import main
from clockcross.config import ConfigError, load_config
from conftest import netlist_path, rules

CLEAN = [
    "ok_rdc_separate",
    "ok_rdc_synchronized",
    "ok_rdc_same_root",
    "ok_rdc_unreset_contained",
    "ok_rdc_other_clock",
]

BROKEN = [
    ("bad_rdc_direct", "RDC-CROSS", "a_q", "q"),
    ("bad_rdc_sync_with_logic", "RDC-CROSS", "a_q", "m1"),
    ("bad_rdc_soft_reset", "RDC-CROSS", "core_q", "busy"),
    ("bad_rdc_through_unreset", "RDC-NORESET", "a_q", "hold"),
    ("bad_rdc_memory", "RDC-NORESET", "we_q", "memory mem"),
]


def rdc(res):
    return sorted((f.rule, f.src, f.dst) for f in res.findings if f.rule.startswith("RDC-"))


@pytest.mark.parametrize("top", CLEAN)
def test_safe_reset_structures_are_quiet(check, top):
    res = check("rdc.sv", top)
    assert rules(res) == [], [f.message for f in res.findings]


@pytest.mark.parametrize("top,rule,src,dst", BROKEN, ids=[b[0] for b in BROKEN])
def test_reset_crossings_are_reported(check, top, rule, src, dst):
    res = check("rdc.sv", top)
    assert (rule, src, dst) in rdc(res), [f.message for f in res.findings]


def test_reset_domains_are_listed(check):
    res = check("rdc.sv", "bad_rdc_direct")
    assert res.reset_domains == {"rst_a_n": {"flops": 1, "clocks": ["clk"]},
                                 "rst_b_n": {"flops": 1, "clocks": ["clk"]}}
    (c,) = res.reset_crossings
    assert (c.src, c.dst, c.src_domain, c.dst_domain, c.status) == \
        ("a_q", "q", "rst_a_n", "rst_b_n", "violation")


def test_reset_synchronizer_keeps_the_domain_of_its_input(check):
    res = check("rdc.sv", "ok_rdc_same_root")
    assert list(res.reset_domains) == ["rst_n"]
    assert res.reset_domains["rst_n"]["flops"] == 4


def test_synchronized_reset_crossing_is_listed_as_safe(check):
    res = check("rdc.sv", "ok_rdc_synchronized")
    assert [(c.src, c.dst, c.status) for c in res.reset_crossings] == \
        [("a_q", "m1", "synchronized")]


def test_soft_reset_only_crosses_on_the_way_out(check):
    # por_n also holds the block that soft_q resets, so por -> block is safe
    res = check("rdc.sv", "bad_rdc_soft_reset")
    assert rdc(res) == [("RDC-CROSS", "core_q", "busy")]
    res = check("rdc.sv", "ok_rdc_soft_reset")
    assert rdc(res) == []


def test_reset_order_makes_the_inward_path_safe(check):
    res = check("rdc.sv", "rdc_ordered")
    assert rdc(res) == [("RDC-CROSS", "a_q", "q_sys"), ("RDC-CROSS", "q_sys", "q_por")]
    # sys_rst_n is asserted whenever por_n is: only the way out is left
    res = check("rdc.sv", "rdc_ordered", reset_order=[["por_n", "sys_rst_n"]])
    assert rdc(res) == [("RDC-CROSS", "q_sys", "q_por")]
    assert [(c.src, c.dst, c.status) for c in res.reset_crossings if c.status == "declared"] == \
        [("a_q", "q_sys", "declared")]
    # declared the wrong way round, it is the other path that is accepted
    res = check("rdc.sv", "rdc_ordered", reset_order=[["sys_rst_n", "por_n"]])
    assert rdc(res) == [("RDC-CROSS", "a_q", "q_sys")]
    res = check("rdc.sv", "rdc_ordered", reset_order=[["por_n", "nope"]])
    assert any("'nope' not found" in n for n in res.notes)


def test_scan_mux_resolved_by_a_constant(check):
    res = check("rdc.sv", "rdc_scan_mux")
    assert rdc(res) == [("RDC-CROSS", "a_q", "q")]
    res = check("rdc.sv", "rdc_scan_mux", constants={"scan_mode": 0})
    assert rules(res) == [] and list(res.reset_domains) == ["rst_n"]


def test_scan_mux_built_from_gates_and_a_decoded_bus(check):
    # the select is a 4-bit code compared with a constant, as in OpenTitan
    res = check("rdc.sv", "rdc_scan_decode")
    assert rdc(res) == [("RDC-CROSS", "a_q", "q")]
    res = check("rdc.sv", "rdc_scan_decode", constants={"scan_mode": 9})
    assert rules(res) == [] and list(res.reset_domains) == ["rst_n"]
    res = check("rdc.sv", "rdc_scan_decode", constants={"scan_mode": 6})
    assert rdc(res) == [("RDC-CROSS", "a_q", "q")]
    assert set(res.reset_domains) == {"rst_n", "scan_rst_n"}


def test_resets_declared_to_assert_together(check):
    res = check("rdc.sv", "bad_rdc_direct", reset_groups=[["rst_a_n", "rst_b_n"]])
    assert rdc(res) == []
    assert [(c.src, c.dst, c.status) for c in res.reset_crossings] == [("a_q", "q", "declared")]
    res = check("rdc.sv", "rdc_ordered", reset_groups=[["sys_rst_n", "por_n"]])
    assert rdc(res) == []


def test_reset_that_asserts_with_the_clock_stopped(check):
    res = check("rdc.sv", "bad_rdc_direct", quiet_resets=["rst_a_n"])
    assert rdc(res) == []
    res = check("rdc.sv", "bad_rdc_direct", quiet_resets=["rst_b_n"])
    assert rdc(res) == [("RDC-CROSS", "a_q", "q")]


def test_static_source_is_not_a_reset_crossing(check):
    res = check("rdc.sv", "bad_rdc_direct", static=["a_q"])
    assert rdc(res) == []


def test_existing_designs_have_no_reset_crossings(check):
    for src, top in [("fifo.sv", "async_fifo"), ("cdc.sv", "ok_handshake"),
                     ("reset_clock.sv", "ok_reset_cross_synced")]:
        res = check(src, top)
        assert rdc(res) == [] and not res.reset_crossings, top


def test_command_line_and_reports(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    nl = netlist_path(["rdc.sv"], "rdc_ordered")
    assert main([nl, "--no-color"]) == 1
    out = capsys.readouterr().out
    assert "Reset domains (2)" in out and "Reset crossings (2)" in out
    assert "por_n -> sys_rst_n  (1 violation)" in out
    assert main([nl, "--reset-order", "por_n,sys_rst_n", "-f", "json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert set(doc["reset_domains"]) == {"por_n", "sys_rst_n"}
    assert sorted(c["status"] for c in doc["reset_crossings"]) == ["declared", "violation"]
    assert [f["rule"] for f in doc["findings"] if f["severity"] == "error"] == ["RDC-CROSS"]
    assert main([nl, "--reset-order", "por_n"]) == 2
    assert "two or more resets" in capsys.readouterr().err


def test_reset_order_in_the_project_file(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('reset_order = [["por_n", "sys_rst_n", "blk_rst_n"]]\n')
    assert load_config(str(p)).options.reset_order == [["por_n", "sys_rst_n", "blk_rst_n"]]
    p.write_text('reset_order = ["por_n", "sys_rst_n"]\n')
    with pytest.raises(ConfigError, match="list of lists"):
        load_config(str(p))


def test_a_waiver_covers_a_reset_crossing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    nl = netlist_path(["rdc.sv"], "bad_rdc_direct")
    (tmp_path / "clockcross.toml").write_text(
        'files = ["%s"]\n[[waive]]\nrule = "RDC-CROSS"\nfrom = "a_q"\nto = "q"\n'
        'reason = "rst_a_n is only pulsed while the clock is stopped"\n' % nl.replace("\\", "/"))
    assert main(["--no-color"]) == 0
    assert "1 waived" in capsys.readouterr().out
