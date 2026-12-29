"""Map registered path tokens to a workspace without changing numeric data."""
from __future__ import annotations

import json
import re
from pathlib import Path


def relocate_text(text, source_root, workspace):
    old = str(source_root).rstrip("/\\")
    new = str(workspace).replace("\\", "/")
    forms = {old, old.replace("\\", "/"), old.replace("\\", "\\\\"),
             old.replace("\\", "/").replace("/", "\\/")}
    for prefix in sorted(forms, key=len, reverse=True):
        text = text.replace(prefix, new)
    return text


def relocate_json(value, source_root, workspace):
    if isinstance(value, dict):
        return {relocate_text(k, source_root, workspace): relocate_json(v, source_root, workspace) for k, v in value.items()}
    if isinstance(value, list):
        return [relocate_json(v, source_root, workspace) for v in value]
    if isinstance(value, str):
        return relocate_text(value, source_root, workspace)
    return value


def portable_pythonpath(text):
    """Adapt only inherited worker environment setup, never scientific code.

    Historical -S workers looked in ROOT/venv/Lib/site-packages. A fresh
    checkout may use .venv or a system interpreter, so retain the original
    PYTHONPATH assignment while supplying the launcher's installed packages.
    """
    pattern = r"str\((?:ROOT|BASE\.parent|PROJECT)\s*/\s*['\"]venv/Lib/site-packages['\"]\)"
    replacement = "__import__('os').environ['STACKELBERG_SITE_PACKAGES']"
    return re.subn(pattern, replacement, text)


def inside_repository(path, root):
    p = Path(path).resolve()
    if not p.is_relative_to(root):
        raise ValueError(f"Output/workspace must stay inside the new repository: {p}")
    return p
