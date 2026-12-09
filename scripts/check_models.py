#!/usr/bin/env python3
"""Check the input model rules in docs/immutability-requirements.md.

Compares the working tree (including uncommitted and untracked files) against
the merge-base with origin/main. Used both locally and by CI.
"""

import argparse
import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

MODELS = "models"
META_SUFFIX = ".meta.json"
BOM = b"\xef\xbb\xbf"
CONFIG = "model-checks.json"
CAN_MODIFY_MODEL = "can_modify_model"
CAN_MODIFY_META = "can_modify_meta"
JAVA_VERSION = 21
HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class Error(NamedTuple):
    path: str
    rule: str
    message: str

    def __str__(self):
        return f"{self.path}: [{self.rule}] {self.message}"


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout


def git_paths(root, *args):
    """Run git with -z and paths limited to models/."""
    return [p for p in git(root, *args, "-z", "--", MODELS).split("\0") if p]


def is_meta(path):
    return path.endswith(META_SUFFIX)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_json(path):
    return json.loads(Path(path).read_bytes())


class Repo:
    """Model files in the working tree and their changes relative to the base."""

    def __init__(self, root, base_ref):
        self.root = Path(root)
        base = git(root, "merge-base", base_ref, "HEAD").strip()
        # path -> "A" (added) | "M" (modified) | "D" (deleted)
        self.changes = {}
        diff = git_paths(root, "diff", "--name-status", "--no-renames", base)
        for status, path in zip(diff[::2], diff[1::2]):
            self.changes[path] = status if status in ("A", "D") else "M"
        for path in git_paths(root, "ls-files", "-o", "--exclude-standard"):
            self.changes[path] = "A"
        self.files = sorted(
            p
            for p in set(git_paths(root, "ls-files", "-co", "--exclude-standard"))
            if (self.root / p).is_file()
        )

    def added(self, path):
        return self.changes.get(path) == "A"


def check_metas(repo, config):
    """Rules M1-M8."""
    errors = []
    exempt = set(config.get("exemptFiles", []))
    by_folder = defaultdict(list)
    for path in repo.files:
        by_folder[posixpath.dirname(path)].append(posixpath.basename(path))
    owners = defaultdict(list)

    for meta in (p for p in repo.files if is_meta(p)):
        folder, meta_name = posixpath.split(meta)
        base = meta_name[: -len(META_SUFFIX)]
        try:
            content = load_json(repo.root / meta)
        except ValueError as e:
            errors.append(Error(meta, "M2", f"invalid JSON: {e}"))
            continue
        listed = content.get("files") if isinstance(content, dict) else None
        if not isinstance(listed, dict):
            errors.append(Error(meta, "M2", 'missing "files" object'))
            continue

        for name, expected_hash in listed.items():
            path = posixpath.join(folder, name)
            if "/" in name or not name.startswith(base) or is_meta(name):
                errors.append(Error(meta, "M4", f"{name}: listed file must be in the same folder and start with {base}"))
                continue
            owners[path].append(meta)
            if path not in repo.files:
                errors.append(Error(meta, "M5", f"{name}: listed file does not exist"))
            elif not isinstance(expected_hash, str) or not HASH_RE.match(expected_hash):
                errors.append(Error(meta, "M3", f"{name}: missing or malformed SHA-256 hash"))
            elif sha256(repo.root / path) != expected_hash:
                errors.append(Error(meta, "M8", f"{name}: hash does not match file content"))

        for name in by_folder[folder]:
            if name.startswith(base) and not is_meta(name) and name not in listed:
                errors.append(Error(meta, "M2", f"{name}: dataset file is not listed"))

    for path in repo.files:
        if is_meta(path) or path in exempt:
            continue
        if not owners[path]:
            errors.append(Error(path, "M6", "not listed in any meta file"))
        elif len(owners[path]) > 1:
            errors.append(Error(path, "M6", f"listed in multiple meta files: {', '.join(owners[path])}"))
    return errors


def check_changes(repo, labels):
    """Rules I1-I5 and M9."""
    errors = []
    can_model = CAN_MODIFY_MODEL in labels
    can_meta = can_model or CAN_MODIFY_META in labels
    for path, status in sorted(repo.changes.items()):
        if status == "A":
            if posixpath.dirname(path) == MODELS:
                errors.append(Error(path, "I5", "new files must be inside a model-type folder"))
            elif (repo.root / path).read_bytes().startswith(BOM):
                errors.append(Error(path, "M9", "new file starts with a UTF-8 BOM (fix with --strip-bom)"))
            continue
        verb = "deleted" if status == "D" else "modified"
        if is_meta(path) and not can_meta:
            errors.append(Error(path, "I1", f"existing meta file {verb}; needs label {CAN_MODIFY_META} or {CAN_MODIFY_MODEL}"))
        elif not is_meta(path) and not can_model:
            rule = "I3" if CAN_MODIFY_META in labels else "I1"
            errors.append(Error(path, rule, f"existing model file {verb}; needs label {CAN_MODIFY_MODEL}"))
    return errors


def java_major(java):
    out = subprocess.run([java, "-version"], capture_output=True, text=True)
    m = re.search(r'version "(\d+)(?:\.(\d+))?', out.stderr + out.stdout)
    if not m:
        return None
    major = int(m.group(1))
    return int(m.group(2) or 0) if major == 1 else major


def download_jar(url, cache_dir):
    jar = cache_dir / f"validator-{hashlib.sha256(url.encode()).hexdigest()[:16]}.jar"
    if not jar.exists():
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = jar.with_suffix(".part")
        with urllib.request.urlopen(url) as response, open(tmp, "wb") as f:
            shutil.copyfileobj(response, f)
        tmp.replace(jar)
    return jar


def validate_new_datasets(repo, config, ci):
    """Rules V1-V5. Returns (errors, warnings). In CI, an unavailable validator is an error."""
    new_metas = sorted(p for p in repo.changes if repo.added(p) and is_meta(p) and p in repo.files)
    if not new_metas:
        return [], []
    url = config.get("jarUrl")
    if not url:
        return [], ["V5: jarUrl not configured in model-checks.json, skipping dataset validation"]
    if not config.get("validationMain"):
        return [Error(CONFIG, "V1", "jarUrl is set but validationMain is empty")], []

    def unavailable(message):
        return ([Error(CONFIG, "V3", message)], []) if ci else ([], [f"V3: {message}, skipping dataset validation"])

    java = shutil.which("java")
    major = java_major(java) if java else None
    if major is None or major < JAVA_VERSION:
        return unavailable(f"Java {JAVA_VERSION} not found")
    try:
        jar = download_jar(url, repo.root / ".cache")
    except OSError as e:
        return unavailable(f"cannot download {url}: {e}")

    errors, warnings = [], []
    types = config.get("validationTypes", {})
    for meta in new_metas:
        model_type = meta.split("/")[1]
        if model_type not in types:
            warnings.append(f"V3: {meta}: no validationTypes entry for {model_type} in {CONFIG}, skipping dataset validation")
            continue
        # The validator takes the data file and reads <data file>.meta.json next to it.
        data_file = "file://" + (repo.root / meta[: -len(META_SUFFIX)]).resolve().as_posix()
        cmd = [java, "-cp", str(jar), config["validationMain"], types[model_type], data_file]
        print("Validating:", " ".join(cmd[3:]), flush=True)
        result = subprocess.run(cmd, cwd=repo.root)
        if result.returncode != 0:
            errors.append(Error(meta, "V3", f"validator exited with code {result.returncode}"))
    return errors, warnings


def strip_boms(repo, all_files):
    for path in repo.files:
        if all_files or repo.added(path):
            file = repo.root / path
            data = file.read_bytes()
            if data.startswith(BOM):
                file.write_bytes(data[len(BOM):])
                print(f"Stripped BOM: {path}")


def add_hashes(repo, force):
    for meta in (p for p in repo.files if is_meta(p)):
        try:
            content = load_json(repo.root / meta)
        except ValueError:
            continue  # reported by check_metas
        listed = content.get("files") if isinstance(content, dict) else None
        if not isinstance(listed, dict):
            continue
        changed = False
        for name, old in listed.items():
            file = repo.root / posixpath.dirname(meta) / name
            if (force or not old) and "/" not in name and file.is_file():
                new = sha256(file)
                if new != old:
                    listed[name] = new
                    changed = True
        if changed:
            (repo.root / meta).write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"Updated hashes: {meta}")


def run(root, labels=(), base="origin/main", strip_bom=False, all_files=False,
        hashes=False, force=False, ci=False):
    """Apply requested fixes, then run all checks. Returns (errors, warnings)."""
    root = Path(root)
    config_file = root / CONFIG
    config = load_json(config_file) if config_file.exists() else {}
    repo = Repo(root, base)
    if strip_bom:
        strip_boms(repo, all_files)  # before hashing (L9)
    if hashes:
        add_hashes(repo, force)
    if strip_bom or hashes:
        repo = Repo(root, base)
    errors = check_metas(repo, config) + check_changes(repo, set(labels))
    v_errors, warnings = validate_new_datasets(repo, config, ci)
    return errors + v_errors, warnings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", action="append", default=[],
                        help=f"simulate a PR label, e.g. {CAN_MODIFY_MODEL} or {CAN_MODIFY_META} (repeatable)")
    parser.add_argument("--base", default="origin/main", help="branch to compare against (default: origin/main)")
    parser.add_argument("--add-hashes", action="store_true", help="fill empty hashes in meta files")
    parser.add_argument("--force", action="store_true", help="with --add-hashes: recompute all hashes")
    parser.add_argument("--strip-bom", action="store_true", help="remove a leading UTF-8 BOM from new model files")
    parser.add_argument("--all", action="store_true", help="with --strip-bom: strip all model files, not only new ones")
    args = parser.parse_args(argv)

    ci = os.environ.get("GITHUB_ACTIONS") == "true"
    root = git(".", "rev-parse", "--show-toplevel").strip()
    errors, warnings = run(root, args.label, args.base, args.strip_bom, args.all, args.add_hashes, args.force, ci)

    for w in warnings:
        print(f"::warning::{w}" if ci else f"WARNING: {w}")
    for e in errors:
        print(f"::error file={e.path},title={e.rule}::{e}" if ci else f"ERROR {e}")
    print(f"{len(errors)} error(s)" if errors else "All checks passed.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
