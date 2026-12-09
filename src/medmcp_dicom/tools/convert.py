"""DICOM to NIfTI conversion tool."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from medmcp_dicom import _outputs
from medmcp_dicom.tools._dicom import find_dcm2niix
from medmcp_dicom.tools._seg import convert_seg, is_seg
from medmcp_dicom.tools._workspace import is_side_file

STACK = "dicom"
#: The ``desc-`` value of a DICOM conversion: ``<input folder>_desc-dcm2niix/``.
METHOD = "dcm2niix"
#: dcm2niix's own file names inside that folder: ``<series number>_<description>``.
FILENAME_FORMAT = "%3s_%d"
DCM2NIIX_PARAMETERS = {
    "converter": METHOD,
    "filename_format": FILENAME_FORMAT,
    "compression": "gzip",
}
SEG_PARAMETERS = {"converter": "highdicom"}

_INSTALL_HINT = (
    "dcm2niix is not installed. Install it via:\n"
    "  Ubuntu/Debian: sudo apt install dcm2niix\n"
    "  macOS:         brew install dcm2niix\n"
    "  Conda:         conda install -c conda-forge dcm2niix\n"
    "  Direct:        https://github.com/rordenlab/dcm2niix/releases"
)


def dcm2niix_messages(stdout: str, stderr: str, limit: int = 20) -> list[str]:
    """dcm2niix's ``Warning:`` and ``Error:`` lines, de-duplicated, at most *limit*."""
    out: list[str] = []
    for line in (stdout + "\n" + stderr).splitlines():
        text = line.strip()
        if text.lower().startswith(("warning:", "error:")) and text not in out:
            out.append(text)
    return out[:limit]


def _snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """``name -> (mtime_ns, size)`` of every NIfTI in *folder* (not recursive)."""
    out: dict[str, tuple[int, int]] = {}
    if folder.is_dir():
        for f in folder.glob("*.nii.gz"):
            st = f.stat()
            out[f.name] = (st.st_mtime_ns, st.st_size)
    return out


def _older_namesake(stem: str, before: dict[str, tuple[int, int]]) -> str | None:
    """The pre-existing file dcm2niix avoided overwriting by appending a letter, if any.

    dcm2niix never overwrites: when ``<name>.nii.gz`` exists it writes ``<name>a``,
    ``<name>b``, ... instead.
    """
    if len(stem) > 1 and stem[-1].isalpha() and stem[-1].islower():
        base = stem[:-1]
        for candidate in (base, *(base + c for c in "abcdefghijklmnopqrstuvwxyz")):
            if candidate != stem and f"{candidate}.nii.gz" in before:
                return f"{candidate}.nii.gz"
    return None


def convert_dcm_to_nifti(
    input_dir: Path,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Convert all DICOM series found in *input_dir* to compressed NIfTI format.

    Intended for single-study conversion only. For full dataset conversion, use
    the ``dcm-to-bids`` skill and ``build_bids_dataset`` — the framework expects
    BIDS-organised data and ``build_bids_dataset`` handles multi-patient/multi-study
    datasets correctly.

    The volumes of one export are written together into one folder beside it,
    ``<input folder name>_desc-dcm2niix/`` (``/data/LIDC-0004`` gives
    ``/data/LIDC-0004_desc-dcm2niix/``), never into the DICOM folder itself. Inside,
    each series keeps dcm2niix's readable name ``<series number>_<description>``
    (``3000534_.nii.gz`` for series 3000534 without a description), unique within a
    study. Each volume has a ``.json`` sidecar: dcm2niix's acquisition metadata
    (BIDS-compatible), extended with what made it (``Sources``, ``GeneratedBy``,
    ``Parameters``). DWI series additionally produce ``*.bval`` and ``*.bvec`` files.
    The folder itself gets ``<input folder name>_desc-dcm2niix.json`` beside it.
    Requires ``dcm2niix`` to be installed on the system PATH.

    DICOM Segmentation (SEG) objects, as IDC and TCIA ship many annotations, are not
    images: each becomes a label map ``<series>_<description>_dseg.nii.gz`` (voxel value =
    segment number, read with highdicom) with ``_dseg.tsv`` naming its labels and a
    sidecar naming the segments (``segments`` in the result); overlapping segments
    become one mask per segment, ``<series>_<description>_label-<segment>_mask.nii.gz``.

    Args:
        input_dir: Directory containing DICOM files (scanned recursively).
            Pass a series-level directory for a single series, or a study/patient
            root for bulk conversion.
        output_dir: A folder the user asked for. Leave empty to write beside
            *input_dir*. A given folder is used as is: the
            ``<input folder name>_desc-dcm2niix/`` folder is made inside it, so
            several exports converted into one folder stay apart. A source folder
            that cannot be written sends the result to
            ``results/medmcp/derived/<its path>``. dcm2niix never overwrites:
            converting the same export again writes ``<name>a.nii.gz``,
            ``<name>b.nii.gz``, ... next to the older file. Only files written by
            this call are reported as ``converted``.

    Returns:
        Dict with keys:
            converted: list of dicts, one per output NIfTI, each with:
                nifti: absolute path to the .nii.gz file
                json: absolute path to its .json sidecar
                extra_files: list of paths for .bval/.bvec and other sidecars
                series_description: SeriesDescription from DICOM header
                modality: imaging modality string (e.g. "MR", "CT")
                series_number: SeriesNumber from DICOM header
            total_series: total number of NIfTI files created by this call
            output_dir: the folder the volumes were written into
            sidecar_path: that folder's own sidecar (beside it)
            already_in_output_dir: NIfTI files that were in that folder before this
                call and were not written by it (older conversions, masks, ...).
                They are listed only so they are not mistaken for this result.
            warnings: dcm2niix's warning and error lines (e.g. missing slices,
                varying slice spacing); empty when it reported none
            _render: display instructions
    """
    if not input_dir.is_dir():
        raise ValueError(f"input_dir does not exist or is not a directory: {input_dir}")

    input_dir = input_dir.expanduser().resolve()
    files = sorted(
        p for p in input_dir.rglob("*") if p.is_file() and not is_side_file(p, input_dir)
    )
    seg_files = [p for p in files if is_seg(p)]
    seg_set = set(seg_files)
    image_files = [p for p in files if p not in seg_set]
    output_dir = _outputs.derived_set_folder(input_dir, desc=METHOD, output_dir=output_dir)
    before = _snapshot(output_dir)

    try:
        converted, seg_converted, seg_sources, warnings = _convert(
            input_dir, output_dir, image_files, seg_files
        )
    except BaseException:
        _drop_if_empty(output_dir)
        raise
    after = _snapshot(output_dir)
    untouched = sorted(name for name, sig in before.items() if after.get(name) == sig)
    for entry in converted:
        entry["json"] = str(_sidecar(entry["nifti"], [input_dir], DCM2NIIX_PARAMETERS))
    for entry, path in zip(seg_converted, seg_sources, strict=True):
        entry["json"] = str(_sidecar(entry["nifti"], [path], SEG_PARAMETERS))
        for extra in entry["extra_files"]:
            if extra.endswith(".nii.gz"):
                _sidecar(extra, [path], SEG_PARAMETERS)
    folder_sidecar: Path | None = None
    if not _drop_if_empty(output_dir):
        folder_sidecar = _sidecar(
            output_dir, [input_dir], {**DCM2NIIX_PARAMETERS, "seg_converter": "highdicom"}
        )
    result = _result(seg_converted + converted, warnings, output_dir, untouched)
    return {
        **result,
        "output_dir": str(output_dir),
        "sidecar_path": str(folder_sidecar) if folder_sidecar else None,
    }


def _drop_if_empty(folder: Path) -> bool:
    """Remove *folder* if this call left it empty (no litter beside the source); True if so."""
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        return True
    return False


def _convert(
    input_dir: Path, output_dir: Path, image_files: list[Path], seg_files: list[Path]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[Path], list[str]]:
    """Run the SEG conversion and dcm2niix; the entries written and the warnings."""
    before = _snapshot(output_dir)
    seg_converted: list[dict[str, Any]] = []
    seg_sources: list[Path] = []
    warnings: list[str] = []
    for path in seg_files:
        try:
            seg_converted.append(convert_seg(path, output_dir))
            seg_sources.append(path)
        except Exception as exc:  # one unreadable SEG must not cost the others
            warnings.append(f"SEG {path.name} not converted: {type(exc).__name__}: {exc}")
    seg_outputs = {Path(c["nifti"]).name for c in seg_converted} | {
        Path(f).name for c in seg_converted for f in c["extra_files"]
    }

    converted: list[dict[str, Any]] = []
    if image_files or not seg_files:  # only a folder of SEG objects skips dcm2niix
        exe = find_dcm2niix()
        if exe is None:
            raise RuntimeError(_INSTALL_HINT)
        # dcm2niix would write a SEG as a 4D stack of its frames: give it the images only.
        with tempfile.TemporaryDirectory() as tmp:
            source = input_dir
            if seg_files:
                source = Path(tmp)
                for i, path in enumerate(image_files):
                    (source / f"{i:06d}_{path.name}").symlink_to(path.resolve())
            proc = _run_dcm2niix(exe, source, output_dir)
        after = _snapshot(output_dir)
        written = sorted(
            name
            for name, sig in after.items()
            if before.get(name) != sig and name not in seg_outputs
        )
        converted = [_describe_output(output_dir / name, output_dir, before) for name in written]
        tool_warnings = dcm2niix_messages(proc.stdout or "", proc.stderr or "")
        if not converted and not seg_converted and proc.returncode != 0:
            detail = "; ".join(tool_warnings) or (proc.stderr or proc.stdout or "").strip()[-500:]
            raise RuntimeError(f"dcm2niix failed (exit {proc.returncode}): {detail}")
        warnings = tool_warnings + warnings
    return converted, seg_converted, seg_sources, warnings


def _sidecar(path: str | Path, sources: list[Path], parameters: dict[str, str]) -> Path:
    """Add what made *path* to its sidecar (dcm2niix's or highdicom's own is kept)."""
    return _outputs.write_sidecar(
        path, stack=STACK, tool="convert_dcm_to_nifti", sources=sources, parameters=parameters
    )


def _run_dcm2niix(exe: str, source: Path, output_dir: Path) -> subprocess.CompletedProcess[str]:
    """Run dcm2niix on *source* into *output_dir* (gzip, readable names, no overwrite)."""
    return subprocess.run(
        [
            exe,
            "-o",
            str(output_dir),
            "-f",
            FILENAME_FORMAT,  # series-number_description — readable, unique within a study
            "-z",
            "y",  # gzip compression
            "-v",
            "0",  # minimal verbosity
            "-w",
            "2",  # a name taken by an earlier conversion gets a suffix, never overwritten
            str(source),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def _describe_output(
    nifti_path: Path, output_dir: Path, before: dict[str, tuple[int, int]]
) -> dict[str, Any]:
    """One converted series: its files, the header fields and a rename note.

    The note appears when dcm2niix renamed the output to avoid an older file.
    """
    name = nifti_path.name
    stem = name[: -len(".nii.gz")]
    json_path = output_dir / f"{stem}.json"
    metadata: dict[str, Any] = {}
    if json_path.exists():
        try:
            with json_path.open() as fh:
                metadata = json.load(fh)
        except Exception:
            pass
    extra = [
        str(output_dir / f"{stem}{ext}")
        for ext in (".bval", ".bvec")
        if (output_dir / f"{stem}{ext}").exists()
    ]
    entry: dict[str, Any] = {
        "nifti": str(nifti_path),
        "json": str(json_path) if json_path.exists() else None,
        "extra_files": extra,
        "series_description": str(metadata.get("SeriesDescription", "")),
        "modality": str(metadata.get("Modality", "")),
        "series_number": str(metadata.get("SeriesNumber", "")),
    }
    namesake = _older_namesake(stem, before)
    if namesake is not None:
        entry["note"] = (
            f"An older {namesake} was already in the output folder, so dcm2niix "
            f"wrote this conversion as {name} instead of overwriting it. Use {name}."
        )
    return entry


def _result(
    converted: list[dict[str, Any]],
    warnings: list[str],
    output_dir: Path,
    untouched: list[str],
) -> dict[str, Any]:
    n = len(converted)
    has_seg = any(c.get("modality") == "SEG" for c in converted)
    existing_note = ""
    if untouched:
        shown = ", ".join(untouched[:10]) + (" ..." if len(untouched) > 10 else "")
        existing_note = (
            f"The output folder already held {len(untouched)} other NIfTI file(s) "
            f"(already_in_output_dir: {shown}); they were NOT written by this call. Say "
            "so in one line, never present or use them as this conversion's result, and "
            "suggest a new, empty output folder for the next conversion.\n"
        )
    if n == 0:
        existing_note += (
            "This call wrote no NIfTI file. Tell the user that nothing was converted and "
            "give the warnings; do not use older files from the folder instead.\n"
        )
    render = (
        f"Converted {n} series to NIfTI in: {output_dir}\n"
        "Only the files in 'converted' were written by this call; use only those paths "
        "for further steps. If a converted entry has a 'note', give it.\n"
        + existing_note
        + "If 'warnings' is not empty, give each warning first, word for word: they come "
        "from dcm2niix and can mean a wrong or incomplete volume (missing slices, "
        "varying slice spacing, multi-frame or derived data).\n"
        + (
            "For a SEG row, name its segments (label value: name) from 'segments'; its "
            "volume spans only the slices the segmentation covers.\n"
            if has_seg
            else ""
        )
        + "Render a table with columns: Series # | Modality | Description | Output file.\n"
        "Use '—' for missing values. Omit 'Extra files' column unless DWI is present.\n"
        "NEXT ACTION: Display the conversion table, then stop."
    )
    return {
        "converted": converted,
        "total_series": n,
        "already_in_output_dir": [str(output_dir / name) for name in untouched],
        "warnings": warnings,
        "_render": render,
    }
