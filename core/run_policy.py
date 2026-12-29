"""Assemble registered experiments in isolated workspaces.

Case configurations select complete solver module profiles. Path relocation,
workspace generation and worker launch are shared across experiments. Runtime
wrapper overrides stay inside the launched process so one case cannot change
another case's imported solver functions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import site
from pathlib import Path

from .paths import inside_repository, relocate_json, relocate_text, portable_pythonpath
from .registry import ROOT, display_id, expand_module, experiment, manifest


def describe(identifier, index=None):
    index = manifest() if index is None else index
    spec = experiment(identifier, index)
    return {"experiment": display_id(spec["id"]), "profile": spec.get("profile_id"),
            "entry": spec["entry"], "module_chain": spec["local_modules"],
            "configuration": spec.get("config_snapshot", f"experiments/{spec['id'].split('/')[0]}/experiment.json"),
            "outputs": spec.get("output_pattern", spec["source_root"] + "/results"),
            "execution_started": False}


def _materialization_files(identifier, index):
    """Resolve only the selected experiment and its declared runtime dependencies."""
    files = set()
    shared_roots = set()
    visited = set()

    def include(name):
        spec = experiment(name, index)
        if spec["id"] in visited:
            return
        visited.add(spec["id"])
        files.update(spec["files"])
        shared_roots.update(spec.get("materialization_shared_roots", ()))
        for dependency in spec.get("materialization_requires", ()):
            include(dependency)

    include(identifier)
    selected = experiment(identifier, index)
    registered = index["modules"].keys() | index["assets"].keys()
    for root in shared_roots:
        if not root or "/" in root or "\\" in root or root in (".", ".."):
            raise ValueError(f"Invalid shared runtime root: {root}")
        matches = {path for path in registered if path.startswith(root + "/")}
        if not matches:
            raise ValueError(f"No registered files for shared runtime root: {root}")
        files.update(matches)
    missing = files - registered
    if missing:
        raise ValueError(f"Unregistered experiment files: {sorted(missing)}")
    return files, selected


def materialize(workspace, identifier, index=None, *, extra_files=(), extra_aliases=None):
    """Assemble the selected experiment while retaining existing outputs."""
    index = manifest() if index is None else index
    files, spec = _materialization_files(identifier, index)
    files.update(extra_files)
    registered = index["modules"].keys() | index["assets"].keys()
    if files - registered:
        raise ValueError(f"Unregistered runtime files: {sorted(files - registered)}")
    sources = {path: path for path in files}
    if spec["fixed_endpoint"]:
        # These shared support files belong to the selected case at runtime.
        for suffix in ("code/stable_start.py", "code/tolerant_reference.py",
                       "configs/active_execution.json"):
            sources.setdefault(f"{spec['source_root']}/{suffix}",
                               f"fixed_endpoint_test/{suffix}")
        for source in ("horizon_screening/code/io_utils.py",
                       "horizon_screening/source/forecast_mpc/experiment_core/__init__.py",
                       "horizon_screening/source/forecast_mpc/experiment_core/load_process.py",
                       "horizon_screening/source/forecast_mpc/experiment_core/stackelberg_mpc.py",
                       "horizon_screening/source/stackelberg_scenario_analysis/phase4/p4_common.py",
                       "horizon_screening/source/stackelberg_scenario_analysis/phase4/settings.py",
                       "horizon_screening/source/stackelberg_scenario_analysis/phase4/soc_soft_band.py"):
            sources.setdefault(f"{spec['source_root']}/{source.split('/', 1)[1]}", source)
    sources.update(extra_aliases or {})
    if set(sources.values()) - registered:
        raise ValueError(f"Unregistered support files: {sorted(set(sources.values()) - registered)}")
    workspace = inside_repository(workspace, ROOT)
    if not workspace.is_relative_to(ROOT / ".runs"):
        raise ValueError("Materialization is restricted to this repository's .runs directory")
    workspace.mkdir(parents=True, exist_ok=True)
    receipts = []
    for rel, source_rel in sorted(sources.items()):
        if source_rel not in index["modules"]:
            continue
        item = index["modules"][source_rel]
        raw = expand_module(source_rel, index)
        text = raw.decode("utf-8-sig")
        text = relocate_text(text, index["source_read_only"], workspace)
        text, site_patches = portable_pythonpath(text)
        out = inside_repository(workspace / rel, ROOT)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8", newline="")
        receipts.append({"path": rel, "source": source_rel, "original_sha256": item["sha256"],
                         "relocated_sha256": hashlib.sha256(text.encode()).hexdigest(),
                         "worker_site_packages_path_adaptations": site_patches})
    for rel, source_rel in sorted(sources.items()):
        if source_rel not in index["assets"]:
            continue
        item = index["assets"][source_rel]
        source = ROOT / item["stored"]
        if "key" in item:
            value = json.loads(source.read_text(encoding="utf-8"))[item["key"]]
            raw = (value.encode("utf-8") if isinstance(value, str) else
                   json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))
        else:
            raw = source.read_bytes()
        # Per-experiment config files remain editable. Their actual runtime
        # content is recorded here, independently of the frozen source hash.
        if "key" not in item and "/config/" not in item["stored"] and hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError(f"Frozen input changed: {source}")
        out = inside_repository(workspace / rel, ROOT)
        if rel.endswith(".json"):
            value = json.loads(raw.decode("utf-8-sig"))
            value = relocate_json(value, index["source_read_only"], workspace)
            if rel.endswith("/configs/experiment.json") and isinstance(value, dict) and "license_file" in value:
                # Solver licences belong to the receiving machine. An empty
                # value lets Gurobi use its normal licence search path.
                value["license_file"] = os.environ.get("GRB_LICENSE_FILE", "")
            data = json.dumps(value, ensure_ascii=False, indent=2).encode()
        elif rel.endswith(".csv"):
            # Task matrices can contain absolute output paths. Rewrite only
            # source-root text; physical numeric/time-series CSV stays exact.
            text = raw.decode("utf-8-sig")
            rewritten = relocate_text(text, index["source_read_only"], workspace)
            data = raw if rewritten == text else ((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + rewritten.encode())
        else:
            # CSV numerical input values and timestamps remain byte-identical.
            data = raw
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        receipts.append({"path": rel, "source": source_rel, "original_sha256": item["sha256"], "effective_sha256": hashlib.sha256(data).hexdigest()})
    for folder in ("results", "reviews", "logs", "status"):
        (workspace / spec["source_root"] / folder).mkdir(parents=True, exist_ok=True)
    (workspace / "materialization.json").write_text(json.dumps({"experiment": spec["id"], "files": receipts}, ensure_ascii=False, indent=2), encoding="utf-8")
    return workspace


def execute(identifier, args, workspace, *, entry=None, index=None, prepare_initial=False):
    index = manifest() if index is None else index
    spec = experiment(identifier, index)
    chosen = spec["entry"] if entry is None else (Path(spec["source_root"]) / entry).as_posix()
    extra_aliases = {}
    if prepare_initial:
        if not spec["fixed_endpoint"]:
            raise ValueError("Own initial preparation applies only to ordinary fixed-endpoint MPC cases")
        chosen = f"{spec['source_root']}/code/prepare_mpc_initial.py"
        extra_aliases[chosen] = "fixed_endpoint_test/code/prepare_mpc_initial.py"
    if chosen not in index["modules"] and chosen not in extra_aliases:
        raise ValueError(f"Unregistered entry: {chosen}")
    workspace = materialize(workspace, spec["id"], index,
                            extra_files=(chosen,) if chosen in index["modules"] else (),
                            extra_aliases=extra_aliases)
    args = [relocate_text(str(value), index['source_read_only'], workspace) for value in args]
    if prepare_initial:
        args = ["--case-root", str(workspace / spec["source_root"])] + list(args)
    elif spec["fixed_endpoint"] and Path(chosen).name == "run_managed_case.py":
        # The repository-level --execute gate is consumed by this CLI. The
        # historical worker has its own explicit --execute gate as well.
        if "--execute" not in args:
            args.append("--execute")
    env = os.environ.copy()
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", MPLBACKEND="Agg")
    installed = list(dict.fromkeys(site.getsitepackages() + [site.getusersitepackages()]))
    env['STACKELBERG_SITE_PACKAGES'] = os.pathsep.join(installed)
    env['PYTHONPATH'] = os.pathsep.join(installed + ([env['PYTHONPATH']] if env.get('PYTHONPATH') else []))
    cache = workspace / ".cache"; cache.mkdir(exist_ok=True)
    env.update(MPLCONFIGDIR=str(cache / "matplotlib"), TEMP=str(cache), TMP=str(cache))
    for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS"):
        env[k] = "1"
    command = [sys.executable, "-B", "-u", str(workspace / chosen)] + list(args)
    invocation = {"experiment": spec["id"], "profile": spec.get("profile_id"), "entry": chosen, "args": list(args), "command": command}
    (workspace / "last_invocation.json").write_text(json.dumps(invocation, ensure_ascii=False, indent=2), encoding="utf-8")
    # A worker process owns all temporary legacy module globals and monkey patches.
    return subprocess.call(command, cwd=workspace, env=env)


def main(family=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment", default=None if family in (None, "fixed_endpoint") else family)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--workspace", default=str(ROOT / ".runs/default"))
    parser.add_argument("--entry", help="Explicit alternate entry relative to this experiment root")
    parser.add_argument("--prepare-initial", action="store_true", help="Explicit own MPC first-plan path used by historical coordinators")
    parser.add_argument("--execute", action="store_true", help="Explicit opt-in to numerical execution")
    parser.add_argument("--materialize", action="store_true", help="Generate local files only; do not import scientific code")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    index = manifest()
    if options.list:
        for name in index["experiments"]:
            if family is None or name == family or name.startswith(family + "/"):
                print(display_id(name))
        return 0
    if not options.experiment: parser.error("--experiment is required; no default fixed-endpoint case")
    spec = experiment(options.experiment, index)
    if family and family != spec["id"] and not spec["id"].startswith(family + "/"):
        parser.error("The selected experiment belongs to another family")
    if options.materialize:
        print(materialize(options.workspace, spec["id"], index)); return 0
    if not options.execute:
        print(json.dumps(describe(spec["id"], index), ensure_ascii=False, indent=2)); return 0
    arguments = options.args[1:] if options.args[:1] == ["--"] else options.args
    return execute(spec["id"], arguments, options.workspace, entry=options.entry, index=index, prepare_initial=options.prepare_initial)
