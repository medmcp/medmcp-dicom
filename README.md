# medmcp-dicom

DICOM data discovery, conversion, and BIDS organisation tools for the [medmcp](https://github.com/medmcp) ecosystem. Exposes an **MCP (Model Context Protocol) server** over stdio that an LLM can invoke to help physicians and researchers make sense of unorganised clinical DICOM exports.

<p align="center">
  <a href="https://medmcp.ai"><b>medmcp.ai</b></a> ·
  <a href="https://github.com/medmcp/medmcp">Main repository</a>
</p>

> [!NOTE]
> **This repository is for developers** who build, extend, or run the DICOM stack from source. **If you just want to use MedMCP, you don't need this repo** — install the MedMCP app and add this stack through the workspace UI (one-click install). See [medmcp.ai](https://medmcp.ai) or the [main repository](https://github.com/medmcp/medmcp) to get started.

> [!WARNING]
> MedMCP and its ecosystem are research software under active development and are **not licensed for clinical use**.

---

## Tool inventory

| Tool name | Description | Inputs | Outputs |
|---|---|---|---|
| `explore_dicom` | Scan a directory tree and return a structured inventory of DICOM data grouped by Patient → Study → Series | `root_dir: Path`, `include_phi: bool = False`, `summary_only: bool = True` | `{"summary": {...}, "patients": [...], "_render": "..."}` |
| `classify_series` | Label every MRI series from its DICOM headers: weighting (T1w/T2w/FLAIR/PD/DWI/ADC/SWI/other/unknown), contrast (`yes` or `unknown`, never `no` from an empty tag), `weighting_detail` (e.g. multi-echo GRE magnitude/phase, QSM map, field map, SWI phase/minIP), `echo_times_ms`, derived flag, `needs_review` with reasons. The result lists only the series to confirm (`needs_review_series`) and the per-series rows for up to 60 series; every series with the header fields behind each label (`evidence`) goes to `<root_dir>/.medmcp/classify_series.csv` (`details_file`; else `<workspace>/results/medmcp/dicom/`, null when neither is writable). Python API for other stacks: `classify_series_detail(root_dir)` returns every series with evidence | `root_dir: Path`, `include_phi: bool = False`, `summary_only: bool = False` | `{"summary": {...}, "needs_review_series": [...], "details_file": "...", "patients": [...], "_render": "..."}` |
| `explore_bids` | Scan a BIDS dataset directory and return a structured inventory grouped by Subject → Session → Datatype | `bids_dir: Path`, `summary_only: bool = True` | `{"summary": {...}, "subjects": [...], "_render": "..."}` |
| `convert_dcm_to_nifti` | Convert all DICOM series in a directory to compressed NIfTI (`.nii.gz`), written beside the export in `<export>_desc-dcm2niix/` as `<series number>_<description>.nii.gz`, each with dcm2niix's JSON sidecar extended by provenance. SEG objects become `_dseg.nii.gz` label maps with a `_dseg.tsv`. For single-study use; for full datasets use `build_bids_dataset` | `input_dir: Path`, `output_dir: Path \| None = None` | `{"converted": [...] (only files written by this call), "total_series": N, "output_dir": "...", "sidecar_path": "...", "already_in_output_dir": [...], "warnings": [...], "_render": "..."}` |
| `build_bids_dataset` | Convert a DICOM directory tree into a BIDS-organised dataset. Keeps BIDS's own layout and names (exception to the file convention). Load the `dcm-to-bids` skill before calling | `dicom_root: Path`, `output_dir: Path`, `dataset_name: str \| None = None`, `anonymize: bool = True` | `{"output_dir": "...", "subjects": N, "sessions": N, "files_created": N, ..., "_render": "..."}` |
| `inspect_nifti` | Read a NIfTI file's header and return structured metadata (shape, voxel size, TR, orientation, dtype, file size, NIfTI version). Read-only; no pixel data loaded | `path: Path` | `{"path": "...", "shape": [...], "voxel_size_mm": [...], "tr_sec": float\|null, "n_volumes": int\|null, "dtype": "...", "orientation": "...", "file_size_mb": float, "nifti_version": int, "_render": "..."}` |
| `convert_to_nifti` | Convert Analyze 7.5 / NIfTI-1 `.hdr/.img` pairs and FreeSurfer `.mgz/.mgh` volumes to `.nii.gz` (affine, voxel size and dtype kept; label maps stay integer; MGH frames become 4D), reporting whether orientation is real or only assumed. Each file is written beside its source as `<stem>_desc-nibabel.nii.gz` with a `.json` sidecar. No FreeSurfer install needed. Never overwrites | `input_path: Path`, `output_dir: Path \| None = None`, `recursive: bool = False`, `overwrite: bool = False` | `{"tell_the_user": [...], "written": [...] (each with its sidecar), "skipped": [...], "output_dir": "...", "_render": "..."}` |

### Where outputs go

The stack follows MedMCP's file convention (`NAMING.md` in
[medmcp-template](https://github.com/medmcp/medmcp-template); the module is
`src/medmcp_dicom/_outputs.py`, a byte-for-byte copy). A folder the user names
(`output_dir`) is always used as given.

| Tool | Default place and name |
|---|---|
| `convert_dcm_to_nifti` | `<export>_desc-dcm2niix/<series number>_<description>.nii.gz` beside the DICOM folder (e.g. `LIDC-IDRI-0004_desc-dcm2niix/3000534_.nii.gz`), never inside it; `<export>_desc-dcm2niix.json` beside that folder. With `output_dir`, the `<export>_desc-dcm2niix/` folder is made inside it |
| `convert_to_nifti` | `<stem>_desc-nibabel.nii.gz` beside each source (`aseg.mgz` → `aseg_desc-nibabel.nii.gz`) |
| `build_bids_dataset` | Exception: a raw BIDS dataset at the given `output_dir`, in BIDS's own layout and names |

Every file written gets a `.json` sidecar (`Sources`, `GeneratedBy`, `Parameters`,
`Created`); dcm2niix's own sidecar is extended, not replaced. A source folder that
cannot be written sends the output to `results/medmcp/derived/<its path>`. The
read-only tools (`explore_dicom`, `classify_series`, `explore_bids`,
`inspect_nifti`) write nothing. The stack keeps no workspace state.

## Skill inventory

Skills are SKILL.md files the agent loads on demand to follow multi-step workflows. They are bundled under `src/medmcp_dicom/skills/` and discovered automatically via `server_config()`.

| Skill name | Description |
|---|---|
| `dcm-to-bids` | Step-by-step workflow for converting a DICOM directory tree into a BIDS dataset, including confirmation prompts, anonymisation guidance, and gotchas (unclassified series, DWI sidecars, duplicate runs). |

---

### Bundled tools

`medmcp-dicom` wraps established third-party software, and the container image
redistributes the `dcm2niix` binary. Each is used under its own license:

| Tool | Used by | Source | License |
|---|---|---|---|
| dcm2niix | `convert_dcm_to_nifti`, `build_bids_dataset` | [`dcm2niix`](https://github.com/rordenlab/dcm2niix) package dependency, invoked as a subprocess (baked into the image) | [BSD-3-Clause](https://github.com/rordenlab/dcm2niix/blob/master/license.txt) |
| pydicom | `explore_dicom`, `classify_series`, DICOM header reading | [`pydicom`](https://github.com/pydicom/pydicom) package dependency | [MIT](https://github.com/pydicom/pydicom/blob/main/LICENSE) |
| nibabel | `inspect_nifti`, `explore_bids`, `convert_to_nifti` | [`nibabel`](https://github.com/nipy/nibabel) package dependency | [MIT](https://github.com/nipy/nibabel/blob/master/COPYING) |

No pretrained model weights are bundled or redistributed — this stack runs no models.

### Citation

`dcm2niix` is a third-party scientific tool. **If you use `medmcp-dicom` conversion output in research, please cite it:**

- **dcm2niix** — Li X, Morgan PS, Ashburner J, Smith J, Rorden C. The first step for neuroimaging data analysis: DICOM to NIfTI conversion. *Journal of Neuroscience Methods* 264, 47–56 (2016). [doi:10.1016/j.jneumeth.2016.03.001](https://doi.org/10.1016/j.jneumeth.2016.03.001)

Full third-party attribution is in [`NOTICE`](NOTICE).

### Hardware requirements

CPU-only. `explore_dicom` reads DICOM headers only (no pixel data). `explore_bids` reads only directory structure and file sizes. `convert_dcm_to_nifti` and `build_bids_dataset` call [`dcm2niix`](https://github.com/rordenlab/dcm2niix), which is installed automatically as a package dependency. (The container image derives from the shared CUDA base `medmcp-base` for layer-sharing across the fleet, but this stack performs no GPU computation.)

---

## Development

### Develop in the dev container (recommended)

This repo ships a dev container (`.devcontainer/`) with the full toolchain
(Python 3.12 + uv, `just`, git, Docker CLI). It derives from the shared
`medmcp-base` image, so build that once from the core repo first (`just docker-base`
in a `medmcp` checkout). Then open the repo with the **Dev Container** action in PyCharm
(2024.2+) or **Reopen in Container** in VS Code — `uv sync` runs on first start.
See the core repo's [CONTRIBUTING](https://github.com/medmcp/medmcp/blob/main/CONTRIBUTING.md)
for IDE specifics.

### Local install (alternative)

```bash
just setup     # install uv, sync dev environment, register pre-commit hooks
just check     # lint + format-check + typecheck + tests
just fix       # auto-fix lint and format
```

For local agent use, install the stack into its own uv tool environment:

```bash
uv tool install --editable .
```

The package registers itself via the `[medmcp.stacks]` entry point. The local agent autodiscovers it on the next session — no manual config needed.

### Container image (deployment)

This stack also ships as a container with a fixed environment:

```bash
just docker-build           # build medmcp-dicom:dev (FROM medmcp-base)
```

It is a stdio MCP server (`ENTRYPOINT ["tini", "--", "medmcp-dicom"]`). The medmcp
**core** launches it on demand via a `stacks.d/medmcp-dicom.toml` manifest
(`docker run -i …`), so deployment nodes need no host Python install. The image is
cleanly multi-arch (amd64 + arm64 — all deps, incl. `dcm2niix`, have aarch64
wheels).

### Staying in sync with the template

Files shared with [medmcp-template](https://github.com/medmcp/medmcp-template) are
listed in `scripts/shared-files.txt`. The **Template drift** workflow reports when
one of them diverges; `./scripts/sync-from-template.sh` pulls them back. A change
that belongs in every stack goes in the template, not here.

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Short version: fork, `just setup`, `just check`, open a PR against `main`.

### Contributors

<!-- ALL-CONTRIBUTORS-LIST:START - Do not remove or modify this section -->
<!-- prettier-ignore-start -->
<!-- markdownlint-disable -->
<table>
  <tbody>
    <tr>
      <td align="center" valign="top" width="14.28%"><a href="https://jqmcginnis.github.io/"><img src="https://avatars.githubusercontent.com/u/33037028?v=4?s=100" width="100px;" alt="Julian McGinnis"/><br /><sub><b>Julian McGinnis</b></sub></a><br /><a href="https://github.com/medmcp/medmcp-dicom/commits?author=jqmcginnis" title="Code">💻</a> <a href="#infra-jqmcginnis" title="Infrastructure (Hosting, Build-Tools, etc)">🚇</a></td>
      <td align="center" valign="top" width="14.28%"><a href="https://pfriedri.github.io"><img src="https://avatars.githubusercontent.com/u/101359393?v=4?s=100" width="100px;" alt="Paul Friedrich"/><br /><sub><b>Paul Friedrich</b></sub></a><br /><a href="https://github.com/medmcp/medmcp-dicom/commits?author=pfriedri" title="Code">💻</a> <a href="https://github.com/medmcp/medmcp-dicom/commits?author=pfriedri" title="Documentation">📖</a></td>
    </tr>
  </tbody>
</table>

<!-- markdownlint-restore -->
<!-- prettier-ignore-end -->

<!-- ALL-CONTRIBUTORS-LIST:END -->

This project follows the [all-contributors](https://allcontributors.org) specification — contributions of any kind are welcome!

## License

[Apache 2.0](LICENSE). Third-party tools bundled by this stack retain their own licenses and are attributed in [`NOTICE`](NOTICE).
