"""Tests for convert_to_nifti on FreeSurfer .mgz/.mgh files with synthetic fixtures."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np

from medmcp_dicom.tools.analyze import convert_to_nifti

_OBLIQUE = np.array(
    [
        [-0.98, 0.17, 0.0, 12.5],
        [0.0, 0.0, 1.2, -30.0],
        [-0.17, -0.98, 0.0, 41.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
)


def _mgh(path: Path, data: Any, affine: Any) -> None:
    img: Any = nib.MGHImage(data, affine)  # type: ignore[reportUnknownMemberType]
    nib.save(img, str(path))  # type: ignore[reportUnknownMemberType]


def _load(path: str) -> Any:
    return nib.load(path)  # type: ignore[reportUnknownMemberType]


def test_intensity_volume_keeps_values_affine_and_zooms(tmp_path: Path) -> None:
    """A float32 T1.mgz: data, affine, zooms and dtype unchanged; orientation real."""
    rng = np.random.default_rng(0)
    data = rng.normal(100, 20, (6, 7, 8)).astype(np.float32)
    affine = np.diag([-1.0, 1.0, 1.5, 1.0])
    affine[:3, 3] = (10.0, -20.0, 5.0)
    _mgh(tmp_path / "T1.mgz", data, affine)
    r = convert_to_nifti(tmp_path / "T1.mgz", tmp_path / "out")
    (item,) = r["written"]
    assert Path(item["output"]).name == "T1_desc-nibabel.nii.gz"
    assert item["header_type"] == "FreeSurfer MGZ"
    assert item["orientation"] == "LAS"
    assert item["orientation_assumed"] is False
    assert (item["dtype"], item["frames"]) == ("float32", 1)
    assert r["tell_the_user"] == []
    out = _load(item["output"])
    assert out.get_data_dtype() == np.float32
    assert np.array_equal(np.asanyarray(out.dataobj), data)
    assert np.allclose(out.affine, affine)
    assert tuple(float(z) for z in out.header.get_zooms()) == (1.0, 1.0, 1.5)
    assert int(out.header["sform_code"]) == 1


def test_int32_label_map_stays_integer(tmp_path: Path) -> None:
    """aseg-style int32 labels stay int32 with exact label values."""
    data = np.zeros((5, 5, 5), dtype=np.int32)
    data[1:3, 1:3, 1:3] = 17
    data[3, 3, 3] = 2035
    _mgh(tmp_path / "aparc+aseg.mgz", data, np.eye(4))
    r = convert_to_nifti(tmp_path / "aparc+aseg.mgz", tmp_path / "out")
    (item,) = r["written"]
    assert Path(item["output"]).name == "aparc+aseg_desc-nibabel.nii.gz"
    assert item["dtype"] == "int32"
    out = _load(item["output"])
    assert out.get_data_dtype() == np.int32
    assert np.isnan(out.header["scl_slope"]) or float(out.header["scl_slope"]) in (0.0, 1.0)
    assert np.array_equal(np.asanyarray(out.dataobj), data)
    assert sorted(np.unique(np.asanyarray(out.dataobj)).tolist()) == [0, 17, 2035]


def test_oblique_affine_preserved(tmp_path: Path) -> None:
    """An oblique, anisotropic vox2ras (uncompressed .mgh) survives the conversion."""
    data = np.arange(4 * 5 * 6, dtype=np.int16).reshape(4, 5, 6)
    _mgh(tmp_path / "orig.mgh", data, _OBLIQUE)
    expected = _load(str(tmp_path / "orig.mgh")).affine
    r = convert_to_nifti(tmp_path / "orig.mgh", tmp_path / "out")
    (item,) = r["written"]
    assert item["header_type"] == "FreeSurfer MGH"
    out = _load(item["output"])
    assert np.allclose(out.affine, expected, atol=1e-5)
    assert np.allclose(out.affine, _OBLIQUE, atol=1e-4)
    assert out.get_data_dtype() == np.int16
    assert np.array_equal(np.asanyarray(out.dataobj), data)


def test_4d_frames_kept_and_reported(tmp_path: Path) -> None:
    """A multi-frame .mgz becomes one 4D .nii.gz; frames and TR are reported."""
    data = np.arange(3 * 3 * 3 * 4, dtype=np.float32).reshape(3, 3, 3, 4)
    img: Any = nib.MGHImage(data, np.eye(4))  # type: ignore[reportUnknownMemberType]
    img.header["tr"] = 2000.0
    nib.save(img, str(tmp_path / "bold.mgz"))  # type: ignore[reportUnknownMemberType]
    r = convert_to_nifti(tmp_path / "bold.mgz", tmp_path / "out")
    (item,) = r["written"]
    assert (item["frames"], item["tr_ms"]) == (4, 2000.0)
    assert any("4 frames" in t for t in r["tell_the_user"])
    out = _load(item["output"])
    assert out.shape == (3, 3, 3, 4)
    assert np.array_equal(np.asanyarray(out.dataobj), data)
    assert float(out.header.get_zooms()[3]) == 2000.0
    assert out.header.get_xyzt_units() == ("mm", "msec")


def test_invalid_ras_flag_is_flagged(tmp_path: Path) -> None:
    """An MGH header flagging its orientation as invalid (goodRASFlag 0) is reported."""
    _mgh(tmp_path / "x.mgh", np.zeros((2, 2, 2), np.uint8), np.eye(4))
    raw = bytearray((tmp_path / "x.mgh").read_bytes())
    raw[28:30] = (0).to_bytes(2, "big")  # goodRASFlag (nibabel sets it to 1 on save)
    (tmp_path / "x.mgh").write_bytes(bytes(raw))
    r = convert_to_nifti(tmp_path / "x.mgh", tmp_path / "out")
    (item,) = r["written"]
    assert item["orientation_assumed"] is True
    assert item["dtype"] == "uint8"
    assert item["orientation"] == "LSP"  # nibabel's default for an invalid header
    assert any("orientation and voxel size unknown" in t for t in r["tell_the_user"])


def test_folder_mixed_no_overwrite_and_name_clash(tmp_path: Path) -> None:
    """Folder: .mgz and pairs converted; existing outputs and name clashes skipped."""
    src = tmp_path / "mri"
    (src / "sub").mkdir(parents=True)
    _mgh(src / "aseg.mgz", np.ones((2, 2, 2), np.int32), np.eye(4))
    _mgh(src / "sub" / "T1.mgz", np.ones((2, 2, 2), np.float32), np.eye(4))
    pair: Any = nib.AnalyzeImage(np.ones((2, 2, 2), np.int16), np.eye(4))  # type: ignore[reportUnknownMemberType]
    nib.save(pair, str(src / "aseg.hdr"))  # type: ignore[reportUnknownMemberType]
    first = convert_to_nifti(src, recursive=True, overwrite=True)
    assert first["output_dir"] == str(src)
    assert sorted(Path(w["output"]).relative_to(tmp_path).as_posix() for w in first["written"]) == [
        "mri/aseg_desc-nibabel.nii.gz",
        "mri/sub/T1_desc-nibabel.nii.gz",
    ]
    (clash,) = first["skipped"]
    assert clash["reason"].startswith("same output name as")
    keep = src / "aseg_desc-nibabel.nii.gz"
    keep.write_bytes(b"keep me")
    second = convert_to_nifti(src, recursive=True)
    assert second["written"] == []
    assert all(s["reason"].startswith("output exists") for s in second["skipped"])
    assert keep.read_bytes() == b"keep me"
    assert sorted(p.name for p in src.iterdir()) == [
        "aseg.hdr",
        "aseg.img",
        "aseg.mgz",
        "aseg_desc-nibabel.json",
        "aseg_desc-nibabel.nii.gz",
        "sub",
    ]


def test_recursive_into_named_folder_keeps_subfolders(tmp_path: Path) -> None:
    """With a named output_dir, recursive conversion keeps the source's subfolders."""
    src = tmp_path / "mri"
    (src / "sub").mkdir(parents=True)
    _mgh(src / "sub" / "T1.mgz", np.ones((2, 2, 2), np.float32), np.eye(4))
    r = convert_to_nifti(src, tmp_path / "out", recursive=True)
    (item,) = r["written"]
    assert item["output"] == str(tmp_path / "out" / "sub" / "T1_desc-nibabel.nii.gz")
    assert Path(item["sidecar"]).is_file()
