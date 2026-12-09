# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- `classify_series`: the result lists the series to confirm in `needs_review_series` (patient, series, description, weighting and detail, contrast, echo times, reasons) and writes every series with its evidence to `<root_dir>/.medmcp/classify_series.csv` (`details_file`; else `<workspace>/.medmcp/dicom/`, null when neither is writable); per-series rows stay inline only up to 60 series, without evidence, and the tool is declared `writes_new`. Before, the full per-series evidence came back inline (135 KB for 119 series), too large for the agent to read.
- `dcm-to-bids` skill: `classify_series` runs before the proposal, so the conversion settings and the series to confirm get one "yes", and the conversion starts right after it. Before, the skill asked a second question about the needs-review series after the "yes" and no BIDS dataset was built.
- `dcm-to-bids` skill: "ask first" notes from an earlier medmcp-cohort index (e.g. a series named T2 that is a gradient echo) join the "Labels to confirm" table of the same proposal. Before, the assistant passed over them and converted without asking.

### Fixed

- `explore_dicom`, `classify_series`, `build_bids_dataset` and `convert_dcm_to_nifti` skip `.medmcp` folders (MedMCP's indices and tables). Before, their files counted as skipped non-DICOM files.
- `classify_series`: a series whose description names a B0 field map (gre_field_mapping, fmap, B0 map) is `other (field map)`. Before, a 2-echo Siemens field map read as T1w, asked for its contrast and could pass as a pre/post T1w repeat.
- `classify_series`: a gradient echo with 3 or more echo times is `other (multi-echo GRE)` with magnitude/phase, a QSM map (ImageType QSM, or a derived series or bare NIfTI named QSM/Chimap) is `other (QSM map)`, SWI phase and minIP series say so, Philips SWIp/minIP are SWI, separate echoes named SWI stay multi-echo GRE and are flagged, sparse sidecars with a T2*/GRE name and 3+ echo files count as multi-echo GRE, and each series lists `echo_times_ms`. Before, multi-echo GRE and SWIp read as T1w or PD (a magnitude/phase pair even as a T1w pre/post-contrast repeat) and QSM maps as SWI, PD or unknown.
- `classify_series`: when the data folder cannot be written, the details table goes to `results/medmcp/dicom/` (MedMCP's file convention), no longer to `<workspace>/.medmcp/dicom/`.

## [0.4.0] - 2026-12-09

### Changed

- Outputs follow MedMCP's file convention (`_outputs.py`, copied unchanged from medmcp-template; `NAMING.md` there): derived images go beside their source with a `desc-<method>` name, every file gets a `.json` sidecar saying what made it (dcm2niix's own sidecar is extended, not replaced), and a folder the user names is used as given. Before, `convert_dcm_to_nifti` needed an output folder and wrote volumes loose into it, and `convert_to_nifti` wrote into a sibling `<folder>_nifti/`, both without provenance.
- `convert_dcm_to_nifti`: `output_dir` is optional. By default the volumes go into `<export>_desc-dcm2niix/` beside the DICOM folder (never into it); with `output_dir`, that folder is made inside it, so several exports converted into one folder no longer collide. Inside, series keep dcm2niix's `<series number>_<description>` names. The result adds `output_dir` and `sidecar_path`; a call that writes nothing leaves no empty folder.
- `convert_dcm_to_nifti`: a DICOM SEG label map is `_dseg.nii.gz` with a `_dseg.tsv` (`index`, `name`) naming its labels; overlapping segments are `_label-<segment>_mask.nii.gz`.
- `convert_to_nifti`: each file is written beside its source as `<stem>_desc-nibabel.nii.gz` with a sidecar recording its source and whether the orientation is only assumed; `written` entries carry `sidecar`.
- `build_bids_dataset` is unchanged and documented as the exception: a raw BIDS dataset keeps BIDS's own layout and names.

| Tool | Before | After |
|---|---|---|
| `convert_dcm_to_nifti` (export `/data/LIDC-IDRI-0004`, `output_dir=/data`) | `/data/3000534_.nii.gz`, `/data/3000534_.json` | `/data/LIDC-IDRI-0004_desc-dcm2niix/3000534_.nii.gz`, `…/3000534_.json` (+ `/data/LIDC-IDRI-0004_desc-dcm2niix.json`) |
| `convert_dcm_to_nifti`, no `output_dir` | required | `/data/LIDC-IDRI-0004_desc-dcm2niix/3000534_.nii.gz` (same as above) |
| `convert_dcm_to_nifti`, SEG label map | `300_Tumour_segmentation_seg.nii.gz` | `300_Tumour_segmentation_dseg.nii.gz` + `_dseg.tsv` |
| `convert_dcm_to_nifti`, overlapping SEG masks | `300_Tumour_segmentation_seg-1.nii.gz` | `300_Tumour_segmentation_label-WholeTumour_mask.nii.gz` |
| `convert_to_nifti`, `mri/aseg.mgz` | `mri_nifti/aseg.nii.gz` | `mri/aseg_desc-nibabel.nii.gz` (+ `.json`) |
| `convert_to_nifti`, `mpr-4.nifti.hdr` with `output_dir=out` | `out/mpr-4.nii.gz` | `out/mpr-4_desc-nibabel.nii.gz` (+ `.json`) |

### Fixed

- Output names: a source whose name ends in `_` or `-` (dcm2niix's `3000534_.nii.gz`) no longer gives a doubled separator (`3000534__desc-…`); `_outputs.py` from medmcp-template.


## [0.3.0] - 2026-12-03

### Added

- `classify_series`: labels each MRI series from its DICOM headers (weighting T1w/T2w/FLAIR/PD/DWI/ADC/SWI/other, contrast `yes` or `unknown`, derived, needs review) and lists the header fields behind each label; an empty contrast tag never reads as "no". Before, only the series description hinted at the sequence, and nothing at contrast.

## [0.2.0] - 2026-12-01

### Added

- Releases: pushing `vX.Y.Z` checks the tag against `pyproject.toml` and CHANGELOG, publishes `:X.Y.Z`, `:X.Y` and `:latest` (signed, with a GitHub Release); the image and the MCP handshake report the stack's version. Before, only `:main` existed and the server reported the mcp library's version.
- `convert_dcm_to_nifti`: DICOM SEG objects become NIfTI label maps (voxel value = segment number) with the segment names in the sidecar, read with highdicom; overlapping segments become one mask each. Before, dcm2niix wrote a SEG as a 4D stack of its frames, on the wrong grid and without names.
- Every tool declares its effect (read-only, writes new files, destructive) for MedMCP's approval card.
- Conversion: `.hdr/.img` pairs (Analyze 7.5, NIfTI-1 pairs) now convert to `.nii.gz` with `convert_to_nifti`, which says when left/right is only assumed. Before, no tool could and the assistant wrote its own script.
- Conversion: FreeSurfer `.mgz/.mgh` volumes (`aseg.mgz`, `T1.mgz`, …) now convert to `.nii.gz` with `convert_to_nifti`, keeping affine, voxel size and dtype (label maps stay integer, frames become 4D); no FreeSurfer install needed. Before, only `.hdr/.img` pairs could and the assistant wrote its own script for `.mgz`.

### Fixed

- `convert_dcm_to_nifti` kept nothing of dcm2niix's output: its warnings (missing slices, varying spacing, enhanced/multi-frame exports) are now returned as `warnings` and shown first; a conversion that fails without producing a volume raises with dcm2niix's error instead of reporting 0 series.
- `convert_dcm_to_nifti` reports only the files this call wrote; files already in `output_dir` are listed apart. Before, an older conversion or a segmentation there could be taken for this call's result.

## [0.1.0]

First public release. `medmcp-dicom` is the DICOM stack for MedMCP — an MCP server
exposing tools an agent can call to make sense of unorganised clinical DICOM
exports: inventory them, convert them to NIfTI, and organise them into BIDS
datasets.

**Not licensed for clinical use.**

### Added

- `explore_dicom` tool: recursively scans a DICOM directory tree and returns a
  structured inventory grouped by Patient → Study → Series. Reads headers only
  (`stop_before_pixels=True`) for speed. Returns `BodyPartExamined`, modality,
  series/study descriptions, instance count, image dimensions, pixel spacing, and
  slice thickness. PHI is excluded by default (`include_phi=False`).
- `explore_bids` tool: scans a BIDS dataset and returns a structured inventory
  grouped by Subject → Session → Datatype, reading directory structure and file
  sizes only.
- `convert_dcm_to_nifti` tool: converts all DICOM series under a directory to
  compressed NIfTI (`.nii.gz`) with BIDS-compatible JSON sidecars. DWI series
  additionally produce `.bval`/`.bvec` files. Intended for single-study use.
- `build_bids_dataset` tool: converts a full DICOM directory tree into a
  BIDS-organised dataset. Handles multi-patient/multi-study inputs, assigns
  anonymous `sub-XXX`/`ses-XX` labels, classifies series via `SeriesDescription`
  keyword heuristics, and calls `dcm2niix` per series. Writes
  `dataset_description.json`, `participants.tsv`, and `.bidsignore`.
  Non-standard modalities and unclassified series are flagged for review.
- `inspect_nifti` tool: reads a NIfTI header and returns structured metadata —
  shape, voxel size, TR, orientation, dtype, file size, NIfTI version. Read-only;
  no pixel data is loaded.
- `dcm-to-bids` skill (`skills/dcm-to-bids/SKILL.md`): LLM workflow guide for the
  BIDS conversion task — input gathering, confirmation step, and gotchas.
- FastMCP server over stdio with autodiscovery via the `[medmcp.stacks]` entry
  point.
- Container image: `Dockerfile` (`FROM medmcp-base`, stdio MCP server, multi-arch
  amd64 + arm64) + `.dockerignore`; `org.medmcp.stack` label for one-click install
  from the workspace UI; `.devcontainer` for development.
- `NOTICE` crediting the bundled conversion tools (dcm2niix BSD-3-Clause, pydicom
  and nibabel MIT) with licenses and citations, and a matching bundled-tools table
  and "Citation" section in the README. The container image redistributes the
  `dcm2niix` binary, so this is an attribution obligation rather than a courtesy.
- [all-contributors](https://allcontributors.org) setup (`.all-contributorsrc` +
  README section) to credit all contribution types.
- Full CI: ruff lint/format, pyright strict, and pytest on Python 3.12 / 3.13, plus
  multi-arch image builds.
- Shared-file contract with [medmcp-template](https://github.com/medmcp/medmcp-template):
  `scripts/shared-files.txt` lists the files every stack takes from the template,
  `scripts/sync-from-template.sh` pulls them in, and a **Template drift** workflow
  reports when one diverges.
- Internal `tools/_dicom.py` module: `SeriesRecord` dataclass, `scan_series()`, and
  `find_dcm2niix()`, shared across the conversion tools.
