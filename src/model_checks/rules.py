"""The repo rules, applied to a list of changes against a base ref.

Shared by check-pr (committed changes of a PR) and new-models (working tree). These rules are
about which files may be added or changed; the content of models (including meta files and
checksums) is validated by the nzshm-opensha jar.
"""
import subprocess
from pathlib import Path

from .common import (
    META_SUFFIX,
    file_entries,
    file_path,
    load_json,
    model_type,
)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def meta_listings(repo, all_paths):
    """Yield (meta file, [listed files], error) for every meta file; all paths repo-relative."""
    for path in sorted(p for p in all_paths if p.endswith(META_SUFFIX)):
        try:
            meta = load_json(Path(repo, path))
        except ValueError as e:  # bad JSON or bad encoding
            yield path, [], e
            continue
        yield path, [file_path(path, entry["path"]) for entry in file_entries(meta)], None


def check_changes(r, repo, configs, changes, all_paths, immutable, allow_non_model=False):
    """Apply the file rules. Returns the added and modified meta files (to be validated by the jar).

    changes:   [(status, path, detail)], status "A" (added), "M" (content modified),
               anything else is a disallowed change (deleted, mode change, ...); detail for messages
    all_paths: every file under models/ in the checked tree (for collisions and file listings)
    immutable: callback for changes to existing data (error, or warning when overridden)
    """
    added, metas = [], []
    for status, path, detail in changes:
        if not path.startswith("models/"):
            if not allow_non_model:
                r.err(f"{path}: change outside models/ needs the 'allow-non-model-changes' label")
            continue
        if model_type(path) not in configs:
            r.err(f"{path}: not inside a configured model folder")
            continue
        if status == "A":
            added.append(path)
        else:
            immutable(f"{path}: existing files under models/ are immutable ({detail})")
        if status in ("A", "M") and path.endswith(META_SUFFIX):
            metas.append(path)

    # case-insensitive collisions of new files with any file or folder (existing ones first,
    # so the new path is the one reported)
    added_set = set(added)
    seen = {}
    for p in sorted(set(all_paths) | added_set, key=lambda p: (p in added_set, p)):
        parts = p.split("/")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            other = seen.setdefault(prefix.lower(), prefix)
            if other != prefix and p in added_set:
                r.err(f"{p}: {prefix} collides with {other} on case-insensitive filesystems")
                break

    # file lists of all metas: listed files exist and belong to one meta only
    existing = set(all_paths)
    listed_by = {}
    for path, files, error in meta_listings(repo, all_paths):
        if error:
            r.err(f"{path}: invalid JSON: {error}")
        for fp in files:
            if fp not in existing:
                r.err(f"{path}: listed file {fp} not found")
            other = listed_by.setdefault(fp, path)
            if other != path:
                r.err(f"{path}: listed file {fp} is also listed by {other}")

    for path in added:
        if not path.endswith(META_SUFFIX) and path not in listed_by:
            r.err(f"{path}: not listed in any meta file")

    return metas


def changed_models(repo, changes, all_paths):
    """Meta files of models with changed or deleted files (not added ones).

    A changed meta file is its own model. A changed data file belongs to the meta file that lists it,
    or else to its sidecar <file>.meta.json (convention of older models without a files list).
    Returns (meta files that still exist, changed paths that belong to no model).
    """
    metas = {p for p in all_paths if p.endswith(META_SUFFIX)}
    owner = {fp: m for m, files, _ in meta_listings(repo, all_paths) for fp in files}

    found, unmapped = set(), []
    for status, path, _ in changes:
        if status == "A" or not path.startswith("models/"):
            continue
        if path.endswith(META_SUFFIX):
            if path in metas:  # deleted meta files can't be validated
                found.add(path)
            continue
        m = owner.get(path) or (path + META_SUFFIX if path + META_SUFFIX in metas else None)
        if m:
            found.add(m)
        else:
            unmapped.append(path)
    return sorted(found), unmapped
