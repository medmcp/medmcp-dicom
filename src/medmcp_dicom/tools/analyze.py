"""Analyze 7.5 / NIfTI-1 pair (.hdr/.img) and FreeSurfer .mgz/.mgh to .nii.gz conversion."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np
from nibabel.fileholders import FileHolder
from nibabel.openers import ImageOpener
from nibabel.volumeutils import array_to_file

from medmcp_dicom import _outputs

_HDR, _IMG = ".hdr", ".img"
_MGH = (".mgz", ".mgh")
#: The ``desc-`` value of these conversions: ``aseg.mgz`` -> ``aseg_desc-nibabel.nii.gz``.
METHOD = "nibabel"


def _pair_stem(path: Path) -> str | None:
    """Base name without .hdr/.img (any case), or None for other files."""
    suffix = path.suffix.lower()
    return path.name[: -len(suffix)] if suffix in (_HDR, _IMG) else None


def _partner(path: Path, want: str) -> Path | None:
    """The sibling with the same stem and suffix *want* (.hdr/.img), in any case."""
    stem = _pair_stem(path)
    if stem is None:
        return None
    for cand in (path.with_name(stem + want), path.with_name(stem + want.upper())):
        if cand.is_file():
            return cand
    for cand in path.parent.iterdir():
        if cand.is_file() and cand.name.lower() == (stem + want).lower():
            return cand
    return None


def pair_header(path: Path) -> Path | None:
    """The .hdr of the pair *path* belongs to, or None if *path* is not part of a pair."""
    if _pair_stem(path) is None:
        return None
    return path if path.suffix.lower() == _HDR else _partner(path, _HDR)


def pair_partner(hdr: Path) -> Path | None:
    """The .img that goes with *hdr*."""
    return _partner(hdr, _IMG)


def _out_name(source: Path) -> str:
    """The converted file's name, MedMCP's file convention with the source's stem.

    ``mpr-4.nifti.hdr`` -> ``mpr-4_desc-nibabel.nii.gz``; ``s002.HDR`` ->
    ``s002_desc-nibabel.nii.gz``; ``aseg.mgz`` -> ``aseg_desc-nibabel.nii.gz``.
    """
    if _is_mgh(source):
        stem = source.name[: -len(source.suffix)]
    else:
        stem = _pair_stem(source) or source.stem
        if stem.lower().endswith(".nifti"):
            stem = stem[: -len(".nifti")]
    return _outputs.derived_name(source.with_name(stem + ".nii.gz"), desc=METHOD, ext=".nii.gz")


def load_pair(hdr: Path) -> tuple[Any, bool]:
    """Load a pair without applying an SPM ``.mat`` sidecar; return (image, mat_present)."""
    mat = hdr.with_suffix(".mat")
    mat_present = mat.is_file() or hdr.with_suffix(".MAT").is_file()
    if not mat_present:
        img: Any = nib.load(str(hdr))  # type: ignore[reportUnknownMemberType]
        return img, False
    with hdr.open("rb") as fh:
        is_nifti = fh.read(348)[344:347] in (b"ni1", b"n+1")
    if is_nifti:  # NIfTI pairs ignore .mat files anyway
        return nib.load(str(hdr)), True  # type: ignore[reportUnknownMemberType]
    # Analyze + SPM .mat: load the header alone; the .mat is reported, not applied.
    fmap: Any = nib.Spm2AnalyzeImage.filespec_to_file_map(str(hdr))  # type: ignore[reportUnknownMemberType]
    fmap["mat"] = FileHolder(filename=str(hdr.with_name(hdr.name + ".no-mat")))
    return nib.Spm2AnalyzeImage.from_file_map(fmap), True  # type: ignore[reportUnknownMemberType]


def describe_pair(img: Any, mat_present: bool = False) -> dict[str, Any]:
    """Header type, qform/sform codes, orientation and whether orientation is only assumed."""
    is_nifti = isinstance(img, nib.Nifti1Pair | nib.Nifti2Pair)  # type: ignore[reportUnknownMemberType]
    hdr: Any = img.header
    qcode = int(hdr["qform_code"]) if is_nifti else 0
    scode = int(hdr["sform_code"]) if is_nifti else 0
    codes: Any = nib.aff2axcodes(img.affine)  # type: ignore[reportUnknownMemberType]
    orientation = "".join(str(c) for c in codes)
    assumed = qcode == 0 and scode == 0
    warnings: list[str] = []
    if is_nifti:
        header_type = "NIfTI-2 pair" if isinstance(img, nib.Nifti2Pair) else "NIfTI-1 pair"  # type: ignore[reportUnknownMemberType]
        if assumed:
            warnings.append(
                "orientation unknown: NIfTI pair has no qform/sform; left/right may be flipped"
            )
    else:
        header_type = "Analyze 7.5"
        warnings.append(
            f"left/right may be flipped: Analyze 7.5 carries no orientation (assumed {orientation})"
        )
    if mat_present:
        warnings.append("SPM .mat sidecar found but not applied: orientation may differ from SPM's")
    return {
        "header_type": header_type,
        "qform_code": qcode,
        "sform_code": scode,
        "orientation": orientation,
        "orientation_assumed": assumed,
        "spm_mat_sidecar": mat_present,
        "warnings": warnings,
    }


def _write_nii_gz(img: Any, out: Path) -> None:
    """Write *img* as .nii.gz keeping the stored dtype, scl_slope/scl_inter and shape."""
    proxy: Any = img.dataobj
    raw: Any = np.asanyarray(proxy.get_unscaled())
    slope = float(proxy.slope)
    inter = float(proxy.inter)
    hdr: Any = nib.Nifti1Header.from_header(img.header)  # type: ignore[reportUnknownMemberType]
    if hdr.endianness != "<":
        hdr = hdr.as_byteswapped("<")
    hdr["magic"] = b"n+1"
    hdr["vox_offset"] = 0
    hdr.set_data_shape(raw.shape)
    hdr.set_data_dtype(img.get_data_dtype().newbyteorder("<"))
    hdr.set_zooms(img.header.get_zooms())
    if isinstance(img, nib.Nifti1Pair):  # type: ignore[reportUnknownMemberType]
        hdr.set_qform(img.header.get_qform(), int(img.header["qform_code"]))
        hdr.set_sform(img.header.get_sform(), int(img.header["sform_code"]))
    else:  # Analyze: store the (assumed) affine nibabel derives, as "aligned"
        hdr.set_qform(img.affine, 2)
        hdr.set_sform(img.affine, 2)
    if (slope in (0.0, 1.0) and inter == 0.0) or not np.isfinite(slope):
        hdr.set_slope_inter(np.nan, np.nan)
    else:
        hdr["scl_slope"], hdr["scl_inter"] = slope, inter
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(".part-" + out.name)  # keeps .nii.gz so it is gzipped
    fobj: Any
    with ImageOpener(str(tmp), "wb") as fobj:
        hdr.write_to(fobj)
        array_to_file(raw, fobj, hdr.get_data_dtype(), int(hdr["vox_offset"]), order="F")
    tmp.replace(out)


def _is_mgh(path: Path) -> bool:
    return path.suffix.lower() in _MGH


def _mgh_ras_good(path: Path) -> bool:
    """The file's own goodRASFlag; nibabel resets it to 1 when it substitutes the default."""
    fobj: Any
    with ImageOpener(str(path), "rb") as fobj:
        head: bytes = fobj.read(30)
    return int.from_bytes(head[28:30], "big", signed=True) == 1


def describe_mgh(img: Any, path: Path) -> dict[str, Any]:
    """Like describe_pair for a FreeSurfer volume; frames and TR for 4D files."""
    hdr: Any = img.header
    codes: Any = nib.aff2axcodes(img.affine)  # type: ignore[reportUnknownMemberType]
    orientation = "".join(str(c) for c in codes)
    assumed = not _mgh_ras_good(path)
    frames = int(img.shape[3]) if len(img.shape) > 3 else 1
    warnings: list[str] = []
    if assumed:
        warnings.append(
            "orientation and voxel size unknown: MGH header marks them invalid; "
            f"assumed {orientation}, 1 mm"
        )
    if frames > 1:
        warnings.append(f"{frames} frames kept as the 4th dimension of one 4D .nii.gz")
    return {
        "header_type": "FreeSurfer MGZ" if path.suffix.lower() == ".mgz" else "FreeSurfer MGH",
        "qform_code": 1,
        "sform_code": 1,
        "orientation": orientation,
        "orientation_assumed": assumed,
        "spm_mat_sidecar": False,
        "frames": frames,
        "tr_ms": float(hdr["tr"]),
        "warnings": warnings,
    }


def _write_mgh_nii_gz(img: Any, out: Path) -> None:
    """Write a MGH/MGZ volume as .nii.gz: same values, dtype, affine and voxel size."""
    data: Any = np.asanyarray(img.dataobj)  # MGH stores no scaling: raw == values
    data = data.astype(data.dtype.newbyteorder("<"), copy=False)
    affine: Any = img.affine
    nii: Any = nib.Nifti1Image(data, affine)  # type: ignore[reportUnknownMemberType]
    hdr: Any = nii.header
    hdr.set_qform(affine, 1)  # MGH vox2ras is scanner RAS
    hdr.set_sform(affine, 1)
    zooms = [float(z) for z in img.header["delta"]]
    if data.ndim > 3:
        tr = float(img.header["tr"])
        zooms.append(tr if tr > 0 else 1.0)
        hdr.set_xyzt_units("mm", "msec" if tr > 0 else "unknown")
    else:
        hdr.set_xyzt_units("mm")
    hdr.set_zooms(zooms + [1.0] * (data.ndim - len(zooms)))
    hdr.set_slope_inter(np.nan, np.nan)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(".part-" + out.name)  # keeps .nii.gz so it is gzipped
    nib.save(nii, str(tmp))  # type: ignore[reportUnknownMemberType]
    tmp.replace(out)


def convert_to_nifti(
    input_path: Path,
    output_dir: Path | None = None,
    recursive: bool = False,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Convert Analyze 7.5 / NIfTI-1 pairs (.hdr + .img) and FreeSurfer .mgz/.mgh to .nii.gz.

    Use this for hdr/img pairs (Analyze, SPM, OASIS ``*.nifti.hdr``) and FreeSurfer volumes
    (``aseg.mgz``, ``aparc+aseg.mgz``, ``T1.mgz``, ``orig.mgz``) instead of writing a script.
    No FreeSurfer install needed. For DICOM use ``convert_dcm_to_nifti``. Keeps affine, voxel
    size, data type (label maps stay integer), scaling and 4D shape (MGH frames become the 4th
    dimension); reports per file whether the orientation is real or only assumed.
    Never touches the source files; existing outputs are skipped unless ``overwrite``.

    Each file is written beside its source as ``<stem>_desc-nibabel.nii.gz``
    (``aseg.mgz`` -> ``aseg_desc-nibabel.nii.gz``, ``mpr-4.nifti.hdr`` ->
    ``mpr-4_desc-nibabel.nii.gz``), with a ``.json`` sidecar naming its source and
    whether its orientation is only assumed. A source folder that cannot be written
    sends them to ``results/medmcp/derived/<its path>``.

    Args:
        input_path: A .hdr/.img file of a pair, a .mgz/.mgh file, or a folder of them.
        output_dir: A folder the user asked for. Leave empty to write beside each
            source. A given folder is used as is, with the same file names inside
            (subfolders kept for ``recursive``).
        recursive: For a folder, also convert files in subfolders.
        overwrite: Replace existing .nii.gz outputs.

    Returns:
        Dict with tell_the_user (plain warnings, say first), written (only files this
        call wrote, with header_type, orientation, orientation_assumed, qform/sform
        codes, shape, dtype, sidecar; frames and tr_ms for .mgz/.mgh), skipped (with
        reason), output_dir (the given folder, or where the top-level files went) and
        _render.
    """
    src = Path(input_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"input_path does not exist: {src}")
    root = src if src.is_dir() else src.parent
    named_dir = Path(output_dir).expanduser().resolve() if output_dir else None
    out_dir = _outputs.derived_folder(root / "_", named_dir)

    if src.is_dir():
        files = [p for p in (src.rglob("*") if recursive else src.iterdir()) if p.is_file()]
        sources = sorted(p for p in files if p.suffix.lower() == _HDR or _is_mgh(p))
        orphans = sorted(p for p in files if p.suffix.lower() == _IMG and _partner(p, _HDR) is None)
    elif _is_mgh(src):
        sources, orphans = [src], []
    else:
        if _pair_stem(src) is None:
            raise ValueError(f"not a .hdr/.img/.mgz/.mgh file: {src}")
        hdr = src if src.suffix.lower() == _HDR else _partner(src, _HDR)
        sources = [hdr] if hdr else []
        orphans = [] if hdr else [src]

    written: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = [
        {"source": str(p), "reason": "no matching .hdr"} for p in orphans
    ]
    claimed: dict[Path, Path] = {}
    for source in sources:
        mgh = _is_mgh(source)
        if not mgh and _partner(source, _IMG) is None:
            skipped.append({"source": str(source), "reason": "no matching .img"})
            continue
        target_dir = named_dir / source.parent.relative_to(root) if named_dir else None
        out = _outputs.derived_folder(source, target_dir) / _out_name(source)
        if out in claimed:
            skipped.append(
                {"source": str(source), "reason": f"same output name as {claimed[out].name}"}
            )
            continue
        if out.exists() and not overwrite:
            skipped.append({"source": str(source), "reason": f"output exists: {out}"})
            continue
        try:
            if mgh:
                img: Any = nib.load(str(source))  # type: ignore[reportUnknownMemberType]
                info = describe_mgh(img, source)
                _write_mgh_nii_gz(img, out)
            else:
                img, mat_present = load_pair(source)
                info = describe_pair(img, mat_present)
                _write_nii_gz(img, out)
        except Exception as exc:
            skipped.append({"source": str(source), "reason": f"could not convert: {exc}"})
            continue
        claimed[out] = source
        partner = None if mgh else _partner(source, _IMG)
        sidecar = _outputs.write_sidecar(
            out,
            stack="dicom",
            tool="convert_to_nifti",
            sources=[source, *([partner] if partner else [])],
            parameters={"converter": METHOD},
            extra={
                "SourceFormat": info["header_type"],
                "OrientationAssumed": info["orientation_assumed"],
            },
        )
        written.append(
            {
                "source": str(source),
                "output": str(out),
                "sidecar": str(sidecar),
                "shape": [int(d) for d in img.shape],
                "dtype": str(img.get_data_dtype().name),
                **info,
            }
        )

    tell: list[str] = []
    for item in written:
        for w in item["warnings"]:
            if w not in tell:
                tell.append(w)
    if skipped:
        tell.append(f"{len(skipped)} file(s) skipped; see 'skipped' for reasons")
    tell = [t[:120] for t in tell[:5]]

    where = f"in: {out_dir}" if named_dir else "beside their sources"
    render = (
        f"Converted {len(written)} file(s) to .nii.gz {where}\n"
        "Say each 'tell_the_user' line first, word for word.\n"
        "Then a table: Source | Output | Header type | Orientation | Assumed?\n"
        "List 'skipped' with reasons if any. NEXT ACTION: show this, then stop."
    )
    return {
        "tell_the_user": tell,
        "output_dir": str(out_dir),
        "written": written,
        "skipped": skipped,
        "_render": render,
    }
