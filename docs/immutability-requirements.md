# Input Model Immutability – Requirements

Status: agreed, not yet implemented. Each requirement has an ID so we can check them off after implementation.

## Terms

- **Model-type folder**: a direct child folder of `models/`, e.g. `models/faultModels`. The folder name is the **model type**.
- **Dataset**: a set of files `<base-file-name>*` that sit in one folder inside a model-type folder, including its subfolders (e.g. `old/`).
- **Meta file**: `<base-file-name>.meta.json`. It describes one dataset.
- **Model file**: any file under `models/`, including meta files.
- **Labels**: GitHub PR labels `can_modify_model` and `can_modify_meta`.

## 1. Meta files

- **M1** Each dataset has exactly one meta file, named `<base-file-name>.meta.json`.
- **M2** The meta file lists every file in its dataset, excluding itself.
- **M3** Each listed file has a SHA-256 hash of its raw bytes.
- **M4** Listed paths are relative to the meta file's folder. Each listed file sits in the same folder as the meta file, and its name starts with `<base-file-name>`.
- **M5** Each listed file exists.
- **M6** Each model file that is not a meta file is listed in exactly one meta file.
- **M7** Apart from the file list and hashes, meta content is free-form, so no other fields are required.
- **M8** Every hash in every meta file matches the file's content. This is checked on every PR, for all metas, not only changed ones.
- **M9** New model files do not start with a UTF-8 BOM.

## 2. Immutability

- **I1** Without a label, existing model files must not be modified, deleted or renamed. A rename counts as delete + add.
- **I2** With the `can_modify_model` label, existing model files may be modified, deleted or renamed. This label implies `can_modify_meta`.
- **I3** With the `can_modify_meta` label, existing meta files may be modified, but non-meta model files may not.
- **I4** A PR can always add new files.
- **I5** New files go inside a model-type folder, not directly in `models/`.
- **I6** A PR may add a new model-type folder.
- **I7** Files outside `models/` are not restricted by these rules.

## 3. Existing data (migration)

- **E1** A one-time migration PR labelled `can_modify_meta` adds file lists and hashes to all existing meta files.
- **E2** Existing data files that have no meta file are exempt from M1 and M6. They stay immutable under I1.
  - At the time of writing, there are 12 such files, e.g. `faultModels/cfm_1_0_dfc0_66_all.xml` and `faultModels/namedFaultDefinitions.csv`.
- **E3** After migration, `main` passes every check in this document.

## 4. Dataset validation (Java validator)

- **V1** A config file in the repo specifies:
  - the S3 URL of the validator jar (`nzshm-opensha.jar`). The URL is pinned to a version, so the config is the version pin.
  - the `validationMain`, one global value for all model types (currently `nz.cri.gns.NZSHM22.opensha.inputs.ValidateInputs`).
  - `validationTypes`, mapping each model-type folder name to the validator's type name, e.g. `faultModels` → `fault`.
- **V2** The jar is public. Downloading it needs no credentials.
- **V3** Each new dataset, meaning a newly added meta file, is validated by running:
  `java -cp nzshm-opensha.jar <validationMain> <validator-type> file://<absolute-path-to-data-file>`
  - It runs on Java 21.
  - `<validator-type>` is the `validationTypes` entry for the model-type folder. If there is none, validation of that dataset is skipped with a visible warning.
  - The data file is the meta file's path without `.meta.json`. The validator reads the meta file next to it.
  - A non-zero exit code fails the check.
- **V4** Only new datasets are validated. Datasets that are modified under a label are not.
- **V5** If the jar URL is not configured, validation is skipped with a visible warning instead of failing. This applies until the jar exists.

## 5. CI

- **C1** A GitHub Actions workflow checks all requirements in sections 1, 2 and 4.
- **C2** It runs on PRs targeting `main`, and re-runs when PR labels are added or removed.
- **C3** It is a required status check for merging into `main`.
- **C4** The failure output names each offending file and the rule it broke.

## 6. Local tool

- **L1** A command-line tool validates the current branch the same way CI would, so it can be run before creating a PR.
- **L2** The tool and CI share one implementation of the checks, so their results cannot diverge.
- **L3** It compares the working tree, including uncommitted and untracked files, against `origin/main`.
- **L4** Labels are simulated with options, e.g. `--label can_modify_model`.
- **L5** It runs the jar validation (section 4). If Java 21 or the jar is unavailable, it skips that step with a visible warning.
- **L6** It reports failures the same way CI does (C4), and exits non-zero on failure.
- **L7** Add-hashes option: fills empty hashes in meta files, which are assumed to already list their files. This works on any meta, new or existing.
  - Existing hashes are not overwritten unless a force option is given.
  - Whether the resulting changes are allowed is decided by the immutability rules, not by the tool.
- **L8** Strip-BOM option: removes a leading UTF-8 BOM from model files so they become plain UTF-8.
  - By default, only new files are stripped.
  - All model files are stripped on request. Changing existing files then needs `can_modify_model`.
- **L9** If both options are used, BOM stripping runs before hashing, so the hashes match the stripped content.
