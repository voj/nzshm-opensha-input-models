import os

import pytest

from model_checks import check_pr

from .conftest import VALIDATE, git


def run(repo, monkeypatch, *, base="main", rules=None, jar=None):
    """Commit the working tree and run check-pr against base; returns (exit code, output)."""
    repo.commit("pr")
    args = ["check-pr", "--rules", str(rules or repo.path), "--repo", str(repo.path), "--base", base]
    if jar:
        args += ["--jar", jar]
    monkeypatch.setattr("sys.argv", args)
    with pytest.raises(SystemExit) as e:
        check_pr.main()
    return e.value.code


def errors(capsys):
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("ERROR")]


def test_new_model_passes(repo, monkeypatch, capsys):
    repo.add_model("new", files={"new.xml": "<x/>", "new.xml.FaultsByNameAlt.txt": "t"})
    assert run(repo, monkeypatch) == 0, errors(capsys)


def test_several_models_and_subfolders(repo, monkeypatch, capsys):
    repo.add_model("a")
    repo.add_model("b", folder="models/faultModels/sub/deeper")
    repo.add_model("c", folder="models/deformationModels")
    assert run(repo, monkeypatch) == 0, errors(capsys)


def test_no_changes_passes(repo, monkeypatch):
    assert run(repo, monkeypatch) == 0


@pytest.mark.parametrize("action", ["modify", "delete", "rename", "chmod"])
def test_existing_data_is_immutable(repo, monkeypatch, capsys, action):
    f = repo.path / "models/faultModels/existing.csv"
    if action == "modify":
        f.write_text("changed\n")
    elif action == "delete":
        f.unlink()
    elif action == "rename":
        f.rename(f.with_name("renamed.csv"))
    elif action == "chmod":
        os.chmod(f, 0o755)
    assert run(repo, monkeypatch) == 1
    assert any("existing.csv: existing files under models/ are immutable" in e for e in errors(capsys))


def test_override_turns_immutability_into_warnings(repo, monkeypatch, capsys):
    monkeypatch.setenv("ALLOW_MODEL_CHANGES", "true")
    (repo.path / "models/faultModels/existing.csv").write_text("changed\n")
    (repo.path / "models/deformationModels/existing_dm.csv").unlink()
    (repo.path / "models/deformationModels/existing_dm.meta.json").unlink()
    assert run(repo, monkeypatch) == 0
    assert capsys.readouterr().out.count("(allowed by modify_models)") == 3


def test_changes_outside_models_need_label(repo, monkeypatch, capsys):
    repo.write("README.md", "changed\n")
    assert run(repo, monkeypatch) == 1
    assert any("allow-non-model-changes" in e for e in errors(capsys))

    monkeypatch.setenv("ALLOW_NON_MODEL_CHANGES", "true")
    assert run(repo, monkeypatch) == 0


def test_meta_files_are_immutable_unless_overridden(repo, monkeypatch, capsys):
    m = "models/faultModels/existing.meta.json"
    data = repo.read_json(m)
    data["owner"] = "someone"
    data["deprecated"] = {"date": "2026-11", "reason": "old"}
    repo.write_json(m, data)
    assert run(repo, monkeypatch) == 1
    assert errors(capsys) == [f"ERROR: {m}: existing files under models/ are immutable (status M, mode 100644->100644)"]

    monkeypatch.setenv("ALLOW_MODEL_CHANGES", "true")
    assert run(repo, monkeypatch) == 0


def test_unlisted_file(repo, monkeypatch, capsys):
    repo.add_model("new")
    repo.write("models/faultModels/stray.csv", "s\n")
    assert run(repo, monkeypatch) == 1
    assert errors(capsys) == ["ERROR: models/faultModels/stray.csv: not listed in any meta file"]


def test_invalid_json(repo, monkeypatch, capsys):
    repo.write("models/faultModels/bad.meta.json", "{nope")
    assert run(repo, monkeypatch) == 1
    assert any("invalid JSON" in e for e in errors(capsys))


@pytest.mark.parametrize("folder, file, other", [
    # new file vs existing file
    ("models/faultModels", "Existing.csv", "models/faultModels/existing.csv"),
    # new folder vs existing folder
    ("models/faultModels/Sub", "a.csv", "models/faultModels/sub"),
    # new file vs existing folder
    ("models/faultModels", "SUB", "models/faultModels/sub"),
])
def test_case_collision_with_existing(repo, monkeypatch, capsys, folder, file, other):
    repo.add_model("b", folder="models/faultModels/sub")
    repo.commit("base2")
    base = git(repo.path, "rev-parse", "HEAD").strip()
    repo.add_model("a", folder=folder, files={file: "x\n"})
    assert run(repo, monkeypatch, base=base) == 1
    errs = errors(capsys)
    assert any(e.startswith(f"ERROR: {folder}/{file}:") and f"collides with {other}" in e for e in errs), errs


def test_case_collision_between_new_files(repo, monkeypatch, capsys):
    repo.add_model("a", files={"x.csv": "x\n"})
    repo.add_model("b", files={"X.csv": "x\n"})
    assert run(repo, monkeypatch) == 1
    assert sum("collides with" in e for e in errors(capsys)) == 1


def test_existing_collisions_ignored(repo, monkeypatch, capsys):
    """Collisions among files already on the base branch aren't this PR's problem."""
    repo.write("models/faultModels/old.csv.meta.json", "{}")
    repo.write("models/faultModels/OLD.csv.meta.json", "{}")
    monkeypatch.setenv("ALLOW_NON_MODEL_CHANGES", "true")
    repo.commit("legacy clash")
    base = git(repo.path, "rev-parse", "HEAD").strip()
    repo.add_model("new")
    assert run(repo, monkeypatch, base=base) == 0, errors(capsys)

def test_unconfigured_model_folder(repo, monkeypatch, capsys):
    repo.write("models/newType/x.csv", "x\n")
    assert run(repo, monkeypatch) == 1
    assert errors(capsys) == ["ERROR: models/newType/x.csv: not inside a configured model folder"]


def test_file_directly_in_models(repo, monkeypatch, capsys):
    repo.write("models/loose.csv", "x\n")
    assert run(repo, monkeypatch) == 1
    assert any("loose.csv: not inside a configured model folder" in e for e in errors(capsys))


def test_validation_command(repo, monkeypatch, capsys, jar):
    repo.set_validation("faultModels", VALIDATE)
    monkeypatch.setenv("ALLOW_NON_MODEL_CHANGES", "true")
    repo.commit("config")
    base = git(repo.path, "rev-parse", "HEAD").strip()

    repo.add_model("ok")
    assert run(repo, monkeypatch, base=base, jar=jar) == 0, errors(capsys)
    assert "running:" in capsys.readouterr().out

    repo.add_model("bad", crustal=False)
    assert run(repo, monkeypatch, base=base, jar=jar) == 1
    assert errors(capsys) == ["ERROR: models/faultModels/bad.meta.json: validation failed"]


def test_validation_needs_jar(repo, monkeypatch, capsys):
    repo.set_validation("faultModels", VALIDATE)
    monkeypatch.setenv("ALLOW_NON_MODEL_CHANGES", "true")
    repo.add_model("ok")
    assert run(repo, monkeypatch) == 1
    assert any("no --jar" in e for e in errors(capsys))


def test_validation_skipped_when_other_errors(repo, monkeypatch, capsys, jar):
    repo.set_validation("faultModels", VALIDATE)
    monkeypatch.setenv("ALLOW_NON_MODEL_CHANGES", "true")
    repo.add_model("bad", crustal=False)
    repo.write("models/faultModels/stray.csv", "s\n")
    assert run(repo, monkeypatch, jar=jar) == 1
    assert "running:" not in capsys.readouterr().out


def test_rules_come_from_rules_dir(repo, monkeypatch, capsys, tmp_path):
    """A PR that loosens its own rules is still checked against the rules checkout."""
    import shutil
    rules = tmp_path / "rules"
    shutil.copytree(repo.path / "config", rules / "config")
    monkeypatch.setenv("ALLOW_NON_MODEL_CHANGES", "true")
    repo.write("models/newType/x.csv", "x\n")
    repo.write_json("config/models/newType.json", {"name": "New", "path": "newType", "validation": None})
    assert run(repo, monkeypatch) == 1  # still fails: x.csv is not listed
    capsys.readouterr()
    repo.add_model("x", folder="models/newType", files={"x.csv": "x\n"})
    assert run(repo, monkeypatch) == 0, errors(capsys)
    assert run(repo, monkeypatch, rules=rules) == 1
    assert any("newType/x.csv: not inside a configured model folder" in e for e in errors(capsys))


@pytest.fixture
def validating_base(repo, monkeypatch):
    """Commit a validation command for both model types; returns that commit as base."""
    repo.set_validation("faultModels", VALIDATE)
    repo.set_validation("deformationModels", VALIDATE)
    repo.commit("config")
    monkeypatch.setenv("ALLOW_MODEL_CHANGES", "true")
    return git(repo.path, "rev-parse", "HEAD").strip()


def ran(out):
    return sorted(line.split()[-2] for line in out.splitlines() if line.startswith("running:"))


def test_changed_data_file_validates_its_model(repo, monkeypatch, capsys, jar, validating_base):
    repo.write("models/faultModels/existing.csv", "changed\n")
    assert run(repo, monkeypatch, base=validating_base, jar=jar) == 0, errors(capsys)
    assert ran(capsys.readouterr().out) == ["models/faultModels/existing.meta.json"]


def test_changed_meta_is_validated(repo, monkeypatch, capsys, jar, validating_base):
    m = "models/faultModels/existing.meta.json"
    data = repo.read_json(m)
    data["crustal"] = False
    repo.write_json(m, data)
    assert run(repo, monkeypatch, base=validating_base, jar=jar) == 1
    assert errors(capsys) == [f"ERROR: {m}: validation failed"]


def test_new_and_changed_models_validated_once(repo, monkeypatch, capsys, jar, validating_base):
    repo.add_model("new")
    repo.write("models/deformationModels/existing_dm.csv", "changed\n")
    m = "models/deformationModels/existing_dm.meta.json"
    data = repo.read_json(m)
    data["owner"] = "someone"
    repo.write_json(m, data)
    assert run(repo, monkeypatch, base=validating_base, jar=jar) == 0, errors(capsys)
    assert ran(capsys.readouterr().out) == [m, "models/faultModels/new.meta.json"]


def test_legacy_sidecar_meta(repo, monkeypatch, capsys, jar, validating_base):
    """Older models have no files list: x.csv belongs to x.csv.meta.json."""
    repo.write("models/faultModels/legacy.csv", "l\n")
    repo.write_json("models/faultModels/legacy.csv.meta.json", {"modelName": "legacy", "crustal": True})
    repo.commit("legacy")
    base = git(repo.path, "rev-parse", "HEAD").strip()
    repo.write("models/faultModels/legacy.csv", "changed\n")
    assert run(repo, monkeypatch, base=base, jar=jar) == 0, errors(capsys)
    assert ran(capsys.readouterr().out) == ["models/faultModels/legacy.csv.meta.json"]


def test_unlisted_changed_file_warns(repo, monkeypatch, capsys, jar, validating_base):
    repo.write("models/faultModels/orphan.csv", "o\n")
    monkeypatch.setenv("ALLOW_NON_MODEL_CHANGES", "true")
    repo.commit("orphan")  # bypasses the listing rule: committed straight to the base
    base = git(repo.path, "rev-parse", "HEAD").strip()
    repo.write("models/faultModels/orphan.csv", "changed\n")
    assert run(repo, monkeypatch, base=base, jar=jar) == 0
    out = capsys.readouterr().out
    assert "orphan.csv: changed, but no meta file lists it; not validated" in out
    assert ran(out) == []


def test_deleted_model_not_validated(repo, monkeypatch, capsys, jar, validating_base):
    (repo.path / "models/faultModels/existing.csv").unlink()
    (repo.path / "models/faultModels/existing.meta.json").unlink()
    assert run(repo, monkeypatch, base=validating_base, jar=jar) == 0, errors(capsys)
    assert ran(capsys.readouterr().out) == []


def test_changed_models_not_validated_without_override(repo, monkeypatch, capsys, jar, validating_base):
    monkeypatch.delenv("ALLOW_MODEL_CHANGES")
    repo.write("models/faultModels/existing.csv", "changed\n")
    assert run(repo, monkeypatch, base=validating_base, jar=jar) == 1
    assert ran(capsys.readouterr().out) == []


EXISTING_META = "models/faultModels/existing.meta.json"


def list_in_existing(repo, name):
    data = repo.read_json(EXISTING_META)
    data["files"].append({"path": name})
    repo.write_json(EXISTING_META, data)


def test_modified_meta_may_list_new_and_existing_files(repo, monkeypatch, capsys):
    monkeypatch.setenv("ALLOW_MODEL_CHANGES", "true")
    repo.write("models/faultModels/extra.csv", "x\n")
    list_in_existing(repo, "extra.csv")
    assert run(repo, monkeypatch) == 0, errors(capsys)


def test_modified_meta_lists_missing_file(repo, monkeypatch, capsys):
    monkeypatch.setenv("ALLOW_MODEL_CHANGES", "true")
    list_in_existing(repo, "missing.csv")
    assert run(repo, monkeypatch) == 1
    assert errors(capsys) == [f"ERROR: {EXISTING_META}: listed file models/faultModels/missing.csv not found"]


@pytest.mark.parametrize("content", [b"{nope", b"\xff\xfe{\x00"])
def test_modified_meta_unreadable(repo, monkeypatch, capsys, content):
    monkeypatch.setenv("ALLOW_MODEL_CHANGES", "true")
    repo.write(EXISTING_META, content)
    assert run(repo, monkeypatch) == 1
    assert any(f"{EXISTING_META}: invalid JSON" in e for e in errors(capsys))


def test_deleted_data_file_still_listed(repo, monkeypatch, capsys):
    monkeypatch.setenv("ALLOW_MODEL_CHANGES", "true")
    (repo.path / "models/faultModels/existing.csv").unlink()
    assert run(repo, monkeypatch) == 1
    assert errors(capsys) == [f"ERROR: {EXISTING_META}: listed file models/faultModels/existing.csv not found"]


def test_metas_must_not_share_files(repo, monkeypatch, capsys):
    """A new meta may not list a file that an untouched meta already lists."""
    m = repo.add_model("new", files={"existing.csv": "existing,data\n"})
    assert run(repo, monkeypatch) == 1
    assert errors(capsys) == [
        f"ERROR: {m}: listed file models/faultModels/existing.csv is also listed by {EXISTING_META}"
    ]


def test_new_meta_may_list_unowned_existing_file(repo, monkeypatch, capsys):
    repo.write("models/faultModels/orphan.csv", "o\n")
    repo.commit("orphan")
    base = git(repo.path, "rev-parse", "HEAD").strip()
    repo.add_model("new", files={"orphan.csv": "o\n"})
    assert run(repo, monkeypatch, base=base) == 0, errors(capsys)


def test_bom_accepted(repo, monkeypatch, capsys):
    m = repo.add_model("new", files={"new.csv": b"\xef\xbb\xbfa\n"})
    repo.write(m, b"\xef\xbb\xbf" + (repo.path / m).read_bytes())
    assert run(repo, monkeypatch) == 0, errors(capsys)
