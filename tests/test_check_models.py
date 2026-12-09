import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

import check_models
from check_models import BOM, main, run

FM = "models/faultModels"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def write(root, path, data):
    file = Path(root) / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data if isinstance(data, bytes) else data.encode())


def write_meta(root, path, files, **extra):
    write(root, path, json.dumps({**extra, "files": files}, indent=2) + "\n")


def add_dataset(root, folder, base, files):
    """Write a dataset {name: content} plus a meta file with correct hashes."""
    for name, data in files.items():
        write(root, f"{folder}/{name}", data)
    write_meta(root, f"{folder}/{base}.meta.json", {name: sha(data.encode()) for name, data in files.items()})


@pytest.fixture
def repo(tmp_path):
    """A repo whose origin/main has one valid dataset and one exempt file."""
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "test")
    git(tmp_path, "config", "commit.gpgsign", "false")
    add_dataset(tmp_path, FM, "a.xml", {"a.xml": "<a/>", "a.xml.extra.txt": "extra"})
    write(tmp_path, f"{FM}/legacy.csv", "x,y\n")
    write(tmp_path, "model-checks.json", json.dumps({
        "jarUrl": "", "validationMain": "Main", "validationTypes": {"faultModels": "fault", "newType": "new"},
        "exemptFiles": [f"{FM}/legacy.csv"]}))
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "base")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    return tmp_path


def rules(root, *labels, **kwargs):
    errors, _ = run(root, labels, **kwargs)
    return sorted((e.rule, e.path) for e in errors)


def set_config(root, **values):
    config = json.loads((root / "model-checks.json").read_text())
    write(root, "model-checks.json", json.dumps({**config, **values}))


# --- section 1: meta files ---

def test_base_passes(repo):
    assert rules(repo) == []


def test_new_dataset_passes(repo):
    add_dataset(repo, "models/newType/sub", "b.csv", {"b.csv": "1", "b.csv.extra": "2"})
    assert rules(repo) == []


def test_committed_new_dataset_passes(repo):
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "add b")
    assert rules(repo) == []


def test_missing_meta(repo):
    write(repo, f"{FM}/b.csv", "1")
    assert rules(repo) == [("M6", f"{FM}/b.csv")]


def test_unlisted_dataset_file(repo):
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    write(repo, f"{FM}/b.csv.extra", "2")
    assert rules(repo) == [("M2", f"{FM}/b.csv.meta.json"), ("M6", f"{FM}/b.csv.extra")]


def test_missing_files_object(repo):
    write(repo, f"{FM}/b.csv", "1")
    write(repo, f"{FM}/b.csv.meta.json", '{"name": "b"}')
    assert rules(repo) == [("M2", f"{FM}/b.csv.meta.json"), ("M6", f"{FM}/b.csv")]


def test_invalid_json(repo):
    write(repo, f"{FM}/b.csv", "1")
    write(repo, f"{FM}/b.csv.meta.json", "{")
    assert rules(repo) == [("M2", f"{FM}/b.csv.meta.json"), ("M6", f"{FM}/b.csv")]


@pytest.mark.parametrize("hash_value", ["", "abc", None])
def test_missing_hash(repo, hash_value):
    write(repo, f"{FM}/b.csv", "1")
    write_meta(repo, f"{FM}/b.csv.meta.json", {"b.csv": hash_value})
    assert rules(repo) == [("M3", f"{FM}/b.csv.meta.json")]


@pytest.mark.parametrize("name", ["other.csv", "sub/b.csv", "../b.csv"])
def test_listed_file_outside_dataset(repo, name):
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    meta = json.loads((repo / FM / "b.csv.meta.json").read_text())
    meta["files"][name] = sha(b"1")
    write(repo, f"{FM}/b.csv.meta.json", json.dumps(meta))
    assert rules(repo) == [("M4", f"{FM}/b.csv.meta.json")]


def test_listed_file_missing(repo):
    write_meta(repo, f"{FM}/b.csv.meta.json", {"b.csv": sha(b"1")})
    assert rules(repo) == [("M5", f"{FM}/b.csv.meta.json")]


def test_hash_mismatch_in_unchanged_meta(repo):
    # M8 is checked for all metas, also when only the data file changed (with label)
    write(repo, f"{FM}/a.xml", "<changed/>")
    assert rules(repo, "can_modify_model") == [("M8", f"{FM}/a.xml.meta.json")]


def test_bom_in_new_file(repo):
    add_dataset(repo, FM, "b.csv", {"b.csv": "﻿1"})
    assert rules(repo) == [("M9", f"{FM}/b.csv")]


def test_ignored_files_are_not_model_files(repo):
    write(repo, ".gitignore", "*.tmp\n")
    write(repo, f"{FM}/junk.tmp", "x")
    assert rules(repo) == []


# --- section 2: immutability ---

def modify_dataset(repo):
    add_dataset(repo, FM, "a.xml", {"a.xml": "<b/>", "a.xml.extra.txt": "extra"})


def test_modify_without_label(repo):
    modify_dataset(repo)
    assert rules(repo) == [("I1", f"{FM}/a.xml"), ("I1", f"{FM}/a.xml.meta.json")]


def test_modify_with_meta_label(repo):
    modify_dataset(repo)
    assert rules(repo, "can_modify_meta") == [("I3", f"{FM}/a.xml")]


def test_modify_with_model_label(repo):
    modify_dataset(repo)
    assert rules(repo, "can_modify_model") == []


def test_modify_meta_only(repo):
    meta = json.loads((repo / FM / "a.xml.meta.json").read_text())
    write(repo, f"{FM}/a.xml.meta.json", json.dumps({**meta, "description": "new"}))
    assert rules(repo) == [("I1", f"{FM}/a.xml.meta.json")]
    assert rules(repo, "can_modify_meta") == []
    assert rules(repo, "can_modify_model") == []


def test_unknown_labels_are_ignored(repo):
    assert rules(repo, "bug") == []


def test_delete_exempt_file(repo):
    (repo / FM / "legacy.csv").unlink()
    assert rules(repo) == [("I1", f"{FM}/legacy.csv")]
    assert rules(repo, "can_modify_model") == []


def test_rename_is_delete_and_add(repo):
    git(repo, "mv", f"{FM}/legacy.csv", f"{FM}/legacy2.csv")
    git(repo, "commit", "-q", "-m", "rename")
    assert rules(repo, "can_modify_model") == [("M6", f"{FM}/legacy2.csv")]
    assert rules(repo) == [("I1", f"{FM}/legacy.csv"), ("M6", f"{FM}/legacy2.csv")]


def test_new_file_directly_in_models(repo):
    write(repo, "models/b.csv", "1")
    write_meta(repo, "models/b.csv.meta.json", {"b.csv": sha(b"1")})
    assert rules(repo) == [("I5", "models/b.csv"), ("I5", "models/b.csv.meta.json")]


def test_files_outside_models_unrestricted(repo):
    write(repo, "README.md", "changed")
    (repo / "model-checks.json").unlink()
    assert rules(repo) == [("M6", f"{FM}/legacy.csv")]  # exemption list is gone


def test_compares_against_merge_base(repo):
    # main moves on after the branch was created: not a change of this branch
    git(repo, "checkout", "-q", "-b", "feature")
    git(repo, "checkout", "-q", "main")
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "main moves")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "checkout", "-q", "feature")
    assert rules(repo) == []


# --- section 6: fixes ---

def test_add_hashes(repo):
    write(repo, f"{FM}/b.csv", "1")
    write(repo, f"{FM}/b.csv.meta.json", '{"name": "b", "files": {"b.csv": ""}}')
    assert rules(repo, hashes=True) == []
    assert json.loads((repo / FM / "b.csv.meta.json").read_text()) == {"name": "b", "files": {"b.csv": sha(b"1")}}


def test_add_hashes_keeps_existing_unless_forced(repo):
    write(repo, f"{FM}/a.xml", "<changed/>")
    meta_before = (repo / FM / "a.xml.meta.json").read_bytes()
    assert rules(repo, "can_modify_model", hashes=True) == [("M8", f"{FM}/a.xml.meta.json")]
    assert (repo / FM / "a.xml.meta.json").read_bytes() == meta_before
    assert rules(repo, "can_modify_model", hashes=True, force=True) == []


def test_add_hashes_changes_follow_immutability_rules(repo):
    write(repo, f"{FM}/a.xml", "<changed/>")
    assert rules(repo, hashes=True, force=True) == [("I1", f"{FM}/a.xml"), ("I1", f"{FM}/a.xml.meta.json")]


def test_strip_bom_new_files_then_hash(repo):
    write(repo, f"{FM}/b.csv", BOM + b"1")
    write_meta(repo, f"{FM}/b.csv.meta.json", {"b.csv": ""})
    assert rules(repo, strip_bom=True, hashes=True) == []
    assert (repo / FM / "b.csv").read_bytes() == b"1"


def test_strip_bom_all(repo):
    add_dataset(repo, "models/x", "c.csv", {"c.csv": "1"})
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "c")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    write(repo, "models/x/c.csv", BOM + b"1")
    git(repo, "commit", "-q", "-am", "bom")  # existing file with BOM, unchanged vs. origin/main
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    assert rules(repo, strip_bom=True) == [("M8", "models/x/c.csv.meta.json")]
    assert (repo / "models/x/c.csv").read_bytes().startswith(BOM)
    assert rules(repo, strip_bom=True, all_files=True) == [("I1", "models/x/c.csv")]
    assert (repo / "models/x/c.csv").read_bytes() == b"1"


# --- section 4: validation ---

@pytest.fixture
def fake_java(tmp_path_factory, monkeypatch):
    """A `java` on PATH that logs its arguments and exits with $FAKE_JAVA_EXIT."""
    bin_dir = tmp_path_factory.mktemp("bin")
    log = bin_dir / "log"
    java = bin_dir / "java"
    java.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = -version ]; then echo "openjdk version \\"${FAKE_JAVA_VERSION:-21.0.1}\\"" >&2; exit 0; fi\n'
        f'echo "$@" >> {log}\n'
        "exit ${FAKE_JAVA_EXIT:-0}\n")
    java.chmod(java.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


@pytest.fixture
def jar_url(repo, tmp_path_factory):
    jar = tmp_path_factory.mktemp("jar") / "validator.jar"
    jar.write_bytes(b"jar")
    set_config(repo, jarUrl=jar.as_uri())
    return jar


def test_validation_skipped_without_jar_url(repo, fake_java):
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    errors, warnings = run(repo, ci=True)
    assert errors == [] and len(warnings) == 1 and "V5" in warnings[0]
    assert not fake_java.exists()


def test_validation_runs_for_new_datasets_only(repo, fake_java, jar_url):
    add_dataset(repo, "models/newType", "b.csv", {"b.csv": "1"})
    modify_dataset(repo)
    assert rules(repo, "can_modify_model") == []
    args = fake_java.read_text().split()
    assert args[0] == "-cp" and args[1].endswith(".jar")
    assert args[2:] == ["Main", "new", "file://" + (repo / "models/newType/b.csv").resolve().as_posix()]
    assert len(list((repo / ".cache").glob("*.jar"))) == 1


def test_validation_failure(repo, fake_java, jar_url, monkeypatch):
    monkeypatch.setenv("FAKE_JAVA_EXIT", "3")
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    assert rules(repo) == [("V3", f"{FM}/b.csv.meta.json")]


def test_validation_skipped_for_unmapped_type(repo, fake_java, jar_url):
    add_dataset(repo, "models/otherType", "b.csv", {"b.csv": "1"})
    errors, warnings = run(repo, ci=True)
    assert errors == [] and "otherType" in warnings[0]
    assert not fake_java.exists()


def test_jar_url_without_validation_main(repo, fake_java, jar_url):
    set_config(repo, validationMain="")
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    assert rules(repo) == [("V1", "model-checks.json")]


def test_no_validation_without_new_dataset(repo, fake_java, jar_url):
    assert rules(repo) == []
    assert not fake_java.exists()


def test_old_java_warns_locally_fails_in_ci(repo, fake_java, jar_url, monkeypatch):
    monkeypatch.setenv("FAKE_JAVA_VERSION", "17.0.2")
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    errors, warnings = run(repo)
    assert errors == [] and "Java 21" in warnings[0]
    assert rules(repo, ci=True) == [("V3", "model-checks.json")]


def test_unreachable_jar_warns_locally(repo, fake_java):
    set_config(repo, jarUrl=(repo / "missing.jar").as_uri())
    add_dataset(repo, FM, "b.csv", {"b.csv": "1"})
    errors, warnings = run(repo)
    assert errors == [] and "cannot download" in warnings[0]


@pytest.mark.parametrize("output,major", [('openjdk version "21.0.13.1"', 21), ('java version "1.8.0_402"', 8)])
def test_java_major(tmp_path, output, major):
    java = tmp_path / "java"
    java.write_text(f"#!/bin/sh\necho '{output}' >&2\n")
    java.chmod(0o755)
    assert check_models.java_major(str(java)) == major


# --- CLI ---

def test_main_output_and_exit_code(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert main([]) == 0
    modify_dataset(repo)
    assert main([]) == 1
    out = capsys.readouterr().out
    assert f"ERROR {FM}/a.xml: [I1]" in out
    assert main(["--label", "can_modify_model"]) == 0


def test_main_github_annotations(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    modify_dataset(repo)
    assert main([]) == 1
    assert f"::error file={FM}/a.xml,title=I1::" in capsys.readouterr().out
