"""DICOM SEG objects become NIfTI label maps with named segments, not dcm2niix 4D stacks."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import highdicom as hd
import nibabel as nib
import numpy as np
import pydicom
from pydicom.data import get_testdata_file
from pydicom.sr.codedict import codes

from medmcp_dicom.tools._seg import is_seg
from medmcp_dicom.tools.convert import convert_dcm_to_nifti


def _ct() -> pydicom.Dataset:
    path = cast("str", get_testdata_file("CT_small.dcm"))
    ds: pydicom.Dataset = pydicom.dcmread(path)  # type: ignore[assignment]  # pyright: ignore[reportUnknownMemberType]
    return ds


def _description(number: int, label: str) -> hd.seg.SegmentDescription:
    return hd.seg.SegmentDescription(
        segment_number=number,
        segment_label=label,
        segmented_property_category=codes.SCT.MorphologicallyAbnormalStructure,
        segmented_property_type=codes.SCT.Neoplasm,
        algorithm_type=hd.seg.SegmentAlgorithmTypeValues.MANUAL,
    )


def _write_seg(path: Path, masks: dict[int, Any], labels: dict[int, str]) -> Path:
    """A SEG over CT_small with one binary frame per segment number in *masks*."""
    ct = _ct()
    numbers = sorted(masks)
    pixel_array = np.stack([masks[n] for n in numbers], axis=-1)[np.newaxis].astype(bool)
    seg = hd.seg.Segmentation(
        source_images=[ct],
        pixel_array=pixel_array,
        segmentation_type=hd.seg.SegmentationTypeValues.BINARY,
        segment_descriptions=[_description(n, labels[n]) for n in numbers],
        series_instance_uid=hd.UID(),
        series_number=300,
        sop_instance_uid=hd.UID(),
        instance_number=1,
        manufacturer="medmcp-tests",
        manufacturer_model_name="synthetic",
        software_versions="0",
        device_serial_number="0",
        series_description="Tumour segmentation",
    )
    seg.save_as(path)
    return path


def _two_segments() -> tuple[dict[int, Any], dict[int, str]]:
    a = np.zeros((128, 128), dtype=bool)
    a[10:30, 10:30] = True
    b = np.zeros((128, 128), dtype=bool)
    b[60:90, 60:90] = True
    return {1: a, 2: b}, {1: "Necrosis", 2: "Edema"}


def test_a_seg_is_recognised_and_an_image_is_not(tmp_path: Path) -> None:
    """SOP class / modality decide, from the header alone."""
    seg = _write_seg(tmp_path / "seg.dcm", *_two_segments())
    assert is_seg(seg)
    assert not is_seg(Path(cast("str", get_testdata_file("CT_small.dcm"))))
    (tmp_path / "notes.txt").write_text("not dicom")
    assert not is_seg(tmp_path / "notes.txt")


def test_a_folder_of_seg_becomes_a_named_label_map_without_dcm2niix(tmp_path: Path) -> None:
    """Label value = segment number, names in the sidecar, geometry from the source CT."""
    src = tmp_path / "SEG_1"
    src.mkdir()
    masks, labels = _two_segments()
    _write_seg(src / "seg.dcm", masks, labels)
    out = tmp_path / "out"
    with patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value=None):
        res = convert_dcm_to_nifti(src, out)  # no dcm2niix needed for SEG only
    [entry] = res["converted"]
    assert entry["modality"] == "SEG"
    assert entry["segments"] == {"1": "Necrosis", "2": "Edema"}
    assert entry["layout"].startswith("label map")
    image: Any = nib.load(entry["nifti"])  # pyright: ignore[reportUnknownMemberType]
    data = np.asarray(image.dataobj)
    assert sorted(np.unique(data).tolist()) == [0, 1, 2]
    assert int((data == 1).sum()) == int(masks[1].sum())
    assert int((data == 2).sum()) == int(masks[2].sum())
    # Pixel spacing of the source CT survives (0.661 mm in-plane).
    assert np.allclose(sorted(image.header.get_zooms())[:2], [0.661468, 0.661468], atol=1e-4)
    sidecar = json.loads(Path(entry["json"]).read_text())
    assert sidecar["Segments"] == {"1": "Necrosis", "2": "Edema"}
    assert "label value" in res["_render"] or "segments" in res["_render"]


def test_overlapping_segments_become_one_mask_each(tmp_path: Path) -> None:
    """Segments that overlap cannot share one label map: one binary mask each."""
    a = np.zeros((128, 128), dtype=bool)
    a[10:50, 10:50] = True
    b = np.zeros((128, 128), dtype=bool)
    b[30:70, 30:70] = True  # overlaps a
    src = tmp_path / "SEG"
    src.mkdir()
    _write_seg(src / "seg.dcm", {1: a, 2: b}, {1: "Whole tumour", 2: "Core"})
    with patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value=None):
        res = convert_dcm_to_nifti(src, tmp_path / "out")
    [entry] = res["converted"]
    assert entry["layout"] == "one binary mask per segment"
    assert len([entry["nifti"], *entry["extra_files"]]) == 2


def test_dcm2niix_only_sees_the_images_next_to_a_seg(tmp_path: Path) -> None:
    """In a mixed folder the SEG is converted here and kept away from dcm2niix."""
    src = tmp_path / "study"
    src.mkdir()
    shutil.copy(cast("str", get_testdata_file("CT_small.dcm")), src / "ct.dcm")
    _write_seg(src / "seg.dcm", *_two_segments())
    out = tmp_path / "out"
    seen: list[list[str]] = []

    def fake_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        source = Path(cmd[-1])
        seen.append(sorted(p.name for p in source.iterdir()))
        (Path(cmd[cmd.index("-o") + 1]) / "001_CT.nii.gz").write_bytes(b"x")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with (
        patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value="/fake/dcm2niix"),
        patch("medmcp_dicom.tools.convert.subprocess.run", side_effect=fake_run),
    ):
        res = convert_dcm_to_nifti(src, out)
    assert seen == [["000000_ct.dcm"]]
    assert sorted(c["modality"] for c in res["converted"]) == ["", "SEG"]
    assert res["total_series"] == 2


def test_an_unreadable_seg_is_a_warning_not_a_crash(tmp_path: Path) -> None:
    """A SEG that fails to convert is named in the warnings; the call still returns."""
    src = tmp_path / "SEG"
    src.mkdir()
    seg = _write_seg(src / "seg.dcm", *_two_segments())
    with (
        patch("medmcp_dicom.tools.convert.convert_seg", side_effect=ValueError("broken frames")),
        patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value=None),
    ):
        res = convert_dcm_to_nifti(src, tmp_path / "out")
    assert res["total_series"] == 0
    assert res["warnings"] == [f"SEG {seg.name} not converted: ValueError: broken frames"]


def test_an_existing_output_is_never_overwritten(tmp_path: Path) -> None:
    """Converting twice into one folder gives a second file, not a replaced one."""
    src = tmp_path / "SEG"
    src.mkdir()
    _write_seg(src / "seg.dcm", *_two_segments())
    out = tmp_path / "out"
    with patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value=None):
        first = convert_dcm_to_nifti(src, out)["converted"][0]["nifti"]
        second = convert_dcm_to_nifti(src, out)["converted"][0]["nifti"]
    assert first != second
    assert Path(first).exists() and Path(second).exists()
