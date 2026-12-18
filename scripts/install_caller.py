#!/usr/bin/env python3
"""Install the thin caller workflows into a product repository."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

KIT_ROOT = Path(__file__).resolve().parents[1]
KIT_REPO_DEFAULT = "Zeusse-Neumbi/opencode-review-app"


def main() -> int:
    ap = argparse.ArgumentParser(description="Install AI review caller workflows")
    ap.add_argument("--repo-dir", default=".")
    ap.add_argument("--kit-sha", required=True, help="Pinned commit SHA of the kit repository")
    ap.add_argument("--kit-repo", default=KIT_REPO_DEFAULT)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    repo = Path(args.repo_dir).resolve()
    wf = repo / ".github" / "workflows"
    if not (repo / ".git").exists() and not (repo / ".git").is_file():
        print(f"error: {repo} is not a git repository", file=sys.stderr)
        return 2
    if not args.kit_sha or len(args.kit_sha) != 40 or any(c not in "0123456789abcdef" for c in args.kit_sha.lower()):
        print("error: --kit-sha must be a full 40-char commit SHA", file=sys.stderr)
        return 2
    wf.mkdir(parents=True, exist_ok=True)
    replacements = {"{{KIT_SHA}}": args.kit_sha, "Zeusse-Neumbi/opencode-review-app": args.kit_repo}
    for src_name, dst_name in [("ai-review-context.yml", "ai-review-context.yml"), ("ai-review.yml", "ai-review.yml")]:
        src = KIT_ROOT / "caller" / src_name
        dst = wf / dst_name
        if dst.exists() and not args.force:
            print(f"error: {dst} already exists (use --force to overwrite)", file=sys.stderr)
            return 2
        text = src.read_text(encoding="utf-8")
        for old, new in replacements.items():
            text = text.replace(old, new)
        dst.write_text(text, encoding="utf-8")
        print(f"wrote {dst}")
    print("\nNext: add the secret and variable in GitHub repository settings:")
    print("  secret   OPENCODE_API_KEY")
    print("  variable OPENCODE_CONSOLE_BASE_URL")
    return 0


if __name__ == "__main__":
    sys.exit(main())
