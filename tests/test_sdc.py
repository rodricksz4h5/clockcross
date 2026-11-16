from clockcross.analysis import Options
from clockcross.sdc import parse_sdc

from conftest import rules


def opts_from(text):
    sdc = parse_sdc(text)
    return dict(clocks=dict(sdc.clocks), sdc_clocks=set(sdc.clocks),
                async_pairs=set(sdc.async_pairs), exclusive_pairs=set(sdc.exclusive_pairs),
                inputs=dict(sdc.inputs), constants=dict(sdc.constants))


def test_parse_basic_commands():
    sdc = parse_sdc("""
        # two clocks
        set period 10.0
        create_clock -name clk_a -period $period [get_ports clk_a]
        create_clock -period 7 [get_ports {clk_b}] ; create_clock -name vclk -period 5
        create_generated_clock -name clk_div -source [get_ports clk_a] -divide_by 2 \\
            [get_pins u_div/q]
        set_clock_groups -asynchronous -group {clk_a clk_div} -group [get_clocks clk_b]
        set_input_delay -clock clk_a -max 2.0 [get_ports {din[*] valid}]
        set_case_analysis 0 [get_ports scan_mode]
        set_max_delay 3 -from [get_pins a/b] -to [get_pins c/d]
    """)
    assert sdc.clocks == {"clk_a": "clk_a", "clk_b": "clk_b", "vclk": "", "clk_div": "u_div.q"}
    assert sdc.async_pairs == {frozenset(("clk_a", "clk_b")), frozenset(("clk_div", "clk_b"))}
    assert sdc.inputs == {"din[*]": "clk_a", "valid": "clk_a"}
    assert sdc.constants == {"scan_mode": 0}
    assert any("set_max_delay" in n for n in sdc.notes)


def test_single_group_is_async_to_all_others():
    sdc = parse_sdc("""
        create_clock -name a -period 1 [get_ports a]
        create_clock -name b -period 1 [get_ports b]
        create_clock -name c -period 1 [get_ports c]
        set_clock_groups -asynchronous -group a
    """)
    assert sdc.async_pairs == {frozenset(("a", "b")), frozenset(("a", "c"))}


def test_false_path_between_clocks_means_async():
    sdc = parse_sdc("""
        create_clock -name a -period 1 [get_ports a]
        create_clock -name b -period 1 [get_ports b]
        set_false_path -from [get_clocks a] -to [get_clocks b]
    """)
    assert sdc.async_pairs == {frozenset(("a", "b"))}


def test_sdc_clocks_are_related_unless_separated(check):
    related = """
        create_clock -name clk_a -period 10 [get_ports clk_a]
        create_clock -name clk_b -period 5 [get_ports clk_b]
    """
    assert rules(check("cdc.sv", "bad_unsync", **opts_from(related))) == []
    separated = related + "set_clock_groups -asynchronous -group clk_a -group clk_b\n"
    assert rules(check("cdc.sv", "bad_unsync", **opts_from(separated))) == ["CDC-UNSYNC"]


def test_unconstrained_clock_stays_asynchronous(check):
    only_a = "create_clock -name clk_a -period 10 [get_ports clk_a]\n"
    assert rules(check("cdc.sv", "bad_unsync", **opts_from(only_a))) == ["CDC-UNSYNC"]


def test_sdc_input_delay_and_case_analysis(check):
    text = """
        create_clock -name clk_a -period 10 [get_ports clk_a]
        create_clock -name clk_b -period 5 [get_ports clk_b]
        set_clock_groups -asynchronous -group clk_a -group clk_b
        set_input_delay -clock clk_a 1.0 [get_ports d]
    """
    res = check("cdc.sv", "port_two_domains", **opts_from(text))
    assert rules(res) == ["CDC-UNSYNC"]
    mux = """
        create_clock -name clk_a -period 10 [get_ports clk_a]
        create_clock -name clk_b -period 5 [get_ports clk_b]
        set_clock_groups -asynchronous -group clk_a -group clk_b
        set_case_analysis 0 [get_ports sel]
    """
    assert rules(check("reset_clock.sv", "clock_mux", **opts_from(mux))) == []
