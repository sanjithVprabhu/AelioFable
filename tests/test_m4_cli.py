"""M4 tests: CLI end-to-end, report/engine cannot drift, cold-start UX, perf."""
import re
import time

import pytest

from aelio.cli import main
from aelio.events import abstract, flatten
from aelio.synth import generate, to_otlp_docs, write_otlp
from aelio.variants import variant_table


@pytest.fixture(scope="module")
def trace_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("traces")
    cases, _ = generate(1000, seed=42)
    write_otlp(cases, str(d))
    return d


def test_cli_e2e_report_matches_pipeline(trace_dir, tmp_path, capsys):
    out = tmp_path / "report.html"
    rc = main(["analyze", str(trace_dir), "--spec", "constraints_schema/support-agent.yaml",
               "--report", str(out), "--xes", str(tmp_path / "log.xes")])
    assert rc == 0
    html = out.read_text()

    # report numbers must equal the pipeline's own numbers
    cases, _ = generate(1000, seed=42)
    events, _ = flatten(to_otlp_docs(cases))
    rows = variant_table(abstract(events), sort="spend")
    assert f"{len(rows)}" in html
    top = rows[0]
    assert f"<b>{top.variant_id}</b>" in html
    assert f"{top.n:,}" in html
    assert "VIOLATED R-01" in capsys.readouterr().out
    assert (tmp_path / "log.xes").exists()


def test_report_shows_violations_and_mined_rules(trace_dir, tmp_path):
    out = tmp_path / "r.html"
    assert main(["analyze", str(trace_dir), "--spec",
                 "constraints_schema/support-agent.yaml", "--report", str(out)]) == 0
    html = out.read_text()
    assert "Divergence: declared vs observed" in html
    assert "verify_eligibility before issue_refund" in html
    assert "Mined from your log" in html
    assert re.search(r"t-critical", html), "violated rules must be visually flagged"


def test_cold_start_empty_folder(tmp_path, capsys):
    rc = main(["analyze", str(tmp_path)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "no usable OTLP trace files" in err and "hint:" in err


def test_garbage_folder_does_not_crash(tmp_path, capsys):
    (tmp_path / "junk.json").write_text("{broken")
    cases, _ = generate(20, seed=9)
    write_otlp(cases, str(tmp_path))
    rc = main(["analyze", str(tmp_path)])
    assert rc == 0
    assert "skipped 1 unreadable files" in capsys.readouterr().err


def test_broken_spec_is_a_readable_error(trace_dir, tmp_path, capsys):
    bad = tmp_path / "bad.yaml"
    bad.write_text("constraints:\n - id: X\n   type: precedence\n")
    rc = main(["analyze", str(trace_dir), "--spec", str(bad)])
    assert rc == 2
    assert "needs `require`" in capsys.readouterr().err


def test_generate_subcommand(tmp_path):
    assert main(["generate", "--out", str(tmp_path / "demo"), "-n", "50"]) == 0
    assert main(["analyze", str(tmp_path / "demo")]) == 0


def test_perf_smoke_5k_cases_under_ceiling():
    t0 = time.time()
    cases, _ = generate(5000, seed=1)
    events, _ = flatten(to_otlp_docs(cases))
    variant_table(abstract(events))
    assert time.time() - t0 < 30, "pipeline perf regression: 5k cases must stay laptop-fast"
