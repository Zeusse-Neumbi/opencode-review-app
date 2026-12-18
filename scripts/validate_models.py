#!/usr/bin/env python3
"""Validate that the configured multi-family model roster is available in CI."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set


def strip_variant(model: str) -> str:
    return model.split("#", 1)[0]


def validate_models(config_dir: Path, roster_path: Optional[str] = None, timeout: int = 120) -> Dict[str, Any]:
    from render_config import load_model_roster, validate_roster

    cfg = json.loads((config_dir / "opencode" / "opencode.jsonc").read_text(encoding="utf-8"))
    defaults = json.loads((Path(__file__).resolve().parents[1] / "config" / "review.defaults.json").read_text(encoding="utf-8"))
    if roster_path:
        roster = json.loads(Path(roster_path).read_text(encoding="utf-8"))
    else:
        roster = load_model_roster(defaults)
    validate_roster(roster, dict(defaults.get("families") or {}))
    if "providers" not in cfg:
        raise RuntimeError("no providers configured")
    env = dict(os.environ)
    env["XDG_CONFIG_HOME"] = str(config_dir)
    env.setdefault("OPENCODE_DISABLE_PROJECT_CONFIG", "1")
    proc = subprocess.run(
        ["opencode", "models"], env=env, text=True, capture_output=True, timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"`opencode models` failed ({proc.returncode}): {proc.stderr[-800:] or proc.stdout[-800:]}")
    available: Set[str] = set()
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line and "/" in line and not line.startswith("#"):
            available.add(line)
    required: Dict[str, str] = {"lead": roster["lead"], "risk": roster["risk"]}
    for k, v in roster["reviewers"].items():
        required[f"reviewer-{k}"] = v
    for k, v in roster["verifiers"].items():
        required[f"verifier-{k}"] = v
    missing = []
    for role, model in required.items():
        if strip_variant(model) not in available:
            missing.append({"role": role, "model": model})
    if missing:
        sample = sorted(m for m in available if "console-openrouter/" in m)[:10]
        raise RuntimeError(f"configured models are not available in CI: {missing}; available sample: {sample}")
    # Family separation and distinct models are validated by validate_roster.
    return {"available_count": len(available), "required": required}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config-dir", required=True, help="XDG_CONFIG_HOME root produced by render_config")
    ap.add_argument("--roster", default="")
    args = ap.parse_args(argv)
    try:
        result = validate_models(Path(args.config_dir), args.roster or None)
    except Exception as exc:  # noqa: BLE001
        print(f"Model validation failed: {exc}", file=sys.stderr)
        return 2
    print(f"Model roster validated: {len(result['required'])} configured models available "
          f"({result['available_count']} total models).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
