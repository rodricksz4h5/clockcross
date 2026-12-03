import os
import shutil
import sys
import threading

import pytest

from clockcross import frontend
from clockcross.api import check
from clockcross.frontend import FrontendError, Sources, design_reads
from clockcross.sdc import SdcError, load_sdc
from conftest import DESIGNS


def test_design_reads_follows_includes_and_literal_memory_files(tmp_path):
    inc = tmp_path / "inc"
    inc.mkdir()
    (inc / "a.vh").write_text('`include "b.vh"\n')
    (inc / "b.vh").write_text("localparam X = 1;\n")
    (tmp_path / "rom.hex").write_text("00\n")
    top = tmp_path / "top.sv"
    top.write_text('`include "a.vh"\n// `include "commented_out.vh"\n'
                   'module top; initial $readmemh("rom.hex", m); endmodule\n')
    reads = design_reads([str(top)], [str(inc)])
    assert reads[0] == str(top)
    assert set(reads) == {str(top), str(inc / "a.vh"), str(inc / "b.vh"), str(tmp_path / "rom.hex")}


def test_design_reads_counts_memory_files_named_through_parameters(tmp_path):
    (tmp_path / "init.mem").write_text("00\n")
    top = tmp_path / "top.sv"
    top.write_text('module top #(parameter F = "init.mem"); initial $readmemh(F, m); endmodule\n')
    assert set(design_reads([str(top)], [])) == {str(top), str(tmp_path / "init.mem")}


def test_design_reads_lists_every_candidate_and_refuses_macro_includes(tmp_path):
    (tmp_path / "x.vh").write_text("")
    inc = tmp_path / "inc"
    inc.mkdir()
    (inc / "x.vh").write_text("")
    top = tmp_path / "top.sv"
    top.write_text('`include "x.vh"\n`include "../outside.vh"\n')
    assert design_reads([str(top)], [str(inc)]) == [str(top), str(tmp_path / "x.vh"), str(inc / "x.vh")]
    top.write_text("`include `FILE\n")
    with pytest.raises(FrontendError, match="through a macro"):
        design_reads([str(top)], [])


def test_yosys_is_not_taken_from_the_working_directory(tmp_path, monkeypatch):
    exe = "yosys.exe" if os.name == "nt" else "yosys"
    fake = tmp_path / exe
    shutil.copy(sys.executable, fake)
    os.chmod(fake, 0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", os.path.dirname(sys.executable)]))
    assert frontend._which_on_path("yosys") is None
    monkeypatch.setenv("CLOCKCROSS_YOSYS", "yosys")
    with pytest.raises(FrontendError, match="absolute path"):
        frontend.yosys_command()


def test_isolated_runs_get_a_minimal_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_API_KEY", "do-not-pass")
    env = frontend._isolated_env(str(tmp_path))
    assert "SECRET_API_KEY" not in env
    assert env["TMP"] == env["TEMP"] == env["TMPDIR"] == str(tmp_path / "tmp")


@pytest.mark.parametrize("field, value", [
    ("defines", {"X": "${HOME}"}),
    ("parameters", {"W": "$(HOME)"}),
])
def test_dollar_signs_never_reach_the_command_file(tmp_path, monkeypatch, field, value):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FrontendError, match="'\\$'"):
        check(**{"files": [os.path.join(DESIGNS, "cdc.sv")], "top": "bad_bus", field: value})


def test_a_dollar_in_a_path_is_refused(tmp_path):
    src = Sources(files=[str(tmp_path / "a${NOPE}.v")], top="a")
    with pytest.raises(FrontendError, match="contains"):
        frontend.check_script_inputs(src)


def test_link_stubs_can_be_left_alone(tmp_path):
    real = tmp_path / "real.v"
    real.write_text("module real_mod; endmodule\n")
    stub = tmp_path / "stub.v"
    stub.write_text(str(real))
    assert frontend.resolve_link_stubs([str(stub)]) == [str(real)]
    src = Sources(files=[str(stub)], top="real_mod", resolve_links=False, frontend="verilog")
    with pytest.raises(FrontendError):
        frontend.synthesize(src, keep_dir=str(tmp_path / "work"))


def test_sdc_substitution_is_bounded(tmp_path):
    p = tmp_path / "bomb.sdc"
    p.write_text("set a xx\n" + "set a $a$a\n" * 40)
    with pytest.raises(SdcError, match="grows past"):
        load_sdc(str(p))


def test_sdc_unterminated_brace_does_not_hang():
    from clockcross.sdc import _Parser
    parser = _Parser.__new__(_Parser)
    parser.vars = {"b": "x"}
    done = []
    t = threading.Thread(target=lambda: done.append(parser._subst("a${b")), daemon=True)
    t.start()
    t.join(10)
    assert done == ["a${b"], "an unterminated ${ must be kept as text, not loop"
