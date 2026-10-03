"""Clean-wheel smoke test: build, install outside the checkout, and drive the installed product.

    python scripts/wheel_smoke.py --out out/repair-acceptance/run2/wheel \
        [--evidence out/repair-acceptance/run2/evidence] [--venv-python /usr/bin/python3.10]

Builds the wheel from this checkout (no build isolation; run it with the
acceptance environment's interpreter), creates a fresh virtualenv under a
temporary directory, installs `aelio[web]` from the wheel with
constraints-acceptance.txt, and then runs everything from an empty directory
outside the checkout with `PYTHONPATH` cleared and user-site loading disabled:
imports resolve inside the new environment, packaged web assets/fixtures and
examples exist, every documented CLI command answers, the installed
`aelio verify` passes with restart, and a real `aelio serve --demo` serves the
console, executes a playground message, accepts external OTLP, survives a
restart without duplicating data, and the installed examples run against it.

Writes `<out>/report.json` (and `<evidence>/wheel.json`); exits 1 on any failure.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from release_evidence import source_manifest  # noqa: E402

CLI_HELP = [["--help"], ["serve", "--help"], ["demo", "seed", "--help"],
            ["demo", "benchmark", "--help"], ["doctor", "--help"], ["verify", "--help"],
            ["workspace", "migrate", "--help"], ["workspace", "rebuild-identities", "--help"],
            ["workspace", "restore", "--help"], ["analyze", "--help"], ["store", "--help"],
            ["ingest", "--help"], ["generate", "--help"], ["drift", "--help"],
            ["index", "--help"], ["console", "--help"]]
def package_data() -> list[str]:
    """Every file the checkout ships inside the package: modules, frontend and fixtures."""
    pkg = os.path.join(ROOT, "aelio")
    out = []
    for base, dirs, files in os.walk(pkg):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if not f.endswith(".pyc"):
                out.append(os.path.relpath(os.path.join(base, f), pkg))
    return sorted(out)


ASSETS = package_data()
EXAMPLES = ["otlp_external_agent.py", "runtime_integration.py", "mcp_gate_demo.py",
            "fake_mcp_server.py", "mcp_refund_rules.yaml", "fixtures/external_agent_trace.json"]


class Smoke:
    def __init__(self):
        self.steps: list[dict] = []
        self.commands: list[dict] = []

    def step(self, sid, ok, detail):
        self.steps.append({"id": sid, "ok": bool(ok), "detail": detail})
        print(f"[{'ok' if ok else 'FAIL'}] {sid}: {json.dumps(detail, default=str)[:300]}",
              flush=True)
        return ok


def clean_env(venv: str) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONSTARTUP")}
    env.update(PYTHONNOUSERSITE="1", PATH=f"{venv}/bin:" + env.get("PATH", ""),
               VIRTUAL_ENV=venv, OPENAI_API_KEY="", ANTHROPIC_API_KEY="")
    return env


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http(method, url, body=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw.decode())
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw.decode())


def start_server(sm, py, ws, port, env, cwd, log):
    fh = open(log, "a")
    proc = subprocess.Popen([os.path.join(os.path.dirname(py), "aelio"), "serve", "--demo",
                             "--workspace", ws, "--port", str(port)], cwd=cwd, env=env,
                            stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
    base = f"http://127.0.0.1:{port}"
    for _ in range(300):
        if proc.poll() is not None:
            break
        try:
            if http("GET", base + "/healthz", timeout=2)[0] == 200:
                return proc, base
        except OSError:
            pass
        time.sleep(0.2)
    return proc, None


def stop_server(proc) -> int:
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(10)
    return proc.returncode


def run(out: str, evidence: str | None, venv_python: str, keep: bool) -> int:
    out = os.path.abspath(out)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    man = source_manifest()
    sm = Smoke()
    t0 = time.time()
    dist = os.path.join(out, "dist")
    proc = subprocess.run([sys.executable, "-m", "build", "--wheel", "--no-isolation",
                           "--outdir", dist], cwd=ROOT, capture_output=True, text=True)
    wheels = glob.glob(os.path.join(dist, "aelio-*.whl"))
    for d in ("build",):
        shutil.rmtree(os.path.join(ROOT, d), ignore_errors=True)
    for egg in glob.glob(os.path.join(ROOT, "*.egg-info")):
        shutil.rmtree(egg, ignore_errors=True)
    if not sm.step("build_wheel", proc.returncode == 0 and len(wheels) == 1,
                   {"exit": proc.returncode, "wheel": [os.path.basename(w) for w in wheels],
                    "stderr": proc.stderr[-300:]}):
        return finish(sm, man, out, evidence, t0, None)
    wheel = wheels[0]
    with open(wheel, "rb") as fh:
        wheel_sha = hashlib.sha256(fh.read()).hexdigest()

    tmp = tempfile.mkdtemp(prefix="aelio-wheel-")
    venv, work = os.path.join(tmp, "venv"), os.path.join(tmp, "work")
    os.makedirs(work)
    try:
        # The virtualenv tool may live in the user site; the environment it creates does not
        # see the user site or system packages.
        tool_env = {k: v for k, v in os.environ.items()
                    if k not in ("PYTHONNOUSERSITE", "PYTHONPATH", "VIRTUAL_ENV")}
        proc = subprocess.run([venv_python, "-m", "virtualenv", "-q", venv], env=tool_env,
                              capture_output=True, text=True)
        how = "virtualenv"
        if proc.returncode != 0:
            how = "venv"
            proc = subprocess.run([venv_python, "-m", "venv", venv], capture_output=True,
                                  text=True)
        py = os.path.join(venv, "bin", "python")
        env = clean_env(venv)
        cfg_path = os.path.join(venv, "pyvenv.cfg")
        cfg = open(cfg_path).read() if os.path.exists(cfg_path) else ""
        has_pip = subprocess.run([py, "-s", "-m", "pip", "--version"], env=env, cwd=work,
                                 capture_output=True).returncode == 0
        if not sm.step("fresh_isolated_venv", proc.returncode == 0 and has_pip and
                       "include-system-site-packages = false" in cfg,
                       {"venv": venv, "created_with": how, "pip": has_pip,
                        "outside_checkout": not venv.startswith(ROOT),
                        "stderr": proc.stderr[-200:]}):
            return finish(sm, man, out, evidence, t0, None)
        proc = subprocess.run([py, "-s", "-m", "pip", "install", "-q", f"{wheel}[web]", "-c",
                               os.path.join(ROOT, "constraints-acceptance.txt")],
                              cwd=work, env=env, capture_output=True, text=True)
        if not sm.step("install_wheel_with_web_extra", proc.returncode == 0,
                       {"exit": proc.returncode, "stderr": proc.stderr[-300:]}):
            return finish(sm, man, out, evidence, t0, None)

        probe = ("import json, sys, importlib.resources as r, aelio, fastapi;"
                 "print(json.dumps({'aelio': aelio.__file__, 'fastapi': fastapi.__file__,"
                 "'path': sys.path, 'prefix': sys.prefix}))")
        proc = subprocess.run([py, "-s", "-c", probe], cwd=work, env=env, capture_output=True,
                              text=True)
        info = json.loads(proc.stdout) if proc.returncode == 0 else {}
        site = os.path.join(venv, "lib")
        leaks = [p for p in info.get("path", []) if p.startswith(ROOT) or "/.local/" in p]
        sm.step("imports_resolve_inside_venv",
                info.get("aelio", "").startswith(site) and info.get("fastapi", "").startswith(site)
                and not leaks,
                {"aelio.__file__": info.get("aelio"), "fastapi": info.get("fastapi"),
                 "checkout_or_user_site_on_path": leaks, "stderr": proc.stderr[-200:]})
        pkg = os.path.dirname(info.get("aelio", ""))
        missing = [a for a in ASSETS if not os.path.isfile(os.path.join(pkg, a))]
        share = os.path.join(venv, "share", "aelio", "examples")
        missing_ex = [e for e in EXAMPLES if not os.path.isfile(os.path.join(share, e))]
        sm.step("packaged_assets_fixtures_examples", not missing and not missing_ex,
                {"assets_checked": len(ASSETS), "missing_assets": missing,
                 "examples_dir": share, "missing_examples": missing_ex})

        aelio = os.path.join(venv, "bin", "aelio")
        bad = []
        for args in CLI_HELP:
            p = subprocess.run([aelio, *args], cwd=work, env=env, capture_output=True, text=True)
            sm.commands.append({"cmd": "aelio " + " ".join(args), "exit_code": p.returncode})
            if p.returncode != 0:
                bad.append(" ".join(args))
        p = subprocess.run([os.path.join(venv, "bin", "aelio-gate"), "--help"], cwd=work,
                           env=env, capture_output=True, text=True)
        if p.returncode != 0:
            bad.append("aelio-gate --help")
        sm.step("documented_cli_commands_answer", not bad,
                {"commands": len(CLI_HELP) + 1, "failed": bad})

        rep_path = os.path.join(out, "verify", "report.json")
        t1 = time.time()
        p = subprocess.run([aelio, "verify", "--workspace", os.path.join(work, "acceptance"),
                            "--report", rep_path], cwd=work, env=env, capture_output=True,
                           text=True, timeout=1800)
        vrep = json.load(open(rep_path)) if os.path.exists(rep_path) else {}
        sm.step("installed_verify_passes_with_restart",
                p.returncode == 0 and vrep.get("status") == "pass"
                and vrep.get("restart_included") and not vrep.get("missing"),
                {"exit": p.returncode, "status": vrep.get("status"),
                 "summary": vrep.get("summary"), "duration_s": round(time.time() - t1, 1),
                 "tail": (p.stdout + p.stderr).strip().splitlines()[-2:]})

        _serve_journey(sm, py, venv, work, env, out, share)
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)
    return finish(sm, man, out, evidence, t0, {"file": os.path.basename(wheel),
                                               "sha256": wheel_sha})


def _serve_journey(sm, py, venv, work, env, out, share):
    ws = os.path.join(work, "ws")
    log = os.path.join(out, "serve.log")
    port = free_port()
    proc, base = start_server(sm, py, ws, port, env, work, log)
    if not sm.step("serve_starts", base is not None, {"port": port, "log": "serve.log"}):
        stop_server(proc)
        return
    try:
        st, html = http("GET", base + "/")
        assets = {a: http("GET", f"{base}/static/{a}")[0] for a in ("app.js", "styles.css",
                                                                    "screens/compare.js")}
        st_cfg, cfg = http("GET", base + "/api/v1/config")
        sm.step("console_and_assets_served",
                st == 200 and "<html" in str(html).lower() and all(v == 200 for v in
                                                                   assets.values())
                and st_cfg == 200,
                {"index": st, "assets": assets, "provider_mode":
                 (cfg.get("data") or {}).get("provider", {}).get("mode")
                 if isinstance(cfg, dict) else None})
        token = (cfg.get("data") or {}).get("csrf_token") if isinstance(cfg, dict) else None
        hdr = {"X-Aelio-CSRF": token or "", "Origin": base, "Idempotency-Key": "wheel-smoke-1"}
        st, res = http("POST", base + "/api/v1/playground/messages",
                       {"text": "recommend headphones under $150"}, hdr, timeout=120)
        data = res.get("data", {}) if isinstance(res, dict) else {}
        run_id = data.get("run_id")
        op = data.get("operation_id")
        deadline = time.time() + 120
        while not run_id and op and time.time() < deadline:
            time.sleep(0.5)
            _, o = http("GET", f"{base}/api/v1/operations/{op}")
            od = o.get("data", {}) if isinstance(o, dict) else {}
            run_id = (od.get("result") or {}).get("run_id") or od.get("run_id")
        found = None
        while run_id and time.time() < deadline:
            s2, r = http("GET", f"{base}/api/v1/runs/{run_id}")
            if s2 == 200:
                found = r["data"]
                break
            time.sleep(0.3)
        answer = str(data.get("answer_text") or "")
        sm.step("playground_message_executes_and_persists",
                st in (200, 202) and found and (op or "$" in answer),
                {"status": st, "run_id": run_id, "answer": answer[:120],
                 "error": res.get("error") if isinstance(res, dict) else None})
        p = subprocess.run([py, "-s", os.path.join(share, "otlp_external_agent.py"),
                            "--endpoint", base, "--run", "wheel-ext-1"], cwd=work, env=env,
                           capture_output=True, text=True, timeout=120)
        ext = None
        for _ in range(50):
            s3, r = http("GET", f"{base}/api/v1/runs/otlp:wheel-ext-1")
            if s3 == 200:
                ext = r["data"]
                break
            time.sleep(0.2)
        sm.step("installed_otlp_example_observed", p.returncode == 0 and ext is not None,
                {"exit": p.returncode, "run": "otlp:wheel-ext-1" if ext else None,
                 "tail": (p.stdout + p.stderr).strip().splitlines()[-2:]})
        try:
            p = subprocess.run([py, "-s", os.path.join(share, "mcp_gate_demo.py"), "--endpoint",
                                base], cwd=work, env=env, capture_output=True, text=True,
                               timeout=120)
            text = p.stdout + p.stderr
            mcp = {"exit": p.returncode, "blocked_calls": text.count("gate: BLOCK"),
                   "tail": text.strip().splitlines()[-3:]}
        except subprocess.TimeoutExpired:
            mcp = {"exit": None, "blocked_calls": 0, "tail": ["timed out after 120 s"]}
        sm.step("installed_mcp_example_runs", mcp["exit"] == 0 and mcp["blocked_calls"] > 0, mcp)
        _, runs = http("GET", base + "/api/v1/runs?limit=1")
        _, cfg2 = http("GET", base + "/api/v1/config")
        before = {"runs": runs["meta"]["total"], "revision": cfg2["data"]["revision"]}
    finally:
        code = stop_server(proc)
    # uvicorn completes shutdown, then re-raises the captured SIGTERM, so -15 is expected.
    with open(log) as fh:
        tail = fh.read().rsplit("Started server process", 1)[-1]
    sm.step("graceful_shutdown", code in (0, -signal.SIGTERM)
            and "Application shutdown complete" in tail,
            {"exit": code, "shutdown_complete_logged": "Application shutdown complete" in tail})
    port2 = free_port()
    proc, base = start_server(sm, py, ws, port2, env, work, log)
    try:
        ok = base is not None
        after = {}
        if ok:
            _, runs = http("GET", base + "/api/v1/runs?limit=1")
            _, cfg2 = http("GET", base + "/api/v1/config")
            after = {"runs": runs["meta"]["total"], "revision": cfg2["data"]["revision"]}
            s4, r = http("GET", f"{base}/api/v1/runs/otlp:wheel-ext-1")
            ok = ok and s4 == 200
        sm.step("restart_preserves_without_duplication", ok and after == before,
                {"before": before, "after": after})
    finally:
        stop_server(proc)
    rt = os.path.join(work, "runtime-example")
    p = subprocess.run([py, "-s", os.path.join(share, "runtime_integration.py"), "--workspace",
                        rt], cwd=work, env=env, capture_output=True, text=True, timeout=300)
    sm.step("installed_runtime_example_runs", p.returncode == 0,
            {"exit": p.returncode, "tail": (p.stdout + p.stderr).strip().splitlines()[-3:]})
    p = subprocess.run([os.path.join(venv, "bin", "aelio"), "doctor", "--workspace", ws,
                        "--port", str(free_port())], cwd=work, env=env, capture_output=True,
                       text=True, timeout=120)
    sm.step("doctor_passes", p.returncode == 0,
            {"exit": p.returncode, "tail": (p.stdout + p.stderr).strip().splitlines()[-3:]})


def finish(sm, man, out, evidence, t0, wheel) -> int:
    status = "pass" if sm.steps and all(s["ok"] for s in sm.steps) else "fail"
    rep = {"tool": "wheel_smoke", "status": status, "source_digest": man["digest"],
           "wheel": wheel, "python": sys.version.split()[0], "platform": sys.platform,
           "duration_s": round(time.time() - t0, 1), "commands": sm.commands,
           "steps": sm.steps,
           "output": {"out": os.path.abspath(out),
                      "evidence": os.path.abspath(evidence) if evidence else None}}
    with open(os.path.join(out, "report.json"), "w") as f:
        json.dump(rep, f, indent=2, default=str)
    if evidence:
        os.makedirs(evidence, exist_ok=True)
        with open(os.path.join(evidence, "wheel.json"), "w") as f:
            json.dump(rep, f, indent=2, default=str)
    print(f"wheel smoke: {status} ({sum(s['ok'] for s in sm.steps)}/{len(sm.steps)} steps)")
    return 0 if status == "pass" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--evidence")
    ap.add_argument("--venv-python", default="/usr/bin/python3.10",
                    help="interpreter used to create the fresh environment")
    ap.add_argument("--keep", action="store_true", help="keep the temporary environment")
    a = ap.parse_args(argv)
    return run(a.out, a.evidence, a.venv_python, a.keep)


if __name__ == "__main__":
    sys.exit(main())
