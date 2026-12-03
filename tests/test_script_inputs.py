import os
import shutil

import pytest

from clockcross.api import check
from clockcross.frontend import FrontendError
from conftest import DESIGNS


@pytest.mark.parametrize("field, value", [
    ("top", "bad_bus; tee -q -o injected.txt log x"),
    ("top", "bad_bus\nlog x"),
    ("defines", {"WIDTH": "8;log x"}),
    ("defines", {"A B": "1"}),
    ("parameters", {"W": "8 x"}),
    ("parameters", {"W;log": "8"}),
])
def test_script_inputs_cannot_add_yosys_commands(tmp_path, monkeypatch, field, value):
    monkeypatch.chdir(tmp_path)
    args = {"files": [os.path.join(DESIGNS, "cdc.sv")], "top": "bad_bus"}
    args[field] = value
    with pytest.raises(FrontendError, match="identifier|contains"):
        check(**args)
    assert not (tmp_path / "injected.txt").exists()


def test_a_path_with_a_command_separator_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    odd = tmp_path / "a;tee -o injected.txt log x.sv"
    try:
        shutil.copy(os.path.join(DESIGNS, "cdc.sv"), odd)
    except OSError:
        pytest.skip("file system does not allow ';' in names")
    with pytest.raises(FrontendError, match="contains"):
        check(files=[str(odd)], top="bad_bus")
    assert not (tmp_path / "injected.txt").exists()


def test_ordinary_values_still_reach_yosys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    res = check(files=[os.path.join(DESIGNS, "cdc.sv")], top="bad_bus",
                defines={"UNUSED_DEFINE": "8'hFF"})
    assert any(f.rule == "CDC-BUS" for f in res.findings)
