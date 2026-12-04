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


_LEAKS = [
    ("macro-include", "`define INC(f) `include `\"f`\"\n"
     "module leak(input logic clk, output logic q);\n  `INC(sec/.env) u_x(.clk(clk));\n"
     "  assign q = clk;\nendmodule\n"),
    ("string-comment", 'module leak(input logic clk, output logic q);\n  localparam string S = "/*";\n'
     '`include "sec/.env"\n  // */\n  assign q = clk;\nendmodule\n'),
    ("computed-readmem", 'module leak(input logic clk, output logic [31:0] q);\n  logic [31:0] m [0:1];\n'
     '  initial $readmemh({"se", "c/data.hex"}, m);\n  assign q = m[0];\nendmodule\n'),
]


def _leak_design(tmp_path, source):
    sec = tmp_path / "sec"
    sec.mkdir()
    (sec / ".env").write_text("ghp_SECRETTOKEN123\n")
    (sec / "data.hex").write_text("deadbeef\n12345678\n")
    src = tmp_path / "leak.sv"
    # The computed memory path is absolute, split in two so no single literal names it.
    hexpath = str(sec / "data.hex").replace("\\", "/")
    src.write_text(source.replace('{"se", "c/data.hex"}', '{"%s", "%s"}' % (hexpath[:4], hexpath[4:])))
    return str(src)


def _seen_by_yosys(work):
    """The secret's text in the netlist, or memory-init bits loaded from a file."""
    p = os.path.join(work, "out.json")
    if not os.path.exists(p):
        return False
    text = open(p, encoding="utf-8").read()
    if "ghp_SECRETTOKEN123" in text:
        return True
    import json
    for module in json.loads(text)["modules"].values():
        for cell in module["cells"].values():
            if cell["type"].startswith("$meminit") and "1" in cell["connections"].get("DATA", []):
                return True
    return False


@pytest.mark.parametrize("name, source", _LEAKS)
@pytest.mark.parametrize("frontend", ["slang", "verilog"])
def test_isolated_yosys_sees_only_the_admitted_files(tmp_path, name, source, frontend):
    src = _leak_design(tmp_path, source)
    work = str(tmp_path / "work")
    try:
        check(files=[src], top="leak", frontend=frontend, isolated=True, keep_dir=work)
    except FrontendError as exc:
        assert "ghp_SECRETTOKEN123" not in exc.log
    assert not _seen_by_yosys(work)
    assert not (tmp_path / "work" / "fs").joinpath("x").exists()
    copies = [os.path.join(dp, f) for dp, _, fs in os.walk(os.path.join(work, "fs")) for f in fs]
    assert all(os.path.basename(c) == "leak.sv" for c in copies)


def test_without_isolation_the_computed_memory_file_is_read():
    # The same design read normally does pick up the file, so the test above
    # is checking a real read path.  Kept out of /tmp, which the WebAssembly
    # Yosys reads through copies.
    import pathlib
    import tempfile
    from conftest import CACHE
    if os.name != "nt" and os.path.abspath(CACHE).startswith("/tmp/"):
        pytest.skip("the checkout is under /tmp, which this test needs to avoid")
    os.makedirs(CACHE, exist_ok=True)
    base = pathlib.Path(tempfile.mkdtemp(dir=CACHE))
    try:
        src = _leak_design(base, _LEAKS[2][1])
        work = str(base / "work")
        check(files=[src], top="leak", frontend="verilog", keep_dir=work)
        assert _seen_by_yosys(work)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_the_demo_reports_both_seeded_mistakes():
    demo = os.path.join(os.path.dirname(DESIGNS), "..", "examples", "demo.sv")
    result = check(files=[demo], top="demo")
    assert {"CDC-BUS", "CDC-UNSYNC"} <= {f.rule for f in result.findings}


def test_design_reads_admits_each_file_before_opening_it(tmp_path, monkeypatch):
    (tmp_path / "secret.vh").write_text("x\n")
    top = tmp_path / "top.sv"
    top.write_text('`include "secret.vh"\nmodule top; endmodule\n')
    opened = []
    real_open = open

    def spy(path, *a, **k):
        opened.append(os.path.basename(str(path)))
        return real_open(path, *a, **k)
    monkeypatch.setattr("builtins.open", spy)

    def admit(path):
        if path.endswith("secret.vh"):
            raise ValueError("refused")
    with pytest.raises(ValueError, match="refused"):
        design_reads([str(top)], [], admit=admit)
    assert "secret.vh" not in opened


def test_design_reads_refuses_oversized_files(tmp_path):
    big = tmp_path / "big.sv"
    big.write_text("x" * 2048)
    with pytest.raises(FrontendError, match="larger than"):
        design_reads([str(big)], [], max_bytes=1024)


def test_sdc_comment_handling_stays_linear():
    import time
    from clockcross.sdc import _split_commands
    start = time.monotonic()
    _split_commands("x" + "#" * 400_000)
    assert time.monotonic() - start < 5


def test_a_file_first_seen_as_a_string_is_still_scanned_for_includes(tmp_path):
    (tmp_path / "defs.svh").write_text("`define X 1\n")
    (tmp_path / "b.sv").write_text('`include "defs.svh"\nmodule b; endmodule\n')
    (tmp_path / "a.sv").write_text('module a; localparam string S = "b.sv"; endmodule\n')
    reads = design_reads([str(tmp_path / "a.sv"), str(tmp_path / "b.sv")], [])
    assert str(tmp_path / "defs.svh") in reads


def test_isolated_env_keeps_the_architecture_wasmtime_needs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROCESSOR_ARCHITECTURE", "AMD64")
    assert frontend._isolated_env(str(tmp_path))["PROCESSOR_ARCHITECTURE"] == "AMD64"


def test_an_isolated_run_of_a_normal_design_succeeds(tmp_path):
    # The leak tests accept a failed run, so check that the sandbox reads a design at all.
    result = check(files=[os.path.join(DESIGNS, "cdc.sv")], top="bad_bus", isolated=True,
                   keep_dir=str(tmp_path / "work"))
    assert "CDC-BUS" in {f.rule for f in result.findings}


@pytest.mark.skipif(os.name == "nt", reason="the /tmp mount is a POSIX path")
def test_a_design_under_tmp_is_read_with_the_webassembly_yosys(monkeypatch):
    import tempfile
    monkeypatch.delenv("CLOCKCROSS_YOSYS", raising=False)
    monkeypatch.setattr(frontend, "_which_on_path", lambda name: None)
    d = tempfile.mkdtemp(dir="/tmp")
    try:
        src = os.path.join(d, "cdc.sv")
        shutil.copy(os.path.join(DESIGNS, "cdc.sv"), src)
        result = check(files=[src], top="bad_bus", keep_dir=os.path.join(d, "work"))
        assert any(f.rule == "CDC-BUS" for f in result.findings)
        assert any(os.path.basename(d) in f.src_loc + f.dst_loc for f in result.findings)
    finally:
        shutil.rmtree(d, ignore_errors=True)
