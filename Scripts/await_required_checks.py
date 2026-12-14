#!/usr/bin/env python3
"""Named invariant: a commit is merged only after every required check passed.

The required contexts are read from the live branch rules (the same artifact the
ruleset enforces), never from a list kept beside this script, so a ruleset change
cannot silently narrow what is waited for. Check runs are read for one commit
SHA; the newest run for a context wins, so a re-run supersedes an earlier result.

Usage::

    python Scripts/await_required_checks.py --repo owner/name --sha <sha>
    python Scripts/await_required_checks.py --repo owner/name --sha <sha> --branch main
    python Scripts/await_required_checks.py --selftest

Exit codes: 0 every required context succeeded; 1 a required context failed, is
still missing when the deadline expires, or the ruleset declares no context;
2 usage error. Network-bound, so CI-only: it needs `gh` authenticated.

What this cannot see: a check that reports success for a different commit, a
context renamed while the wait is in flight, or a required check that passes
because the workflow it belongs to is itself broken.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

PASSING = {"success", "skipped"}


def required_contexts(rules: list[dict]) -> list[str]:
    """Every context the branch rules require, in a stable order."""
    contexts: list[str] = []
    for rule in rules:
        if rule.get("type") != "required_status_checks":
            continue
        parameters = rule.get("parameters") or {}
        for entry in parameters.get("required_status_checks") or []:
            context = entry.get("context")
            if context and context not in contexts:
                contexts.append(context)
    return sorted(contexts)


def latest_runs(check_runs: list[dict]) -> dict[str, dict]:
    """The newest run per context name, by start time then by run id."""
    newest: dict[str, dict] = {}
    for run in check_runs:
        name = run.get("name") or ""
        key = (run.get("started_at") or "", run.get("id") or 0)
        current = newest.get(name)
        if current is None:
            newest[name] = run
            continue
        current_key = (current.get("started_at") or "", current.get("id") or 0)
        if key > current_key:
            newest[name] = run
    return newest


def evaluate(required: list[str], check_runs: list[dict]) -> tuple[str, list[str]]:
    """Return ("pass" | "pending" | "fail", one line per required context)."""
    if not required:
        return "fail", ["ruleset declares no required status check"]
    runs = latest_runs(check_runs)
    failed: list[str] = []
    pending: list[str] = []
    lines: list[str] = []
    for context in required:
        run = runs.get(context)
        if run is None:
            pending.append(context)
            lines.append(f"missing  {context}")
            continue
        status = run.get("status") or ""
        conclusion = run.get("conclusion") or ""
        if status != "completed":
            pending.append(context)
            lines.append(f"pending  {context} ({status or 'unknown'})")
        elif conclusion in PASSING:
            lines.append(f"ok       {context}")
        else:
            failed.append(context)
            lines.append(f"FAILED   {context} ({conclusion or 'no conclusion'})")
    if failed:
        return "fail", lines
    if pending:
        return "pending", lines
    return "pass", lines


def gh_json(*args: str) -> object:
    result = subprocess.run(
        ["gh", "api", *args], capture_output=True, text=True, encoding="utf-8"
    )
    if result.returncode != 0:
        raise SystemExit(
            "gh api failed: " + (result.stderr.strip() or f"exit {result.returncode}")
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"gh api returned invalid JSON: {exc}") from exc


def fetch_rules(repo: str, branch: str) -> list[dict]:
    return gh_json(f"repos/{repo}/rules/branches/{branch}")


def fetch_check_runs(repo: str, sha: str) -> list[dict]:
    pages = gh_json("--paginate", "--slurp", f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
    runs: list[dict] = []
    for page in pages if isinstance(pages, list) else []:
        if isinstance(page, dict):
            runs.extend(page.get("check_runs") or [])
    return runs


def wait(repo: str, sha: str, branch: str, timeout: int, interval: int) -> int:
    required = required_contexts(fetch_rules(repo, branch))
    if not required:
        print(f"FAIL required-contexts: no required check on {branch}", file=sys.stderr)
        return 1
    print(f"required contexts on {branch}: {len(required)}")

    deadline = time.monotonic() + timeout
    while True:
        state, lines = evaluate(required, fetch_check_runs(repo, sha))
        reported = len([line for line in lines if not line.startswith("missing")])
        print(f"{state}: {reported}/{len(required)} reported")
        if state == "fail":
            for line in lines:
                if line.startswith("FAILED"):
                    print("  " + line, file=sys.stderr)
            return 1
        if state == "pass":
            print(f"OK: all {len(required)} required checks succeeded on {sha}")
            return 0
        if time.monotonic() >= deadline:
            for line in lines:
                if not line.startswith("ok"):
                    print("  " + line, file=sys.stderr)
            print(f"FAIL timeout: required checks incomplete after {timeout}s", file=sys.stderr)
            return 1
        time.sleep(interval)


def selftest() -> int:
    rules = [
        {"type": "deletion"},
        {
            "type": "required_status_checks",
            "parameters": {
                "required_status_checks": [{"context": "b"}, {"context": "a"}],
                "strict_required_status_checks_policy": True,
            },
        },
    ]
    assert required_contexts(rules) == ["a", "b"], "contexts must be read from the rules"
    assert required_contexts([{"type": "deletion"}]) == [], "no rule means no context"

    def run(name: str, status: str, conclusion: str, started: str, run_id: int) -> dict:
        return {"name": name, "status": status, "conclusion": conclusion,
                "started_at": started, "id": run_id}

    green = [
        run("a", "completed", "success", "2026-01-01T00:00:00Z", 1),
        run("b", "completed", "skipped", "2026-01-01T00:00:00Z", 2),
    ]
    assert evaluate(["a", "b"], green)[0] == "pass", "success and skipped must pass"

    assert evaluate(["a", "b"], green[:1])[0] == "pending", "a missing context is pending"
    assert evaluate(["a", "b"], [run("a", "in_progress", "", "2026-01-01T00:00:00Z", 1)])[0] == "pending"

    red = [run("a", "completed", "failure", "2026-01-01T00:00:00Z", 1),
           run("b", "completed", "success", "2026-01-01T00:00:00Z", 2)]
    assert evaluate(["a", "b"], red)[0] == "fail", "a failed context must fail"

    rerun = [run("a", "completed", "failure", "2026-01-01T00:00:00Z", 1),
             run("a", "completed", "success", "2026-01-02T00:00:00Z", 9),
             run("b", "completed", "success", "2026-01-01T00:00:00Z", 2)]
    assert evaluate(["a", "b"], rerun)[0] == "pass", "the newest run per context wins"

    stale = [run("a", "completed", "success", "2026-01-01T00:00:00Z", 1),
             run("a", "completed", "failure", "2026-01-02T00:00:00Z", 9),
             run("b", "completed", "success", "2026-01-01T00:00:00Z", 2)]
    assert evaluate(["a", "b"], stale)[0] == "fail", "a newer failure must not be masked"

    assert evaluate([], green)[0] == "fail", "an empty required list must fail closed"
    print("PASS selftest: every named outcome can be produced")
    return 0


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--sha", required=True, help="commit SHA to wait on")
    parser.add_argument("--branch", default="main", help="branch whose rules apply")
    parser.add_argument("--timeout", type=int, default=5400)
    parser.add_argument("--interval", type=int, default=30)
    args = parser.parse_args(argv)
    return wait(args.repo, args.sha, args.branch, args.timeout, args.interval)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
