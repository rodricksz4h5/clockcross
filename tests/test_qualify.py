import pytest

from conftest import rules


@pytest.mark.parametrize("top", ["ok_handshake_decode", "ok_data_under_pointer"])
def test_real_qualifiers_are_accepted(check, top):
    res = check("qualify.sv", top)
    assert rules(res) == [], [f.message for f in res.findings]
    assert "CDC-QUALIFIED" in rules(res, "info")


def test_command_under_handshake_is_qualified(check):
    res = check("qualify.sv", "ok_handshake_decode")
    st = {c.src: c.status for c in res.crossings}
    assert st["cmd_a"] == "qualified" and st["data_a"] == "qualified"


def test_pointer_does_not_qualify_a_raw_control(check):
    res = check("qualify.sv", "bad_control_under_pointer")
    errs = [(f.rule, f.src, f.dst) for f in res.findings if f.severity == "error"]
    assert errs == [("CDC-UNSYNC", "flag_a", "toggled")]


def test_sibling_bits_do_not_qualify_each_other(check):
    res = check("qualify.sv", "bad_sibling_qualifier")
    errs = [(f.rule, f.src, f.dst) for f in res.findings if f.severity == "error"]
    assert ("CDC-UNSYNC", "gray_a[0]", "q") in errs


def test_synchronized_reset_is_not_a_qualifier(check):
    res = check("qualify.sv", "bad_reset_as_qualifier")
    errs = [(f.rule, f.src, f.dst) for f in res.findings if f.severity == "error"]
    assert errs == [("CDC-UNSYNC", "data_a", "dout")]


def test_bus_used_only_as_a_condition_is_still_a_bus(check):
    res = check("qualify.sv", "bad_bus_flag_only")
    assert rules(res) == ["CDC-BUS"]
    (f,) = [f for f in res.findings if f.rule == "CDC-BUS"]
    assert f.src == "cnt_a" and "not Gray coded" in f.message
