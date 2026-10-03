"""Release evidence: source manifest, evidence capture and per-ID acceptance aggregation.

    python scripts/release_evidence.py manifest [--out FILE]
    python scripts/release_evidence.py run-suite  --evidence DIR [--python PY] [-- PYTEST ARGS]
    python scripts/release_evidence.py run-verify --evidence DIR --workspace W [--python PY]
    python scripts/release_evidence.py check      --evidence DIR [--map FILE]

`check` derives every required ID from the checklists (original M*, repair R*, F*,
U*, RU*; M6.10 is the optional live-provider item), looks each one up in the
evidence map, and resolves every reference against machine evidence produced
for the *current* source manifest: pytest JUnit results, the `aelio verify`
report, the clean-wheel smoke, the migration drill, the scale measurement and
the screenshot inspection log. A required ID with no map row, a referenced test
that did not run or was skipped, a failed artifact, or evidence recorded for a
different source digest makes the release incomplete and the exit code nonzero.
Checklist checkboxes are never read as evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MAP = os.path.join(ROOT, "docs", "release-evidence-map.json")
SOURCE_DIRS = ("aelio/", "aelio_gate/", "tests/", "scripts/", "examples/", "testdata/",
               "demo/", "constraints_schema/")
SOURCE_FILES = ("pyproject.toml", "constraints.txt", "constraints-acceptance.txt", "start.sh")
OPTIONAL_IDS = {"M6.10"}
LINT_PATHS = ("aelio", "aelio_gate", "tests", "examples", "scripts", "testdata/repairs")
ARTIFACTS = {"verify": "verify.json", "wheel": "wheel.json", "migration": "migration.json",
             "perf": "perf.json", "shot": "inspected.json", "suite": "suite.json",
             "walkthrough": "walkthrough.json"}


# -- source manifest ----------------------------------------------------------
def _listed(root: str) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=root,
                         capture_output=True, check=True).stdout.decode()
    return sorted(p for p in out.split("\0") if p)


def _included(path: str) -> bool:
    name = os.path.basename(path)
    if name.startswith(".env") or "__pycache__" in path or path.endswith((".sqlite", ".pyc")):
        return False
    return path in SOURCE_FILES or path.startswith(SOURCE_DIRS)


def source_manifest(root: str = ROOT) -> dict:
    """Content hashes of the code, tests, fixtures and pins under acceptance.

    Docs, reports, runtime workspaces, `.env` files and ignored output are
    excluded, so recording evidence never makes the evidence stale."""
    files = {}
    for rel in _listed(root):
        if not _included(rel):
            continue
        p = os.path.join(root, rel)
        if not os.path.isfile(p):
            continue
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        files[rel] = h.hexdigest()
    digest = hashlib.sha256("".join(f"{k}\0{v}\n" for k, v in files.items()).encode())
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                          text=True).stdout.strip() or None
    return {"digest": digest.hexdigest(), "files": len(files), "git_head": head,
            "scope": list(SOURCE_DIRS) + list(SOURCE_FILES), "hashes": files}


def _write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(path + ".tmp", path)


# -- evidence capture ---------------------------------------------------------
def junit_counts(path: str) -> dict:
    res = parse_junit(path)
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    for v in res.values():
        counts[v["status"]] += 1
    return counts


def _section(text: str, title: str) -> str:
    m = re.search(rf"=+ {re.escape(title)} =+\n(.*?)(?=\n=+ |\Z)", text, re.S)
    return m.group(1).strip() if m else ""


def run_suite(evidence: str, python: str, extra: list[str]) -> int:
    man = source_manifest()
    os.makedirs(evidence, exist_ok=True)
    junit = os.path.join(evidence, "junit.xml")
    log = os.path.join(evidence, "suite.log")
    cmd = [python, "-m", "pytest", "-o", "addopts=", "-q", "--tb=short", "-ra",
           f"--junitxml={junit}", *extra]
    t0 = time.time()
    with open(log, "w") as fh:
        rc = subprocess.run(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT).returncode
    text = open(log).read()
    tail = text.strip().splitlines()[-1:] or [""]
    w = re.search(r"(\d+) warnings?", tail[0])
    lint_cmd = [python, "-m", "ruff", "check", *LINT_PATHS]
    lint = subprocess.run(lint_cmd, cwd=ROOT, capture_output=True, text=True)
    env = subprocess.run([python, "-s", "-c", "import json, sys, site; print(json.dumps("
                          "{'executable': sys.executable, 'prefix': sys.prefix, "
                          "'user_site_enabled': bool(site.ENABLE_USER_SITE)}))"],
                         capture_output=True, text=True)
    _write_json(os.path.join(evidence, "suite.json"), {
        "source_digest": man["digest"], "command": cmd, "exit_code": rc,
        "duration_s": round(time.time() - t0, 1), "counts": junit_counts(junit),
        "warnings": int(w.group(1)) if w else 0,
        "warnings_summary": _section(text, "warnings summary")[-4000:],
        "environment": json.loads(env.stdout) if env.returncode == 0 else {"error": env.stderr},
        "summary": tail[0], "junit": "junit.xml", "log": "suite.log",
        "lint": {"command": lint_cmd, "exit_code": lint.returncode,
                 "output": (lint.stdout + lint.stderr).strip()[-2000:]}})
    if source_manifest()["digest"] != man["digest"]:
        print("sources changed while the suite ran; evidence recorded as stale", file=sys.stderr)
        return 3
    print(tail[0])
    return rc


def run_verify(evidence: str, workspace: str, python: str) -> int:
    man = source_manifest()
    report = os.path.join(evidence, "verify", "report.json")
    cmd = [python, "-m", "aelio", "verify", "--workspace", workspace, "--report", report]
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    os.makedirs(os.path.dirname(report), exist_ok=True)
    with open(os.path.join(evidence, "verify", "stdout.txt"), "w") as fh:
        fh.write(proc.stdout + proc.stderr)
    _write_json(os.path.join(evidence, "verify.json"), {
        "source_digest": man["digest"], "command": cmd, "exit_code": proc.returncode,
        "duration_s": round(time.time() - t0, 1), "report": "verify/report.json"})
    print(proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else proc.stderr)
    return proc.returncode


# -- required IDs -------------------------------------------------------------
def required_ids(root: str = ROOT) -> dict[str, str]:
    """ID -> checklist source, parsed from the authoritative documents."""
    ids: dict[str, str] = {}
    docs = os.path.join(root, "docs")
    orig = open(os.path.join(docs, "execution-checklist.md")).read()
    rep = open(os.path.join(docs, "repair-checklist.md")).read()
    plan = open(os.path.join(docs, "repair-plan.md")).read()
    for m in re.finditer(r"^- \[[ xX]\] (M\d\.\d\d) ", orig, re.M):
        ids[m.group(1)] = "execution-checklist"
    for m in re.finditer(r"^\| (U\d\d) \|", orig, re.M):
        ids[m.group(1)] = "execution-checklist walkthrough"
    for m in re.finditer(r"^- \[[ xX]\] (R\d\.\d\d) ", rep, re.M):
        ids[m.group(1)] = "repair-checklist"
    for m in re.finditer(r"^\| (F\d\d) ", rep, re.M):
        ids[m.group(1)] = "repair-checklist findings"
    for m in re.finditer(r"^\| (RU\d\d) \|", plan, re.M):
        ids[m.group(1)] = "repair-plan walkthrough"
    return ids


# -- resolution ---------------------------------------------------------------
def parse_junit(path: str) -> dict[str, dict]:
    """`classname::name` -> {status, message} for every collected test case."""
    out = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        key = f"{case.get('classname')}::{case.get('name')}"
        status, msg = "passed", ""
        for child in case:
            if child.tag in ("failure", "error"):
                status, msg = "failed", (child.get("message") or "")[:200]
            elif child.tag == "skipped" and status != "failed":
                status, msg = "skipped", (child.get("message") or "")[:200]
        out[key] = {"status": status, "message": msg}
    return out


def _junit_key(nodeid: str) -> tuple[str, str]:
    parts = nodeid.split("::")
    cls = parts[0][:-3].replace("/", ".") + "".join("." + p for p in parts[1:-1])
    return cls, parts[-1]


def resolve_test(nodeid: str, junit: dict) -> dict:
    cls, name = _junit_key(nodeid)
    hits = [v for k, v in junit.items() if k == f"{cls}::{name}" or
            (k.startswith(f"{cls}::{name}[") and k.endswith("]"))]
    if not hits:
        return {"ref": nodeid, "status": "missing", "detail": "not in the JUnit results"}
    bad = [h for h in hits if h["status"] != "passed"]
    if bad:
        return {"ref": nodeid, "status": bad[0]["status"], "detail": bad[0]["message"]}
    return {"ref": nodeid, "status": "passed", "detail": f"{len(hits)} case(s) passed"}


class Evidence:
    def __init__(self, evidence: str, digest: str):
        self.dir, self.digest = evidence, digest
        self.docs: dict[str, dict | None] = {}
        self.problems: list[str] = []
        for kind, fname in ARTIFACTS.items():
            p = os.path.join(evidence, fname)
            if not os.path.exists(p):
                self.docs[kind] = None
                continue
            with open(p) as f:
                doc = json.load(f)
            if doc.get("source_digest") != digest:
                doc["_stale"] = True
                self.problems.append(f"{fname}: recorded for source {doc.get('source_digest')}"
                                     f", current is {digest}")
            self.docs[kind] = doc
        self.junit = {}
        suite = self.docs["suite"]
        if suite and os.path.exists(os.path.join(evidence, suite.get("junit", "junit.xml"))):
            self.junit = parse_junit(os.path.join(evidence, suite.get("junit", "junit.xml")))
        self.verify = None
        v = self.docs["verify"]
        if v and os.path.exists(os.path.join(evidence, v["report"])):
            with open(os.path.join(evidence, v["report"])) as f:
                self.verify = json.load(f)

    def _doc(self, kind: str, ref: str) -> tuple[dict | None, dict | None]:
        doc = self.docs.get(kind)
        if doc is None:
            return None, {"ref": ref, "status": "missing",
                          "detail": f"{ARTIFACTS[kind]} not recorded"}
        if doc.get("_stale"):
            return None, {"ref": ref, "status": "stale",
                          "detail": f"{ARTIFACTS[kind]} is for another source manifest"}
        return doc, None

    def test(self, nodeid: str) -> dict:
        _, err = self._doc("suite", nodeid)
        return err or resolve_test(nodeid, self.junit)

    def artifact(self, ref: str) -> dict:
        kind, _, key = ref.partition(":")
        if kind == "doc":
            p = os.path.join(ROOT, key)
            ok = os.path.isfile(p) and os.path.getsize(p) > 0
            return {"ref": ref, "status": "passed" if ok else "missing",
                    "detail": "document present" if ok else "document missing or empty"}
        if kind not in ARTIFACTS:
            return {"ref": ref, "status": "missing", "detail": f"unknown evidence kind {kind}"}
        doc, err = self._doc(kind, ref)
        if err:
            return err
        if kind == "suite":
            # a skip is an omission (often a missing dependency), never a silent pass
            lint = doc.get("lint") or {}
            env = doc.get("environment") or {}
            ok = (doc["exit_code"] == 0 and doc["counts"].get("failed", 0) == 0
                  and doc["counts"].get("skipped", 0) == 0 and doc["counts"].get("passed", 0) > 0
                  and lint.get("exit_code") == 0 and env.get("user_site_enabled") is False)
            return {"ref": ref, "status": "passed" if ok else "failed",
                    "detail": f"exit {doc['exit_code']}, {doc['counts']}, "
                              f"warnings {doc.get('warnings')}, lint exit {lint.get('exit_code')}"
                              f", user site {env.get('user_site_enabled')}"}
        if kind == "verify":
            rep = self.verify or {}
            if not key:
                ok = (doc["exit_code"] == 0 and rep.get("status") == "pass"
                      and rep.get("restart_included") and not rep.get("missing"))
                return {"ref": ref, "status": "passed" if ok else "failed",
                        "detail": f"exit {doc['exit_code']}, status {rep.get('status')}"}
            chk = next((c for c in rep.get("checks", []) if c.get("id") == key), None)
            if chk is None:
                return {"ref": ref, "status": "missing", "detail": "check not in verify report"}
            ok = chk.get("status") == "pass" and doc["exit_code"] == 0
            return {"ref": ref, "status": "passed" if ok else "failed",
                    "detail": f"{chk.get('status')}: {chk.get('title', '')}"[:160]}
        if kind == "shot":
            shots = {s["file"]: s for s in doc.get("shots", [])}
            s = shots.get(key)
            if not s:
                return {"ref": ref, "status": "missing", "detail": "screenshot not inspected"}
            p = os.path.join(self.dir, "screenshots", key)
            if not os.path.exists(p):
                return {"ref": ref, "status": "missing", "detail": "screenshot file missing"}
            with open(p, "rb") as fh:
                same = hashlib.sha256(fh.read()).hexdigest() == s.get("sha256")
            return {"ref": ref, "status": "passed" if same else "stale",
                    "detail": s.get("observed", "")[:160] if same else "file changed after "
                    "inspection"}
        # wheel / migration / perf / walkthrough: overall status, or one named step
        if not key:
            dest = (doc.get("output") or {}).get("evidence")
            if dest != os.path.abspath(self.dir):
                return {"ref": ref, "status": "failed",
                        "detail": f"{ARTIFACTS[kind]} was written for evidence destination "
                                  f"{dest!r}, not this one"}
            ok = doc.get("status") == "pass"
            return {"ref": ref, "status": "passed" if ok else "failed",
                    "detail": f"status {doc.get('status')}; outputs {doc['output']}"[:300]}
        step = next((s for s in doc.get("steps", []) if s.get("id") == key), None)
        if step is None:
            return {"ref": ref, "status": "missing", "detail": f"step {key} not recorded"}
        return {"ref": ref, "status": "passed" if step.get("ok") else "failed",
                "detail": str(step.get("detail", ""))[:160]}


def check(evidence: str, map_path: str) -> dict:
    man = source_manifest()
    ev = Evidence(evidence, man["digest"])
    with open(map_path) as f:
        emap = json.load(f)
    rows = emap.get("ids", {})
    req = required_ids()
    results = {}
    for iid, source in sorted(req.items(), key=lambda kv: _sort_key(kv[0])):
        row = rows.get(iid)
        if iid in OPTIONAL_IDS:
            results[iid] = {"source": source, "status": "optional_unverified",
                            "evidence": [], "note": (row or {}).get("note", "")}
            continue
        if not row or not (row.get("tests") or row.get("artifacts")):
            results[iid] = {"source": source, "status": "missing", "evidence": [],
                            "note": "no evidence mapped for this required ID"}
            continue
        refs = [ev.test(t) for t in row.get("tests", [])]
        refs += [ev.artifact(a) for a in row.get("artifacts", [])]
        bad = [r for r in refs if r["status"] != "passed"]
        status = "passed" if not bad else (
            "stale" if all(r["status"] == "stale" for r in bad) else "failed")
        gaps = [g for g in row.get("gaps") or [] if g]
        if gaps and status == "passed":
            # passing evidence that covers only part of the requirement is not a pass
            status = "partial"
        results[iid] = {"source": source, "status": status, "evidence": refs,
                        "note": row.get("note", ""), "gaps": gaps}
    extra = sorted(set(rows) - set(req))
    counts: dict[str, int] = {}
    for r in results.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    blocking = sorted((i for i, r in results.items()
                       if r["status"] not in ("passed", "optional_unverified")), key=_sort_key)
    return {"source_digest": man["digest"], "source_files": man["files"],
            "git_head": man["git_head"], "generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "evidence_dir": os.path.abspath(evidence), "map": os.path.relpath(map_path, ROOT),
            "required": len(results), "counts": counts, "blocking": blocking,
            "unmapped_rows": extra, "input_problems": ev.problems,
            "status": "pass" if not blocking and not ev.problems else "incomplete",
            "scope": "full release acceptance: original and repair checklists, findings, "
                     "walkthroughs, collected browser tests, clean wheel, migration/restore, "
                     "restart and scale; distinct from the embedded `aelio verify` journey",
            "ids": results}


def _sort_key(iid: str):
    m = re.match(r"([A-Z]+)(\d+)(?:\.(\d+))?", iid)
    order = {"M": 0, "R": 1, "F": 2, "U": 3, "RU": 4}
    return (order.get(m.group(1), 9), int(m.group(2)), int(m.group(3) or 0))


def to_markdown(rep: dict) -> str:
    lines = [f"# Release evidence — {rep['status'].upper()}", "",
             f"- Source digest: `{rep['source_digest']}` ({rep['source_files']} files, "
             f"HEAD `{rep['git_head']}`)",
             f"- Generated: {rep['generated']}", f"- Scope: {rep['scope']}",
             f"- Counts: {rep['counts']}",
             f"- Blocking IDs: {', '.join(rep['blocking']) or 'none'}"]
    if rep["input_problems"]:
        lines += ["- Input problems:"] + [f"  - {p}" for p in rep["input_problems"]]
    lines += ["", "| ID | Status | Evidence |", "| --- | --- | --- |"]
    for iid, r in rep["ids"].items():
        ev = "; ".join(f"{e['ref']} ({e['status']})" for e in r["evidence"]) or r["note"]
        if r.get("gaps"):
            ev += " — NOT COVERED: " + "; ".join(r["gaps"])
        lines.append(f"| {iid} | {r['status']} | {ev.replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("manifest")
    m.add_argument("--out")
    s = sub.add_parser("run-suite")
    s.add_argument("--evidence", required=True)
    s.add_argument("--python", default=sys.executable)
    s.add_argument("pytest_args", nargs="*")
    v = sub.add_parser("run-verify")
    v.add_argument("--evidence", required=True)
    v.add_argument("--workspace", required=True)
    v.add_argument("--python", default=sys.executable)
    c = sub.add_parser("check")
    c.add_argument("--evidence", required=True)
    c.add_argument("--map", default=DEFAULT_MAP)
    a = ap.parse_args(argv)
    if a.cmd == "manifest":
        man = source_manifest()
        if a.out:
            _write_json(a.out, man)
        print(json.dumps({k: man[k] for k in ("digest", "files", "git_head")}))
        return 0
    if a.cmd == "run-suite":
        return run_suite(a.evidence, a.python, a.pytest_args)
    if a.cmd == "run-verify":
        return run_verify(a.evidence, a.workspace, a.python)
    rep = check(a.evidence, a.map)
    _write_json(os.path.join(a.evidence, "release-evidence.json"), rep)
    with open(os.path.join(a.evidence, "release-evidence.md"), "w") as f:
        f.write(to_markdown(rep))
    print(f"{rep['status']}: {rep['counts']}; blocking: {', '.join(rep['blocking']) or 'none'}")
    for p in rep["input_problems"]:
        print(f"  input: {p}")
    return 0 if rep["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
