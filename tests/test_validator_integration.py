"""Runs the real validator jar from model-checks.json on real datasets.

Needs Java 21 and network access for the first download (cached in .cache/).
Skipped locally when either is missing; fails in CI. Deselect with `-m "not integration"`.
"""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import check_models
from check_models import CONFIG, JAVA_VERSION, run

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parent.parent

# One known-good dataset per validationTypes entry, as (folder, data file).
SAMPLES = {
    "faultModels": ("models/faultModels", "cfm_1_0A_all.xml"),
    "deformationModels": ("models/deformationModels/sliprateperturbations",
                          "dm_hk_creepingtrench_Mmin7pt5_exp_perturbation1a.csv"),
}


def unavailable(message):
    if os.environ.get("CI"):
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="module")
def config():
    return json.loads((ROOT / CONFIG).read_text())


@pytest.fixture(scope="module")
def jar(config):
    java = shutil.which("java")
    major = check_models.java_major(java) if java else None
    if major is None or major < JAVA_VERSION:
        unavailable(f"Java {JAVA_VERSION} not found")
    try:
        return check_models.download_jar(config["jarUrl"], ROOT / ".cache")
    except OSError as e:
        unavailable(f"cannot download {config['jarUrl']}: {e}")


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, config, jar):
    """An empty repo with the real config on origin/main and the jar pre-cached."""
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "test")
    git(tmp_path, "config", "commit.gpgsign", "false")
    (tmp_path / CONFIG).write_text(json.dumps({**config, "exemptFiles": []}))
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "base")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    (tmp_path / ".cache").mkdir()
    (tmp_path / ".cache" / jar.name).symlink_to(jar)
    return tmp_path


def copy_dataset(repo, folder, data_file):
    """Copy a dataset and its meta file from this repo into `repo` as a new dataset."""
    meta = f"{data_file}{check_models.META_SUFFIX}"
    for name in [meta, *json.loads((ROOT / folder / meta).read_text())["files"]]:
        (repo / folder).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / folder / name, repo / folder / name)
    return repo / folder / data_file


def test_samples_cover_validation_types(config):
    assert set(SAMPLES) == set(config["validationTypes"])


@pytest.mark.parametrize("model_type", sorted(SAMPLES))
def test_real_dataset_is_valid(repo, model_type):
    copy_dataset(repo, *SAMPLES[model_type])
    errors, warnings = run(repo, ci=True)
    assert errors == []
    assert not any(w.startswith(("V3", "V5")) for w in warnings)


@pytest.mark.parametrize("model_type", sorted(SAMPLES))
def test_corrupt_dataset_is_rejected(repo, model_type):
    data = copy_dataset(repo, *SAMPLES[model_type])
    with data.open("ab") as f:
        f.write(b"\nnot, a, valid, row\n")  # junk after the XML root / a non-numeric CSV row
    meta = Path(f"{data}{check_models.META_SUFFIX}")
    content = json.loads(meta.read_text())
    content["files"][data.name] = hashlib.sha256(data.read_bytes()).hexdigest()
    meta.write_text(json.dumps(content, indent=2) + "\n")
    errors, _ = run(repo, ci=True)
    assert [(e.rule, e.path) for e in errors] == [("V3", str(meta.relative_to(repo)))]
