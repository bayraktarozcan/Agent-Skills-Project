#!/usr/bin/env python3
"""Install the tracked hooks without clobbering existing hooks.

Each hook is copied into the directory Git resolves outside any global
hooksPath wrapper (the local .git/hooks), so a wrapper such as ggshield's
keeps chaining: it runs the local hook first, then its own scan. When a
hook already exists it is backed up with a timestamp (.bak) before
replacement, so the change is reversible. stdlib only.

Usage:
    python Scripts/install_hooks.py
    python Scripts/install_hooks.py --uninstall
"""
from __future__ import annotations

import argparse
import shutil
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = (
    ("pre-push", ROOT / "Scripts" / "pre-push"),
    ("pre-commit", ROOT / ".githooks" / "pre-commit"),
)


def hooks_directory() -> Path:
    configured = ""
    section = ""
    for raw in (ROOT / ".git" / "config").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("["):
            section = line.strip("[]")
            continue
        if section != "core" or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key == "hooksPath":
            configured = value.strip('"')
            break
    path = Path(configured) if configured else ROOT / ".git" / "hooks"
    return path if path.is_absolute() else ROOT / path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uninstall", action="store_true")
    args = parser.parse_args()
    hooks_dir = hooks_directory()
    hooks_dir.mkdir(parents=True, exist_ok=True)
    if args.uninstall:
        for name, _source in HOOKS:
            target = hooks_dir / name
            if target.exists():
                target.unlink()
                print(f"removed {target}")
        return
    for _name, source in HOOKS:
        if not source.is_file():
            raise SystemExit(f"missing tracked hook: {source}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for name, source in HOOKS:
        target = hooks_dir / name
        if target.exists():
            backup = target.with_name(f"{target.name}.{stamp}.bak")
            shutil.copyfile(target, backup)
            print(f"backed up existing hook to {backup}")
        shutil.copyfile(source, target)
        target.chmod(0o755)
        print(f"installed {target}")


if __name__ == "__main__":
    main()
