"""DICOM to NIfTI conversion tool."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from medmcp_dicom.tools._dicom import find_dcm2niix
from medmcp_dicom.tools._seg import convert_seg, is_seg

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


def convert_dcm_to_nifti(
    input_dir: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Convert all DICOM series found in *input_dir* to compressed NIfTI format.

    Intended for single-study conversion only. For full dataset conversion, use
    the ``dcm-to-bids`` skill and ``build_bids_dataset`` — the framework expects
    BIDS-organised data and ``build_bids_dataset`` handles multi-patient/multi-study
    datasets correctly.

    Each DICOM series produces one ``*.nii.gz`` volume and a ``*.json`` sidecar
    with acquisition metadata (BIDS-compatible). DWI series additionally produce
    ``*.bval`` and ``*.bvec`` files. Requires ``dcm2niix`` to be installed on the
    system PATH.

    DICOM Segmentation (SEG) objects, as IDC and TCIA ship many annotations, are not
    images: each becomes a label map ``<series>_<description>_seg.nii.gz`` (voxel value =
    segment number, read with highdicom) with a sidecar naming the segments
    (``segments`` in the result); overlapping segments become one mask per segment.

    Args:
        input_dir: Directory containing DICOM files (scanned recursively).
            Pass a series-level directory for a single series, or a study/patient
            root for bulk conversion.
        output_dir: Destination directory. Created if it does not exist.
            All output files are written here (no subdirectories).

    Returns:
        Dict with keys:
            converted: list of dicts, one per output NIfTI, each with:
                nifti: absolute path to the .nii.gz file
                json: absolute path to the .json sidecar (or null if absent)
                extra_files: list of paths for .bval/.bvec and other sidecars
                series_description: SeriesDescription from DICOM header
                modality: imaging modality string (e.g. "MR", "CT")
                series_number: SeriesNumber from DICOM header
            total_series: total number of NIfTI files created
            warnings: dcm2niix's warning and error lines (e.g. missing slices,
                varying slice spacing); empty when it reported none
            _render: display instructions
    """
    if not input_dir.is_dir():
        raise ValueError(f"input_dir does not exist or is not a directory: {input_dir}")

    files = sorted(p for p in input_dir.rglob("*") if p.is_file())
    seg_files = [p for p in files if is_seg(p)]
    seg_set = set(seg_files)
    image_files = [p for p in files if p not in seg_set]
    output_dir.mkdir(parents=True, exist_ok=True)

    seg_converted: list[dict[str, Any]] = []
    warnings: list[str] = []
    for path in seg_files:
        try:
            seg_converted.append(convert_seg(path, output_dir))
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
        converted = [
            _describe_output(nifti_path, output_dir)
            for nifti_path in sorted(output_dir.glob("*.nii.gz"))
            if nifti_path.name not in seg_outputs
        ]
        tool_warnings = dcm2niix_messages(proc.stdout or "", proc.stderr or "")
        if not converted and not seg_converted and proc.returncode != 0:
            detail = "; ".join(tool_warnings) or (proc.stderr or proc.stdout or "").strip()[-500:]
            raise RuntimeError(f"dcm2niix failed (exit {proc.returncode}): {detail}")
        warnings = tool_warnings + warnings
    return _result(seg_converted + converted, warnings, output_dir)


def _run_dcm2niix(exe: str, source: Path, output_dir: Path) -> subprocess.CompletedProcess[str]:
    """Run dcm2niix on *source* into *output_dir* (gzip, readable names, no overwrite)."""
    return subprocess.run(
        [
            exe,
            "-o",
            str(output_dir),
            "-f",
            "%3s_%d",  # series-number_description — readable, unique within a study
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


def _describe_output(nifti_path: Path, output_dir: Path) -> dict[str, Any]:
    """One converted series: its files and the header fields from the sidecar."""
    stem = nifti_path.name[: -len(".nii.gz")]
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
    return {
        "nifti": str(nifti_path),
        "json": str(json_path) if json_path.exists() else None,
        "extra_files": extra,
        "series_description": str(metadata.get("SeriesDescription", "")),
        "modality": str(metadata.get("Modality", "")),
        "series_number": str(metadata.get("SeriesNumber", "")),
    }


def _result(
    converted: list[dict[str, Any]], warnings: list[str], output_dir: Path
) -> dict[str, Any]:
    n = len(converted)
    has_seg = any(c.get("modality") == "SEG" for c in converted)
    render = (
        f"Converted {n} series to NIfTI in: {output_dir}\n"
        "If 'warnings' is not empty, give each warning first, word for word: they come "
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
        "warnings": warnings,
        "_render": render,
    }
