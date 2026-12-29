"""Read explicit experiment/profile mappings; never guess a fallback profile."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def display_id(identifier):
    """Present fixed-endpoint cases without their historical folder wrapper."""
    prefix = "fixed_endpoint/fixed_endpoint_"
    if identifier == "fixed_endpoint/fixed_endpoint_test":
        return "fixed_endpoint/base"
    if identifier.startswith(prefix) and identifier.endswith("_test"):
        return "fixed_endpoint/" + identifier[len(prefix):-len("_test")]
    return identifier


def resolve_id(identifier, index):
    if identifier in index["experiments"]:
        return identifier
    matches = [key for key in index["experiments"]
               if display_id(key) == identifier or display_id(key) == "fixed_endpoint/" + identifier]
    if len(matches) == 1:
        return matches[0]
    raise ValueError(f"Unknown or ambiguous experiment: {identifier}; no default is substituted")


def manifest():
    return json.loads((ROOT / "config/registry.json").read_text(encoding="utf-8"))


def experiment(identifier, index=None):
    index = manifest() if index is None else index
    key = resolve_id(identifier, index)
    if key.startswith("fixed_endpoint/"):
        path = ROOT / "experiments/fixed_endpoint/config/cases.json"
        spec = json.loads(path.read_text(encoding="utf-8"))[key.split("/", 1)[1]]
    else:
        path = ROOT / "experiments" / key / "experiment.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
    if spec.get("id") != key:
        raise ValueError(f"Experiment identity mismatch: {path}")
    if spec["fixed_endpoint"]:
        # A fixed-endpoint case selects a complete, compatible module set.
        # Matching only its entry point could silently mix objective variants.
        pid = spec.get("profile_id")
        if pid not in index["profiles"]:
            raise ValueError(f"Unregistered complete profile: {pid}")
        profile = index["profiles"][pid]
        if key not in profile["experiments"]:
            raise ValueError(f"Profile {pid} is not registered for {key}")
        for name, module in profile["modules"].items():
            if module != spec["local_modules"].get(name):
                raise ValueError(f"Incompatible {name} in {key}")
    if spec["entry"] not in index["modules"]:
        raise ValueError(f"Missing entry module: {spec['entry']}")
    return spec


def expand_module(relative_path, index=None):
    """Read the selected full Python module with its original globals/order."""
    index = manifest() if index is None else index
    item = index["modules"][relative_path]
    path = (ROOT / item["module"]).resolve()
    if not path.is_relative_to(ROOT / "core/modules"):
        raise ValueError(f"Module escapes source library: {path}")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != item["sha256"]:
        raise ValueError(f"Module reconstruction mismatch: {relative_path}")
    return raw
