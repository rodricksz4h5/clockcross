import pytest

from conftest import rules

PROVEN = ["gray_johnson", "gray_lookup", "gray_reflected_mod6", "gray_sync_reset"]
REFUTED = {
    "notgray_onehot": "from 001 to 010",
    "notgray_loadable": "in one clock",
    "notgray_bad_wrap": "from 111 to 000",
}


@pytest.mark.parametrize("top", PROVEN)
def test_one_bit_per_clock_is_proven(check, top):
    res = check("gray.sv", top)
    assert rules(res) == [], [f.message for f in res.findings]
    (c,) = res.crossings
    assert c.status == "gray"
    assert "proven over" in c.detail


@pytest.mark.parametrize("top", sorted(REFUTED))
def test_multi_bit_change_is_refuted_with_an_example(check, top):
    res = check("gray.sv", top)
    assert rules(res) == ["CDC-BUS"]
    (f,) = [f for f in res.findings if f.rule == "CDC-BUS"]
    assert REFUTED[top] in f.message, f.message


def test_step_logic_too_wide_to_enumerate(check):
    res = check("gray.sv", "gray_wide_enable")
    assert rules(res) == [], [f.message for f in res.findings]
    (c,) = res.crossings
    assert c.status == "gray" and "proven over 16" in c.detail
    res = check("gray.sv", "notgray_wide_enable")
    assert rules(res) == ["CDC-BUS"]


def test_reachable_values_are_counted(check):
    res = check("gray.sv", "gray_reflected_mod6")
    assert "proven over 6 reachable values" in res.crossings[0].detail
    res = check("gray.sv", "gray_johnson")
    assert "proven over 6 reachable values" in res.crossings[0].detail


def test_synchronous_reset_is_found(check):
    res = check("gray.sv", "gray_sync_reset")
    assert "treating srst as reset" in res.crossings[0].detail


def test_textbook_fifo_pointers_are_proven(check):
    res = check("fifo.sv", "async_fifo")
    assert all("proven over 16 reachable values" in c.detail for c in res.crossings)
    # a deeper FIFO has more states than fit, and falls back to structure
    res = check("fifo.sv", "async_fifo", parameters={"AW": "12"})
    assert rules(res) == []
    assert all(c.status == "gray" for c in res.crossings)
