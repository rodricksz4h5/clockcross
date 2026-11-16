import json
import os

import pytest

from clockcross.cli import main
from clockcross.config import ConfigError, load_config
from clockcross.frontend import prune_sources
from conftest import DESIGNS, netlist_path


@pytest.fixture()
def bad(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return netlist_path(["cdc.sv"], "bad_unsync")


@pytest.fixture()
def good(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return netlist_path(["cdc.sv"], "ok_sync2")


def test_exit_codes(good, bad, capsys):
    assert main([good, "--no-color"]) == 0
    assert "PASS" in capsys.readouterr().out
    assert main([bad, "--no-color"]) == 1
    out = capsys.readouterr().out
    assert "CDC-UNSYNC" in out and "FAIL" in out
    assert main([bad, "--fail-on", "never"]) == 0
    assert main(["no_such_file.json"]) == 2
    assert main([]) == 2


def test_fail_on_warning(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    nl = netlist_path(["cdc.sv"], "bad_fanout")
    assert main([nl]) == 0
    assert main([nl, "--fail-on", "warning"]) == 1


def test_from_source_files(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    src = os.path.join(DESIGNS, "cdc.sv")
    assert main([src, "--top", "bad_bus", "--no-color"]) == 1
    out = capsys.readouterr().out
    assert "CDC-BUS" in out and "cdc.sv:" in out
    assert main([src]) == 2                     # no --top
    assert "--top is required" in capsys.readouterr().err


def test_unreadable_source_reports_the_reader_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "broken.sv").write_text("module broken (input a; endmodule\n")
    assert main(["broken.sv", "--top", "broken"]) == 2
    assert "could not read the design" in capsys.readouterr().err


def test_json_report(bad, capsys):
    assert main([bad, "-f", "json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["tool"] == "clockcross" and doc["passed"] is False
    assert doc["summary"]["error"] == 1
    (f,) = [f for f in doc["findings"] if f["rule"] == "CDC-UNSYNC"]
    assert f["from"] == "a_q" and f["to"] == "q"
    assert set(doc["domains"]) == {"clk_a", "clk_b"}


def test_sarif_report(bad, tmp_path):
    out = tmp_path / "r.sarif"
    assert main([bad, "-f", "sarif", "-o", str(out)]) == 1
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["version"] == "2.1.0"
    run = doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "clockcross"
    ids = {r["id"] for r in run["tool"]["driver"]["rules"]}
    res = [r for r in run["results"] if r["ruleId"] == "CDC-UNSYNC"]
    assert len(res) == 1 and res[0]["ruleId"] in ids and res[0]["level"] == "error"
    loc = res[0]["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"].endswith("cdc.sv")
    assert loc["region"]["startLine"] > 0


def test_command_line_declarations(bad, capsys):
    assert main([bad, "--sync", "clk_a,clk_b"]) == 0
    assert main([bad, "--static", "a_q"]) == 0
    assert main([bad, "--const", "a_q=2"]) == 2
    assert "must be 0 or 1" in capsys.readouterr().err


def test_project_file_and_waivers(bad, tmp_path, capsys):
    cfg = tmp_path / "clockcross.toml"
    cfg.write_text(f'''
files = ["{bad.replace(os.sep, "/")}"]
fail_on = "error"

[[waive]]
rule = "CDC-UNSYNC"
from = "a_q"
to = "q"
reason = "a_q is written once before clk_b starts"

[[waive]]
rule = "CDC-BUS"
reason = "left over from an older revision"
''')
    assert main(["--no-color"]) == 0            # picked up from the working directory
    out = capsys.readouterr().out
    assert "1 waived" in out and "waiver matched nothing" in out
    assert main(["--no-color", "--show-waived"]) == 0
    assert "written once before clk_b starts" in capsys.readouterr().out


def test_project_file_errors(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[[waive]]\nrule = "CDC-UNSYNC"\n')
    with pytest.raises(ConfigError, match="needs a reason"):
        load_config(str(p))
    p.write_text('tops = "x"\n')
    with pytest.raises(ConfigError, match="unknown key"):
        load_config(str(p))
    p.write_text('[options]\nmin_sync_stages = 0\n')
    with pytest.raises(ConfigError, match="at least 1"):
        load_config(str(p))
    p.write_text('top = "t"\nfiles = ["rtl/a.sv"]\nsdc = "c.sdc"\n[clocks]\nfast = "pll.out"\n')
    cfg = load_config(str(p))
    assert cfg.files == [os.path.join(str(tmp_path), "rtl", "a.sv")]
    assert cfg.sdc == os.path.join(str(tmp_path), "c.sdc")
    assert cfg.options.clocks == {"fast": "pll.out"}


def test_unrelated_files_are_not_read(tmp_path):
    (tmp_path / "top.sv").write_text("module top; mid u(); endmodule\n")
    (tmp_path / "mid.sv").write_text("// leaf is mentioned in a comment only\n"
                                     "module mid; import pkg::*; endmodule\n")
    (tmp_path / "pkg.sv").write_text("package pkg; endpackage\n")
    (tmp_path / "leaf.sv").write_text("module leaf; VENDOR_PRIMITIVE u(); endmodule\n")
    (tmp_path / "defs.svh").write_text("`define WIDTH 8\n")
    files = [str(tmp_path / n) for n in ("leaf.sv", "pkg.sv", "mid.sv", "top.sv", "defs.svh")]
    kept = [os.path.basename(f) for f in prune_sources(files, "top")]
    assert kept == ["pkg.sv", "mid.sv", "top.sv", "defs.svh"]
    # an unknown top keeps everything, so the reader can report it
    assert prune_sources(files, "nope") == files


def test_git_link_stub_is_replaced_by_its_target(tmp_path, monkeypatch, capsys):
    # on Windows, Git checks a symbolic link out as a text file naming the target
    from clockcross.frontend import resolve_link_stubs
    monkeypatch.chdir(tmp_path)
    real = tmp_path / "real.sv"
    real.write_text(open(os.path.join(DESIGNS, "cdc.sv")).read())
    stub = tmp_path / "alias.sv"
    stub.write_text("real.sv")
    assert resolve_link_stubs([str(stub)]) == [str(real)]
    assert resolve_link_stubs([str(real), str(stub)]) == [str(real)]
    assert main([str(stub), str(real), "--top", "ok_sync2"]) == 0


def test_bus_constant_on_the_command_line(bad, capsys):
    assert main([bad, "--const", "a_q=0x1"]) == 0
    assert main([bad, "--const", "a_q=one"]) == 2
    assert "is not a number" in capsys.readouterr().err


def test_wildcards_are_expanded_without_a_shell(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    pattern = os.path.join(DESIGNS, "cd?.sv")
    assert main([pattern, "--top", "ok_sync2"]) == 0
    capsys.readouterr()
    (tmp_path / "clockcross.toml").write_text(
        'top = "bad_unsync"\nfiles = ["%s"]\n'
        % os.path.join(DESIGNS, "c*.sv").replace(os.sep, "/"))
    assert main([]) == 1
    capsys.readouterr()
    assert main(["nothing_here_*.sv", "--top", "x"]) == 2
    assert "no files match" in capsys.readouterr().err
