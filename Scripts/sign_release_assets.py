#!/usr/bin/env python3
"""Named invariant: a published release carries its GPG signature on both hosts.

The Release workflow publishes the unsigned artifacts (skills.py plus its
SHA-256) on GitHub because CI must never hold the signing key. This local
step downloads those published bytes, proves them against the published
checksum, signs them with the key named by `git config user.signingkey`,
verifies the signature, and uploads only what is missing: skills.py.asc to
the GitHub release, and any missing of skills.py, skills.py.sha256 and
skills.py.asc as links on the GitLab release. Tags, commits, existing assets
and release notes are never modified, so the step is additive and re-runs
are no-ops.

Usage:
  python Scripts/sign_release_assets.py <tag> [--dry-run]
  python Scripts/sign_release_assets.py --selftest

Exit codes: 0 signed and present on both hosts (or selftest passed);
1 any step failed; 2 usage error. Requires gh, glab and gpg.

What this cannot see: a GitHub release whose skills.py does not match the
tagged commit (the published checksum is the oracle here), or a signing key
whose public copy was never registered on the hosts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GH_REPO = "bayraktarozcan/Agent-Skills-Project"
GL_PROJECT_ID = "86516633"
GL_REPO = "bayraktarozcan/AgentSynapse"
ARTIFACT = "skills.py"
CHECKSUM = "skills.py.sha256"
SIGNATURE = "skills.py.asc"
ALL_FILES = (ARTIFACT, CHECKSUM, SIGNATURE)


def run(args: list[str], cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True)


def signing_key() -> str:
    result = run(["git", "config", "user.signingkey"])
    key = result.stdout.strip()
    if result.returncode != 0 or not key:
        raise SystemExit("git config user.signingkey is not set")
    return key


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def sign_and_verify(key: str, data: Path, signature: Path) -> bool:
    signed = run([
        "gpg", "--batch", "--yes", "--armor", "--detach-sign",
        "--local-user", key, "-o", str(signature), str(data),
    ])
    if signed.returncode != 0:
        print("FAIL sign: " + signed.stderr.strip())
        return False
    verified = run(["gpg", "--verify", str(signature), str(data)])
    if verified.returncode != 0:
        print("FAIL verify: " + verified.stderr.strip())
        return False
    return True


def gh_asset_names(tag: str) -> set[str]:
    result = run(["gh", "release", "view", tag, "--repo", GH_REPO,
                  "--json", "assets", "--jq", ".assets[].name"])
    if result.returncode != 0:
        raise SystemExit(
            "cannot list GitHub assets for " + tag + ": " + result.stderr.strip())
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def gl_link_names(tag: str) -> set[str]:
    result = run(["glab", "api",
                  "projects/" + GL_PROJECT_ID + "/releases/" + tag,
                  "--hostname", "gitlab.com"])
    if result.returncode != 0:
        raise SystemExit(
            "cannot list GitLab links for " + tag + ": " + result.stderr.strip())
    release = json.loads(result.stdout)
    links = (release.get("assets") or {}).get("links") or []
    return {link["name"] for link in links}


def sign_release(tag: str, dry_run: bool) -> int:
    key = signing_key()
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        for name in (ARTIFACT, CHECKSUM):
            downloaded = run(["gh", "release", "download", tag, "--repo", GH_REPO,
                              "--pattern", name, "--dir", str(work)])
            if downloaded.returncode != 0:
                print("FAIL download " + name + ": " + downloaded.stderr.strip())
                return 1
        expected = (work / CHECKSUM).read_text(encoding="utf-8").split()[0].lower()
        computed = sha256_of(work / ARTIFACT)
        if computed != expected:
            print("FAIL checksum: computed " + computed + " != published " + expected)
            return 1
        print("PASS checksum: published bytes match the published SHA-256")
        signature = work / SIGNATURE
        if not sign_and_verify(key, work / ARTIFACT, signature):
            return 1
        print("PASS signature: detached signature verifies against the key")

        gh_names = gh_asset_names(tag)
        gl_names = gl_link_names(tag)
        verb = "would upload" if dry_run else "uploading"
        if SIGNATURE not in gh_names:
            print(verb + " " + SIGNATURE + " to the GitHub release")
            if not dry_run:
                up = run(["gh", "release", "upload", tag, "--repo", GH_REPO,
                          str(signature)])
                if up.returncode != 0:
                    print("FAIL GitHub upload: " + up.stderr.strip())
                    return 1
        else:
            print("PASS GitHub: signature already present, left untouched")
        missing = [name for name in ALL_FILES if name not in gl_names]
        if missing:
            print(verb + " " + ", ".join(missing) + " to the GitLab release")
            if not dry_run:
                up = run(["glab", "release", "upload", tag, "--repo", GL_REPO]
                         + [str(work / name) for name in missing])
                if up.returncode != 0:
                    print("FAIL GitLab upload: " + up.stderr.strip())
                    return 1
        else:
            print("PASS GitLab: all release files already linked, left untouched")
        print("OK: " + tag + " carries its signature on both hosts")
        return 0


def selftest() -> int:
    key = signing_key()
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        data = work / "sample.py"
        data.write_text("signed sample\n", encoding="utf-8")
        signature = work / "sample.py.asc"
        if not sign_and_verify(key, data, signature):
            print("SELFTEST FAIL: sample sign/verify failed")
            return 1
        tampered = work / "tampered.py"
        tampered.write_bytes(data.read_bytes().replace(b"sample", b"tamper"))
        check = run(["gpg", "--verify", str(signature), str(tampered)])
        if check.returncode == 0:
            print("SELFTEST FAIL: tampered bytes verified")
            return 1
    print("PASS selftest: signature verifies, tampered bytes are rejected")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Sign a published release locally and upload the signature.")
    parser.add_argument("tag", nargs="?", help="release tag, e.g. v1.2.1")
    parser.add_argument("--dry-run", action="store_true",
                        help="download, checksum and sign, but upload nothing")
    parser.add_argument("--selftest", action="store_true",
                        help="sign and verify a temporary sample; touch no host")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    if not args.tag:
        parser.print_usage(sys.stderr)
        return 2
    tag = args.tag if args.tag.startswith("v") else "v" + args.tag
    return sign_release(tag, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
