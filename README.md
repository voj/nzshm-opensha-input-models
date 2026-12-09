# NZSHM Input Models

This repo contains all NZSHM input models such as the fault model, deformation models, paleo rates, etc.

## Model checks

Model files under `models/` are immutable and every dataset has a `<file>.meta.json` that lists its files with
SHA-256 hashes. The rules are in [docs/immutability-requirements.md](docs/immutability-requirements.md).

A meta file looks like this; apart from `files` its content is free-form:

```json
{
  "modelName": "CFM 1.0A",
  "files": {
    "cfm_1_0A_all.xml": "<sha256>",
    "cfm_1_0A_all.xml.FaultsByNameAlt.txt": "<sha256>"
  }
}
```

Run the checks locally before creating a PR (needs [uv](https://docs.astral.sh/uv/)):

```sh
uv run scripts/check_models.py                            # same checks as CI, against origin/main
uv run scripts/check_models.py --label can_modify_model   # simulate a PR label
uv run scripts/check_models.py --add-hashes               # fill empty hashes ("") in meta files
uv run scripts/check_models.py --strip-bom --add-hashes   # remove BOMs from new files, then hash
```

New datasets are validated with the jar configured in `model-checks.json` (needs Java 21).
`validationTypes` maps model-type folders to the validator's types; add an entry when adding a new model type.
`model-checks.json` also lists the legacy files that have no meta file.

To modify existing files, the PR needs the label `can_modify_meta` (meta files only) or `can_modify_model` (all files).

Run the tests with `uv run pytest`. The integration tests download the validator jar and need Java 21; skip them with `uv run pytest -m "not integration"`.
