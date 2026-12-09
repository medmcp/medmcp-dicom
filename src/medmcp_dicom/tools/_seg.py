"""DICOM Segmentation (SEG) objects to NIfTI label maps, with highdicom.

dcm2niix treats a SEG like an image: it writes a 4D stack of the binary frames, on a
grid that is not the source series' and without the segment names. highdicom reads the
segments and their geometry instead; this module writes one label map per SEG (label
value = segment number, ``<series>_<description>_dseg.nii.gz``), the ``_dseg.tsv`` that
names its labels, and a JSON sidecar naming each segment.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

from medmcp_dicom import _outputs

#: SOP Class UID of DICOM Segmentation Storage.
SEG_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.66.4"

#: DICOM patient coordinates are LPS; NIfTI world coordinates are RAS.
_LPS_TO_RAS = (-1.0, -1.0, 1.0, 1.0)


def is_seg(path: Path) -> bool:
    """Whether *path* is a DICOM SEG object (header only; anything unreadable is not)."""
    import pydicom

    try:
        ds: pydicom.Dataset = pydicom.dcmread(  # type: ignore[assignment]
            path,  # pyright: ignore[reportUnknownMemberType]
            stop_before_pixels=True,
            specific_tags=["SOPClassUID", "Modality"],
        )
    except Exception:
        return False
    return str(getattr(ds, "SOPClassUID", "")) == SEG_SOP_CLASS or (
        str(getattr(ds, "Modality", "")).upper() == "SEG"
    )


def _safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")[:60] or "segmentation"


def _mask_labels(segments: dict[int, str]) -> dict[int, str]:
    """``label-`` values per segment number: the camelCase segment name, made unique."""
    values: dict[int, str] = {}
    for number, name in segments.items():
        try:
            values[number] = _outputs.entity_value(name)
        except ValueError:
            values[number] = f"segment{number}"
    counts = {v: list(values.values()).count(v) for v in values.values()}
    return {n: (v if counts[v] == 1 else f"{v}{n}") for n, v in values.items()}


def convert_seg(path: Path, output_dir: Path) -> dict[str, Any]:
    """Write the SEG at *path* as NIfTI label map(s) in *output_dir*; describe the result.

    Non-overlapping segments go into one label map (value = segment number),
    ``<series>_<description>_dseg.nii.gz`` with a ``_dseg.tsv`` naming its labels. When
    segments overlap, which one label map cannot hold, each segment becomes its own
    binary mask instead, ``<series>_<description>_label-<segment>_mask.nii.gz``. The
    volume spans the frames the SEG contains, placed in the scanner space of its source
    series by its affine. An existing file is never overwritten: a second conversion
    gets ``_2``, ``_3``, ... before the suffix.
    """
    import highdicom as hd
    import nibabel as nib
    import numpy as np

    seg: Any = hd.seg.segread(str(path))  # pyright: ignore[reportUnknownMemberType]
    segments = {
        int(s.SegmentNumber): str(getattr(s, "SegmentLabel", f"segment {s.SegmentNumber}"))
        for s in seg.SegmentSequence
    }
    number = str(getattr(seg, "SeriesNumber", "") or "")
    description = str(getattr(seg, "SeriesDescription", "") or "")
    stem = f"{number.zfill(3)}_{_safe_name(description)}" if number else _safe_name(description)
    ras = np.diag(_LPS_TO_RAS)
    notes: list[str] = []

    def write(array: Any, affine: Any, tail: str) -> str:
        target = output_dir / f"{stem}_{tail}.nii.gz"
        k = 1
        while target.exists():  # never overwrite an earlier conversion
            k += 1
            target = output_dir / f"{stem}_{k}_{tail}.nii.gz"
        image = cast("Any", nib.Nifti1Image)(np.asarray(array, dtype=np.uint16), ras @ affine)
        cast("Any", nib).save(image, str(target))
        return str(target)

    files: list[str] = []
    tables: list[str] = []
    volume: Any = None
    try:
        volume = seg.get_volume(combine_segments=True)
        files.append(write(volume.array, volume.affine, "dseg"))
        tables.append(str(_outputs.write_label_table(files[0], segments)))
        layout = "label map: voxel value = segment number"
    except Exception as exc:  # overlapping segments cannot share one label map
        notes.append(f"segments overlap, so each is a separate binary mask ({exc})")
        layout = "one binary mask per segment"
        labels = _mask_labels(segments)
        for seg_number in segments:
            volume = seg.get_volume(segment_numbers=[seg_number], combine_segments=True)
            files.append(write(volume.array, volume.affine, f"label-{labels[seg_number]}_mask"))
    shape = list(volume.array.shape)
    sidecar = _outputs.sidecar_path(files[0])
    meta = {
        "Modality": "SEG",
        "SeriesDescription": description,
        "SeriesNumber": number,
        "Segments": {str(k): v for k, v in segments.items()},
        "Layout": layout,
        "SourceSeriesInstanceUID": [
            str(r.SeriesInstanceUID) for r in getattr(seg, "ReferencedSeriesSequence", [])
        ],
        "Note": (
            "Converted with highdicom. The volume spans the frames the segmentation holds "
            f"({shape[0]} slices); its affine places it in the source series' scanner space."
        ),
    }
    sidecar.write_text(json.dumps(meta, indent=2))
    return {
        "nifti": files[0],
        "json": str(sidecar),
        "extra_files": files[1:] + tables,
        "series_description": description,
        "modality": "SEG",
        "series_number": number,
        "segments": meta["Segments"],
        "layout": layout,
        "shape": shape,
        "notes": notes,
    }
