#!/usr/bin/env python3
"""Validate that the configured multi-family model roster is available in CI."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Set

import review_policy as rp


def strip_variant(model: str) -> str:
    return model.split("#", 1)[0]


def load_roster_json(path: str) -> Dict[str, str]:
    """Accept a flat role->model map or the wrapped output of ``--print-roster``."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("roster"), dict):
        data = data["roster"]
    if not isinstance(data, dict):
        raise ValueError("model roster must be a JSON object")
    return {str(role): str(model) for role, model in data.items()}


def validate_models(
    config_dir: Path,
    roster_path: Optional[str] = None,
    policy_path: Optional[str] = None,
    timeout: int = 120,
) -> Dict[str, Any]:
    cfg = json.loads((config_dir / "opencode" / "opencode.jsonc").read_text(encoding="utf-8"))
    if policy_path:
        policy = rp.validate_policy(rp.load_policy_file(Path(policy_path)))
    elif (config_dir / "opencode" / "policy.json").exists():
        policy = rp.validate_policy(rp.load_policy_file(config_dir / "opencode" / "policy.json"))
    else:
        policy = rp.validate_policy(rp.load_default_policy())
    if roster_path:
        roster = load_roster_json(roster_path)
    else:
        roster = rp.load_model_roster(policy)
    rp.validate_roster(roster, policy=policy)
    if any(sel.startswith("console-openrouter/") for sel in roster.values()) and "providers" not in cfg:
        raise RuntimeError("no console-openrouter provider configured for console-openrouter models")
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
    required: Dict[str, str] = dict(roster)
    missing = []
    for role, model in required.items():
        base_model = strip_variant(model)
        if base_model not in available:
            missing.append({"role": role, "model": model})
    if missing:
        sample = sorted(m for m in available if "opencode-go/" in m)[:20]
        raise RuntimeError(f"configured models are not available in CI: {missing}; available sample: {sample}")
    return {"available_count": len(available), "required": required, "policy_path": policy_path or "defaults"}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config-dir", required=True, help="XDG_CONFIG_HOME root produced by render_config")
    ap.add_argument("--roster", default="")
    ap.add_argument("--policy", default="", help="Effective policy.json from the context pack")
    args = ap.parse_args(argv)
    try:
        result = validate_models(
            Path(args.config_dir), args.roster or None, args.policy or None,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Model validation failed: {exc}", file=sys.stderr)
        return 2
    print(f"Model roster validated: {len(result['required'])} configured models available "
          f"({result['available_count']} total models).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
