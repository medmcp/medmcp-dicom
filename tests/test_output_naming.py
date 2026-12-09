"""convert_dcm_to_nifti follows MedMCP's file convention (NAMING.md in medmcp-template)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pydicom
import pydicom.uid
import pytest

from medmcp_dicom import _outputs
from medmcp_dicom.tools.convert import convert_dcm_to_nifti
from tests.test_convert import _write_dicom  # pyright: ignore[reportPrivateUsage]
from tests.test_convert_seg import _two_segments, _write_seg  # pyright: ignore[reportPrivateUsage]


def _export(root: Path, series: dict[str, str]) -> Path:
    """An export folder with one sub-folder of three slices per series number."""
    study = pydicom.uid.generate_uid()
    for number, description in series.items():
        folder = root / f"series_{number}"
        folder.mkdir(parents=True)
        uid = pydicom.uid.generate_uid()
        for i in range(3):
            _write_dicom(folder / f"{i}.dcm", study_uid=study, series_uid=uid, slice_index=i)
            ds: Any = pydicom.dcmread(folder / f"{i}.dcm")  # pyright: ignore[reportUnknownMemberType]
            ds.SeriesNumber = number
            ds.SeriesDescription = description
            ds.save_as(folder / f"{i}.dcm")
    return root


def test_default_goes_beside_the_export_with_dcm2niix_names(tmp_path: Path) -> None:
    """No output_dir: ``<export>_desc-dcm2niix/`` beside the export, series keep their names."""
    export = _export(tmp_path / "bench" / "LIDC-0004", {"3000534": "", "3000549": "Lung"})
    res = convert_dcm_to_nifti(export)
    folder = tmp_path / "bench" / "LIDC-0004_desc-dcm2niix"
    assert res["output_dir"] == str(folder)
    assert sorted(Path(c["nifti"]).name for c in res["converted"]) == [
        "3000534_.nii.gz",
        "3000549_Lung.nii.gz",
    ]
    assert all(Path(c["nifti"]).parent == folder for c in res["converted"])
    assert not list(export.rglob("*.nii.gz"))  # never into the DICOM folder
    assert res["sidecar_path"] == str(tmp_path / "bench" / "LIDC-0004_desc-dcm2niix.json")
    folder_side = json.loads(Path(res["sidecar_path"]).read_text())
    assert folder_side["Sources"] == [str(export)]
    assert folder_side["GeneratedBy"][0]["Tool"] == "convert_dcm_to_nifti"


def test_sidecar_extends_dcm2niix_json(tmp_path: Path) -> None:
    """dcm2niix's acquisition metadata stays; provenance keys are added to it."""
    export = _export(tmp_path / "ex", {"7": "T1"})
    [entry] = convert_dcm_to_nifti(export)["converted"]
    assert entry["json"] == entry["nifti"].replace(".nii.gz", ".json")
    side = json.loads(Path(entry["json"]).read_text())
    assert side["ConversionSoftware"] == "dcm2niix"  # dcm2niix's own key kept
    assert side["SeriesDescription"] == "T1"
    assert side["Sources"] == [str(export)]
    assert side["GeneratedBy"][0]["Name"] == "medmcp-dicom"
    assert side["Parameters"]["converter"] == "dcm2niix"
    assert side["MedMCPConvention"] == _outputs.CONVENTION_VERSION


def test_named_output_dir_holds_the_export_folder(tmp_path: Path) -> None:
    """A named folder is used as is; two exports converted into it stay apart."""
    a = _export(tmp_path / "data" / "A", {"2": "T1"})
    b = _export(tmp_path / "data" / "B", {"2": "T1"})
    out = tmp_path / "nifti"
    ra = convert_dcm_to_nifti(a, out)
    rb = convert_dcm_to_nifti(b, out)
    assert [c["nifti"] for c in ra["converted"]] == [str(out / "A_desc-dcm2niix" / "002_T1.nii.gz")]
    assert [c["nifti"] for c in rb["converted"]] == [str(out / "B_desc-dcm2niix" / "002_T1.nii.gz")]
    assert (out / "A_desc-dcm2niix.json").is_file()
    assert rb["already_in_output_dir"] == []


def test_nothing_converted_leaves_no_empty_folder(tmp_path: Path) -> None:
    """A conversion that writes nothing does not leave an empty folder beside the source."""
    src = tmp_path / "empty"
    src.mkdir()
    with (
        patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value="/fake/dcm2niix"),
        patch(
            "medmcp_dicom.tools.convert.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, "", ""),
        ),
    ):
        res = convert_dcm_to_nifti(src)
    assert res["total_series"] == 0 and res["sidecar_path"] is None
    assert not (tmp_path / "empty_desc-dcm2niix").exists()
    with (
        patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value=None),
        pytest.raises(RuntimeError),
    ):
        convert_dcm_to_nifti(src)
    assert not (tmp_path / "empty_desc-dcm2niix").exists()


def test_read_only_source_folder_falls_back_to_results(tmp_path: Path) -> None:
    """An export on a read-only drive converts to results/medmcp/derived/<its path>."""
    data = tmp_path / "ro"
    export = _export(data / "LIDC-0004", {"5": "CT"})
    data.chmod(0o555)
    try:
        res = convert_dcm_to_nifti(export)
    finally:
        data.chmod(0o755)
    expected = tmp_path / "results" / "medmcp" / "derived" / "ro" / "LIDC-0004_desc-dcm2niix"
    assert res["output_dir"] == str(expected)
    assert res["total_series"] == 1


def test_seg_label_map_is_dseg_with_label_table(tmp_path: Path) -> None:
    """A SEG becomes ``<series>_<description>_dseg.nii.gz`` with ``_dseg.tsv`` and a sidecar."""
    src = tmp_path / "SEG_1"
    src.mkdir()
    seg = _write_seg(src / "seg.dcm", *_two_segments())
    with patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value=None):
        res = convert_dcm_to_nifti(src)
    [entry] = res["converted"]
    folder = tmp_path / "SEG_1_desc-dcm2niix"
    assert entry["nifti"] == str(folder / "300_Tumour_segmentation_dseg.nii.gz")
    table = folder / "300_Tumour_segmentation_dseg.tsv"
    assert str(table) in entry["extra_files"]
    assert table.read_text() == "index\tname\n1\tNecrosis\n2\tEdema\n"
    side = json.loads(Path(entry["json"]).read_text())
    assert side["Segments"] == {"1": "Necrosis", "2": "Edema"}  # highdicom's metadata kept
    assert side["Sources"] == [str(seg)]
    assert side["Parameters"] == {"converter": "highdicom"}


def test_overlapping_seg_masks_are_named_by_segment(tmp_path: Path) -> None:
    """Overlapping segments: ``<series>_<description>_label-<segment>_mask.nii.gz`` each."""
    a = np.zeros((128, 128), dtype=bool)
    a[10:50, 10:50] = True
    b = np.zeros((128, 128), dtype=bool)
    b[30:70, 30:70] = True
    src = tmp_path / "SEG"
    src.mkdir()
    _write_seg(src / "seg.dcm", {1: a, 2: b}, {1: "Whole tumour", 2: "Core"})
    with patch("medmcp_dicom.tools.convert.find_dcm2niix", return_value=None):
        [entry] = convert_dcm_to_nifti(src)["converted"]
    names = [Path(p).name for p in [entry["nifti"], *entry["extra_files"]]]
    assert names == [
        "300_Tumour_segmentation_label-WholeTumour_mask.nii.gz",
        "300_Tumour_segmentation_label-Core_mask.nii.gz",
    ]
    for name in names:
        assert (tmp_path / "SEG_desc-dcm2niix" / name.replace(".nii.gz", ".json")).is_file()
