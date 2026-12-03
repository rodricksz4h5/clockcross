import os
import tempfile

import pytest

from clockcross.api import check
from clockcross.config import ConfigError, load_config
from conftest import DESIGNS, netlist_path


def test_check_reads_sources_and_removes_its_work_directory(tmp_path, monkeypatch):
    work_root = tmp_path / "tmp"
    work_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(work_root))
    res = check(files=[os.path.join(DESIGNS, "cdc.sv")], top="bad_bus")
    assert [f.rule for f in res.findings if f.severity == "error"] == ["CDC-BUS"]
    assert list(work_root.iterdir()) == []


def test_check_applies_a_project_file_and_its_waivers(tmp_path):
    nl = netlist_path(["cdc.sv"], "bad_unsync")
    cfg_path = tmp_path / "clockcross.toml"
    cfg_path.write_text(
        f'files = ["{nl.replace(os.sep, "/")}"]\n'
        '[[waive]]\nrule = "CDC-UNSYNC"\nreason = "reviewed"\n')
    res = check(load_config(str(cfg_path)))
    unsync = [f for f in res.findings if f.rule == "CDC-UNSYNC"]
    assert unsync and all(f.waived for f in unsync)


def test_check_needs_inputs_and_a_top_for_sources():
    with pytest.raises(ConfigError, match="no input files"):
        check()
    with pytest.raises(ConfigError, match="top module is required"):
        check(files=[os.path.join(DESIGNS, "cdc.sv")])
