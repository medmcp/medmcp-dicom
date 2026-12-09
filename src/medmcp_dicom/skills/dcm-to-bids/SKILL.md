---
name: dcm-to-bids
description: >
  Convert a DICOM directory tree into a BIDS-organised dataset with NIfTI images.
  Covers single-step NIfTI conversion and full BIDS layout creation.
  For .hdr/.img pairs (Analyze, NIfTI pairs) and FreeSurfer .mgz/.mgh files call
  convert_to_nifti instead of writing a script.
compatibility: Requires the medmcp-dicom MCP server (console script medmcp-dicom).
license: Apache-2.0
---

## Workflow — dcm-to-bids

### Step 1 — Gather inputs

Two paths are needed. Take them from the request when it names them; ask only for a
missing one, with a suggested path:
- **dicom_root**: root directory of the DICOM data (tool scans recursively)
- **output_dir**: where to write the BIDS dataset

The proposed dataset name is the last path component of `dicom_root` with `_bids`
appended (`/data/study_2024` → `study_2024_bids`).

### Step 2 — Check the sequence labels (MR data), before the proposal

Call `classify_series(dicom_root, summary_only=True)` now, before asking anything. Use
its `summary` and `needs_review_series`; every series with its evidence is in
`details_file` (do not read that file unless the user asks about a specific series).
Contrast `unknown` is not "no contrast".

### Step 3 — One proposal, one confirmation

Present the settings and the series to confirm together, with the actual values:

> **Proposed settings**
> - DICOM source: `/data/study_2024`
> - BIDS output: `/data/study_2024_bids`
> - Dataset name: `study_2024_bids`
> - Series: 119 MR series (93 T2w, 26 T1w; 27 with contrast `yes`)
>
> **Labels to confirm** (from the DICOM headers; converted either way)
> | Patient | # | Description | Label | Reason |
> |---|---|---|---|---|
> | PATIENT_021 | 301 | _T1_sT1W_2mm | T1w, contrast unknown | no contrast evidence in the header |
>
> Every series is converted; file names carry no contrast (`ce-`) label. Series you
> do not correct are reported with the labels above.
> Reply **yes** to proceed, or correct a label or the dataset name.

**Notes from an earlier index go into the same table.** When the folder was indexed
before (medmcp-cohort `index_dataset` / `summarize_dataset` in this chat, or the
folder's scan table quoted in the context) and a `tell_the_user` line flags series
to ask about first (e.g. "`_T2_Ax 3D FIESTA` (+38 more): named T2, but a gradient
echo; ask first"), add one row per flagged group to "Labels to confirm", with the
note as the Reason and the count (`+38 more`). They are part of this one proposal,
never a second question, and never dropped.

Leave out the "Labels to confirm" part when `needs_review_series` is empty and no
index note flags a series.
**Do not call `build_bids_dataset` until the user replies "yes" (or equivalent explicit
confirmation).** A different dataset name or a label correction counts as a reply:
confirm once more with the update. A "yes" confirms the settings and accepts the
labels as listed: do not ask about the listed series again.

### Step 4 — Full BIDS conversion

Right after the "yes", call `build_bids_dataset(dicom_root, output_dir, dataset_name,
anonymize=True)`.
- `anonymize=True` (default): subject labels are `sub-001`, `sub-002` … only.
- `anonymize=False`: source patient IDs are also written to `participants.tsv`.
  Only set this if the user explicitly asks for non-anonymous output.

Follow the `_render` instructions in the result.

In the answer, also list the series from `needs_review_series` (converted without a
`ce-` label, still unresolved) and any label corrections the user gave.
`build_bids_dataset` picks the BIDS suffix from the series description and never writes
a `ce-` entity. If `unclassified` is non-empty: display the unclassified series in a
separate section and ask the user how to handle them (rename manually, skip, or note
for later). Do **not** re-run the whole conversion just to fix suffix labels.

---

## Gotchas

- **Call on the dataset root**, not a subdirectory — the tool scans recursively.
- **No second question**: the needs-review series and any "ask first" index notes
  are part of the Step 3 proposal. After "yes", convert; never stop to ask about
  them again.
- **Non-MR data** (CT, PET only): `classify_series` labels MR series only; skip Step 2
  and leave the "Series" and "Labels to confirm" parts out of the proposal.
- **dcm2niix required**: `dcm2niix` must be on the PATH.
  If not installed, the tool returns a clear error with installation instructions.
  Do not retry; report the error and the install hint to the user.
- **PHI**: `anonymize=True` is the default. Never set `anonymize=False` unless
  the user explicitly requests non-anonymous output.
- **Research software**: flag any context that suggests clinical decision-making
  and stop. This package is not licensed for clinical use.
- **Unclassified series**: series that do not match any suffix rule are still
  converted and placed in `anat/` with a fallback suffix. They appear in the
  `unclassified` list so the user can review them.
- **Multi-echo sequences**: each echo is written as a separate NIfTI with an
  `_echo-N` label appended to the filename. This is BIDS-valid but the user
  should verify the echo ordering.
- **DWI series**: dcm2niix automatically produces `.bval` and `.bvec` files
  alongside the NIfTI. These are moved to the BIDS `dwi/` directory.
- **Duplicate series per session**: if two series map to the same
  sub/ses/suffix combination, `_run-01` / `_run-02` labels are added
  automatically.
- **BIDS layout, not MedMCP's file convention**: `build_bids_dataset` writes a raw
  BIDS dataset at the `output_dir` the user confirmed, in BIDS's own names
  (`sub-001/ses-01/anat/sub-001_ses-01_T1w.nii.gz`). Do not look for
  `_desc-` names or provenance sidecars there.
- **Single-study NIfTI conversion** (`convert_dcm_to_nifti`) writes beside the
  DICOM folder, into `<folder>_desc-dcm2niix/`, one
  `<series number>_<description>.nii.gz` per series (e.g.
  `LIDC-IDRI-0004_desc-dcm2niix/3000534_.nii.gz`). Use the paths in its
  `converted` list; do not guess them.
