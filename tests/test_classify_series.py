"""Tests for classify_series: MRI weighting/contrast labels from synthetic DICOM headers."""

import csv
import tempfile
from pathlib import Path
from typing import Any

import pydicom
import pydicom.uid
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.sequence import Sequence

import medmcp_dicom.tools.classify_series as cs
from medmcp_dicom.tools._series_rules import (
    SeriesHeader,
    description_contrast,
    description_weighting,
    label_series,
)
from medmcp_dicom.tools._workspace import detect_workspace_mount
from medmcp_dicom.tools.classify_series import classify_series, classify_series_detail

# --------------------------------------------------------------------------- helpers

T1_MPRAGE: dict[str, Any] = {
    "ScanningSequence": ["GR", "IR"],
    "SequenceVariant": ["SP", "MP"],
    "SequenceName": "*tfl3d1",
    "MRAcquisitionType": "3D",
    "RepetitionTime": 2300,
    "EchoTime": 2.98,
    "InversionTime": 900,
    "FlipAngle": 9,
    "MagneticFieldStrength": 3,
}


def _write_mr(
    path: Path,
    *,
    series_uid: str,
    study_uid: str = "1.2.3",
    patient_id: str = "P1",
    series_number: str = "1",
    instance: int = 1,
    position: float = 0.0,
    modality: str = "MR",
    tags: dict[str, Any] | None = None,
) -> None:
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = pydicom.uid.MRImageStorage
    meta.MediaStorageSOPInstanceUID = pydicom.uid.generate_uid()
    meta.TransferSyntaxUID = pydicom.uid.ExplicitVRLittleEndian
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\x00" * 128)
    ds.PatientID = patient_id
    ds.PatientName = f"Doe^{patient_id}"
    ds.StudyInstanceUID = study_uid
    ds.StudyDate = "20240101"
    ds.SeriesInstanceUID = series_uid
    ds.SeriesNumber = series_number
    ds.InstanceNumber = instance
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.SOPClassUID = meta.MediaStorageSOPClassUID
    ds.Modality = modality
    ds.ImageType = ["ORIGINAL", "PRIMARY", "M", "ND"]
    ds.ImagePositionPatient = [0.0, 0.0, position]
    for key, value in (tags or {}).items():
        setattr(ds, key, value)
    pydicom.dcmwrite(str(path), ds)  # type: ignore[misc]


def _series(root: Path, name: str, n: int = 3, **kwargs: Any) -> str:
    uid = pydicom.uid.generate_uid()
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        _write_mr(folder / f"{i}.dcm", series_uid=uid, instance=i + 1, position=float(i), **kwargs)
    return uid


def _all_series(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for p in result["patients"] for st in p["studies"] for s in st["series"]]


def _one(root: Path) -> dict[str, Any]:
    (series,) = _all_series(classify_series_detail(root))
    return series


def _hdr(**kw: Any) -> SeriesHeader:
    return SeriesHeader(**kw)


# --------------------------------------------------------------------------- weighting rules


@pytest.mark.parametrize(
    ("header", "weighting", "detail"),
    [
        (
            _hdr(
                scanning_sequence=["GR", "IR"],
                te_ms=3,
                tr_ms=2300,
                ti_ms=900,
                flip_deg=9,
                field_t=3,
            ),
            "T1w",
            None,
        ),
        (_hdr(scanning_sequence=["SE"], te_ms=12, tr_ms=550), "T1w", None),
        (_hdr(scanning_sequence=["SE"], te_ms=100, tr_ms=4000), "T2w", None),
        (_hdr(scanning_sequence=["SE"], te_ms=15, tr_ms=3000), "PD", None),
        (_hdr(scanning_sequence=["SE", "IR"], te_ms=120, tr_ms=9000, ti_ms=2500), "FLAIR", None),
        (_hdr(scanning_sequence=["SE", "IR"], te_ms=60, tr_ms=4000, ti_ms=160), "other", "STIR"),
        # 3D variable-flip TSE (SPACE): nominal flip ignored, TE decides
        (
            _hdr(
                scanning_sequence=["SE"],
                acquisition_type="3D",
                sequence_name="*spc3d1",
                te_ms=400,
                tr_ms=3200,
                flip_deg=120,
            ),
            "T2w",
            None,
        ),
        # VIBE-like spoiled GRE at 3 T: flip 10 deg >> 1.3 x Ernst (~4.7 deg)
        (_hdr(scanning_sequence=["GR"], te_ms=1.5, tr_ms=4, flip_deg=10, field_t=3), "T1w", None),
        (_hdr(scanning_sequence=["GR"], te_ms=4, tr_ms=500, flip_deg=10, field_t=1.5), "PD", None),
        (
            _hdr(scanning_sequence=["GR"], te_ms=20, tr_ms=600, flip_deg=20, field_t=1.5),
            "other",
            "T2*w",
        ),
        (
            _hdr(
                scanning_sequence=["GR"],
                te_ms=20,
                tr_ms=28,
                flip_deg=15,
                field_t=3,
                image_types=[["ORIGINAL", "PRIMARY", "SWI", "NORM"]],
            ),
            "SWI",
            None,
        ),
        (_hdr(scanning_sequence=["EP"], te_ms=80, tr_ms=5000, b_values=[0, 1000]), "DWI", None),
        (_hdr(image_types=[["DERIVED", "PRIMARY", "DIFFUSION", "ADC"]]), "ADC", None),
        (
            _hdr(scanning_sequence=["EP"], te_ms=45, tr_ms=2000, instances=600, positions=20),
            "other",
            "dynamic T2*-weighted EPI (DSC perfusion or BOLD)",
        ),
        (_hdr(acquisition_contrast="FLUID_ATTENUATED"), "FLAIR", None),
        (
            _hdr(
                scanning_sequence=["GR"],
                te_ms=3.6,
                tr_ms=22,
                flip_deg=18,
                field_t=3,
                sequence_name="*fl3d1r_t70",
            ),
            "other",
            "angiography (TOF)",
        ),
    ],
)
def test_weighting_rules(header: SeriesHeader, weighting: str, detail: str | None) -> None:
    """Acquisition physics and ImageType give the expected weighting."""
    label = label_series(header)
    assert label.weighting == weighting
    assert label.weighting_detail == detail
    assert all(e.as_dict()["source"] == "dicom_header" for e in label.evidence)


def test_description_only_weighting_needs_review() -> None:
    """With no usable acquisition tags the description decides, and the series is flagged."""
    label = label_series(_hdr(description="AX FLAIR"))
    assert label.weighting == "FLAIR"
    assert label.needs_review
    assert any("free-text" in r for r in label.review_reasons)


def test_description_conflict_needs_review() -> None:
    """Physics says T2w, description says T1: keep the physics label, flag the conflict."""
    label = label_series(
        _hdr(scanning_sequence=["SE"], te_ms=100, tr_ms=4000, description="T1 post")
    )
    assert label.weighting == "T2w"
    assert any("description suggests T1w" in r for r in label.review_reasons)


def test_nothing_known_is_unknown() -> None:
    """No tags and no description: unknown, flagged."""
    label = label_series(_hdr())
    assert label.weighting == "unknown"
    assert label.contrast == "unknown"
    assert label.needs_review


# --------------------------------------------------------------------------- contrast rules


@pytest.mark.parametrize(
    ("text", "post"),
    [
        ("T1 MPRAGE POST", True),
        ("t1_se_tra+C", True),
        ("AX T1 +GD", True),
        ("T1 KM tra", True),
        ("T1 posterior fossa", False),
        ("T1 PRE", False),
        ("t1 axial", False),
    ],
)
def test_description_contrast_tokens(text: str, post: bool) -> None:
    """Post-contrast keywords are found; 'posterior' is not 'post'."""
    found, _pre = description_contrast(text)
    assert bool(found) is post


def test_pre_keyword_is_a_hint_not_no() -> None:
    """'PRE' in the description is recorded but contrast stays unknown, never 'no'."""
    label = label_series(_hdr(description="T1 PRE", scanning_sequence=["SE"], te_ms=10, tr_ms=500))
    assert label.contrast == "unknown"
    assert any(e.points_to == "pre (hint)" for e in label.evidence)


# --------------------------------------------------------------------------- tool, on files


def test_contrast_agent_tag_gives_yes(tmp_path: Path) -> None:
    """A filled ContrastBolusAgent makes contrast 'yes' with that tag as evidence."""
    _series(tmp_path, "s1", tags={**T1_MPRAGE, "ContrastBolusAgent": "Gadovist 7.5 ml"})
    s = _one(tmp_path)
    assert s["weighting"] == "T1w"
    assert s["contrast"] == "yes"
    assert any("ContrastBolusAgent" in e["from"] for e in s["evidence"])
    assert s["label_source"] == "dicom_header"


def test_anonymised_blank_contrast_tag_is_unknown(tmp_path: Path) -> None:
    """De-identified: blank agent, no description. Weighting stays, contrast unknown, not 'no'."""
    _series(tmp_path, "s1", tags={**T1_MPRAGE, "ContrastBolusAgent": ""})
    s = _one(tmp_path)
    assert s["weighting"] == "T1w"
    assert s["contrast"] == "unknown"
    assert s["needs_review"]
    assert any("pre- or post-contrast is not known" in r for r in s["review_reasons"])


def test_placeholder_none_is_not_no(tmp_path: Path) -> None:
    """ContrastBolusAgent='NONE' is a placeholder; contrast stays unknown with a note."""
    _series(tmp_path, "s1", tags={**T1_MPRAGE, "ContrastBolusAgent": "NONE"})
    s = _one(tmp_path)
    assert s["contrast"] == "unknown"
    assert any("placeholder" in e["rule"] for e in s["evidence"])


def test_repeated_t1_protocol_marks_later_series(tmp_path: Path) -> None:
    """Same T1w protocol twice in one study, no other evidence: the later one is 'yes', flagged."""
    _series(tmp_path, "pre", series_number="3", tags={**T1_MPRAGE, "AcquisitionTime": "101000"})
    _series(tmp_path, "post", series_number="9", tags={**T1_MPRAGE, "AcquisitionTime": "103000"})
    pre, post = _all_series(classify_series_detail(tmp_path))
    assert (pre["series_number"], post["series_number"]) == ("3", "9")
    assert pre["contrast"] == "unknown"
    assert any(e["points_to"] == "pre (hint)" for e in pre["evidence"])
    assert post["contrast"] == "yes"
    assert any("repeated protocol" in r for r in post["review_reasons"])


def test_diffusion_from_instance_b_values(tmp_path: Path) -> None:
    """b-values collected over all instances make a DWI series."""
    uid = pydicom.uid.generate_uid()
    for i, b in enumerate([0, 1000, 1000]):
        _write_mr(
            tmp_path / f"{i}.dcm",
            series_uid=uid,
            instance=i + 1,
            tags={
                "ScanningSequence": "EP",
                "EchoTime": 80,
                "RepetitionTime": 5000,
                "DiffusionBValue": b,
            },
        )
    s = _one(tmp_path)
    assert s["weighting"] == "DWI"


def test_derived_flags(tmp_path: Path) -> None:
    """ADC maps and localizers are flagged as derived."""
    _series(tmp_path, "adc", tags={"ImageType": ["DERIVED", "PRIMARY", "DIFFUSION", "ADC"]})
    _series(
        tmp_path,
        "loc",
        series_number="2",
        tags={"ImageType": ["ORIGINAL", "PRIMARY", "LOCALIZER"], "SeriesDescription": "localizer"},
    )
    by_num = {s["series_number"]: s for s in _all_series(classify_series_detail(tmp_path))}
    assert by_num["1"]["weighting"] == "ADC"
    assert by_num["1"]["derived"] is True
    assert (by_num["2"]["weighting"], by_num["2"]["weighting_detail"]) == ("other", "localizer")
    assert by_num["2"]["derived"] is True


def test_field_strength_from_imaging_frequency(tmp_path: Path) -> None:
    """Without MagneticFieldStrength the Ernst test uses ImagingFrequency / 42.577."""
    tags = {
        "ScanningSequence": "GR",
        "RepetitionTime": 4,
        "EchoTime": 1.5,
        "FlipAngle": 10,
        "ImagingFrequency": 123.2,
    }
    _series(tmp_path, "s1", tags=tags)
    s = _one(tmp_path)
    assert s["weighting"] == "T1w"
    assert any("ImagingFrequency" in e["from"] for e in s["evidence"])


def test_enhanced_mr_contrast_usage(tmp_path: Path) -> None:
    """Enhanced MR: AcquisitionContrast + ContrastBolusUsageSequence (agent administered)."""
    usage = Dataset()
    usage.ContrastBolusAgentAdministered = "YES"
    _series(
        tmp_path,
        "s1",
        n=1,
        tags={"AcquisitionContrast": "T1", "ContrastBolusUsageSequence": Sequence([usage])},
    )
    s = _one(tmp_path)
    assert (s["weighting"], s["contrast"]) == ("T1w", "yes")


def test_image_fields_reserved_and_phi_hidden(tmp_path: Path) -> None:
    """Image-based fields exist (null) for a later image check; patient IDs are pseudonymised."""
    _series(tmp_path, "s1", patient_id="REAL-ID", tags=T1_MPRAGE)
    result = classify_series_detail(tmp_path)
    s = _all_series(result)[0]
    assert (s["image_weighting"], s["image_contrast"], s["agreement"]) == (None, None, None)
    assert result["patients"][0]["patient_id"] == "PATIENT_001"
    assert "REAL-ID" not in str(result)


def test_non_mr_skipped_and_summary(tmp_path: Path) -> None:
    """CT series are counted, not labelled; summary counts weighting and contrast."""
    _series(tmp_path, "ct", modality="CT")
    _series(
        tmp_path,
        "t2",
        series_number="2",
        tags={"ScanningSequence": "SE", "EchoTime": 100, "RepetitionTime": 4000},
    )
    result = classify_series(tmp_path, summary_only=True)
    assert result["patients"] == []
    assert result["summary"]["non_mr_series_skipped"] == 1
    assert result["summary"]["weighting_counts"] == {"T2w": 1}
    assert result["summary"]["contrast_unknown"] == 1


def test_missing_directory_raises(tmp_path: Path) -> None:
    """A path that is not a directory is an error, not an empty result."""
    with pytest.raises(ValueError, match="not a directory"):
        classify_series(tmp_path / "nope")


# --------------------------------------------------------------------------- real-data regressions


@pytest.mark.parametrize(
    ("header", "weighting", "detail"),
    [
        # GE FIESTA-C: GRE, TE ~ TR/2, flip 65 deg -> bSSFP, not T1w
        (
            _hdr(scanning_sequence=["GR"], te_ms=2.85, tr_ms=6.7, flip_deg=65, field_t=1.5),
            "T2w",
            "bSSFP (CISS / FIESTA / TrueFISP / bFFE)",
        ),
        # Siemens CISS exported as SE, recognised from the sequence name
        (
            _hdr(scanning_sequence=["SE"], te_ms=5.2, tr_ms=10.5, sequence_name="*ci3d1"),
            "T2w",
            "bSSFP (CISS / FIESTA / TrueFISP / bFFE)",
        ),
        # breast SPGR with a 7 ms fat-sat delay stored as TI: GRE T1, not STIR
        (
            _hdr(
                scanning_sequence=["GR", "IR"],
                te_ms=4.2,
                tr_ms=6.7,
                ti_ms=7,
                flip_deg=20,
                field_t=1.5,
            ),
            "T1w",
            None,
        ),
        # T1 dark-fluid TSE: long TI, short TE
        (
            _hdr(scanning_sequence=["SE", "IR"], te_ms=9.4, tr_ms=3660, ti_ms=1500),
            "T1w",
            "T1 FLAIR",
        ),
        # fat-sat VIBE, flip near the Ernst angle: the description resolves T1 vs PD
        (
            _hdr(
                scanning_sequence=["GR"],
                te_ms=3.6,
                tr_ms=10.1,
                flip_deg=10,
                field_t=1.5,
                description="t1_vibe_fs_tra",
            ),
            "T1w",
            None,
        ),
        # GE ADC map without ImageType ADC but with the source b-value copied
        (
            _hdr(
                scanning_sequence=["EP"],
                te_ms=80,
                tr_ms=5000,
                b_values=[1400],
                description="Apparent Diffusion Coefficient",
            ),
            "ADC",
            None,
        ),
    ],
)
def test_weighting_regressions(header: SeriesHeader, weighting: str, detail: str | None) -> None:
    """Cases that open multi-site data mislabelled with the first rule set."""
    label = label_series(header)
    assert label.weighting == weighting
    assert label.weighting_detail == detail


def test_borderline_gre_without_description_stays_pd() -> None:
    """Without a description, a near-Ernst flip keeps dcm2niix's PD call."""
    label = label_series(
        _hdr(scanning_sequence=["GR"], te_ms=3.6, tr_ms=10.1, flip_deg=10, field_t=1.5)
    )
    assert label.weighting == "PD"


@pytest.mark.parametrize(
    "text", ["SAG T1 LEFT PRE GAD", "T1 pre-contrast", "T1 w/o contrast", "T1 non contrast"]
)
def test_negated_agent_is_pre_not_post(text: str) -> None:
    """'PRE GAD' and similar name the agent but mean before it."""
    post, pre = description_contrast(text)
    assert not post
    assert pre


def test_mip_in_description_is_derived() -> None:
    """A MIP named only in the description is still not an original acquisition."""
    label = label_series(
        _hdr(scanning_sequence=["GR"], te_ms=1.5, tr_ms=4.2, flip_deg=12, description="POST MIP")
    )
    assert label.derived


def test_repeated_protocol_respects_pre_description(tmp_path: Path) -> None:
    """A later repeat whose description says PRE is not called post-contrast."""
    _series(tmp_path, "a", series_number="3", tags={**T1_MPRAGE, "AcquisitionTime": "101000"})
    _series(
        tmp_path,
        "b",
        series_number="9",
        tags={**T1_MPRAGE, "AcquisitionTime": "103000", "SeriesDescription": "AX T1 PRE"},
    )
    _first, later = _all_series(classify_series_detail(tmp_path))
    assert later["contrast"] == "unknown"


# ------------------------------------------------------------- SWI, multi-echo GRE, QSM

GRE_3T: dict[str, Any] = {
    "ScanningSequence": "GR",
    "SequenceVariant": "SP",
    "MRAcquisitionType": "3D",
    "MagneticFieldStrength": 3,
    "RepetitionTime": 35,
    "FlipAngle": 15,
}
ME_TE: list[float | None] = [4.92, 9.84, 14.76, 19.68, 24.6, 29.52]
SIEMENS_M = ["ORIGINAL", "PRIMARY", "M", "ND"]
SIEMENS_P = ["ORIGINAL", "PRIMARY", "P", "ND"]
PHILIPS_M = ["ORIGINAL", "PRIMARY", "M_FFE", "M", "FFE"]
PHILIPS_P = ["ORIGINAL", "PRIMARY", "PHASE MAP", "P", "FFE"]
GE_ORIG = ["ORIGINAL", "PRIMARY", "OTHER"]


def _echo_series(
    root: Path,
    description: str,
    image_types: list[list[str]],
    echo_times: list[float | None],
    tags: dict[str, Any],
) -> None:
    """One series with every (ImageType, echo) combination over two slice positions."""
    uid = pydicom.uid.generate_uid()
    folder = root / "s"
    folder.mkdir(parents=True)
    i = 0
    for it in image_types:
        for echo, te in enumerate(echo_times, start=1):
            for pos in range(2):
                i += 1
                extra: dict[str, Any] = {"SeriesDescription": description, "ImageType": it}
                if te is not None:
                    extra["EchoTime"] = te
                if len(echo_times) > 1:
                    extra["EchoNumbers"] = echo
                _write_mr(
                    folder / f"{i:03d}.dcm",
                    series_uid=uid,
                    instance=i,
                    position=float(pos),
                    tags={**tags, **extra},
                )


@pytest.mark.parametrize(
    ("description", "image_types", "echo_times", "tags", "weighting", "detail", "derived"),
    [
        # Siemens multi-echo GRE for QSM: magnitude and phase series
        ("gre_qsm_6e", [SIEMENS_M], ME_TE, GRE_3T, "other", "multi-echo GRE, magnitude", False),
        ("gre_qsm_6e", [SIEMENS_P], ME_TE, GRE_3T, "other", "multi-echo GRE, phase", False),
        # Philips 3D mFFE, magnitude and phase in one series; named after its purpose
        (
            "3D_ME_FFE",
            [PHILIPS_M, PHILIPS_P],
            [3.1, 8.1, 13.1, 18.1, 23.1, 28.1],
            {**GRE_3T, "RepetitionTime": 31, "FlipAngle": 17},
            "other",
            "multi-echo GRE, magnitude+phase",
            False,
        ),
        ("QSM", [PHILIPS_M], ME_TE, GRE_3T, "other", "multi-echo GRE, magnitude", False),
        # GE: SWAN is SWI; a plain multi-echo GRE stays multi-echo GRE
        (
            "Ax SWAN",
            [GE_ORIG],
            [4.5, 9.8, 15.1, 20.4, 25.7, 31.0],
            GRE_3T,
            "other",
            "multi-echo GRE",
            False,
        ),
        (
            "QSM 3D ME GRE",
            [GE_ORIG],
            ME_TE,
            {**GRE_3T, "FlipAngle": 20},
            "other",
            "multi-echo GRE",
            False,
        ),
        # Siemens SWI product series
        (
            "t2_swi3d_tra_Mag",
            [[*SIEMENS_M, "NORM"]],
            [20.0],
            {**GRE_3T, "SequenceName": "*swi3d1r"},
            "SWI",
            None,
            False,
        ),
        (
            "t2_swi3d_tra_Pha",
            [SIEMENS_P],
            [20.0],
            {**GRE_3T, "SequenceName": "*swi3d1r"},
            "SWI",
            "phase",
            False,
        ),
        (
            "t2_swi3d_tra_mIP_Images(SW)",
            [["DERIVED", "PRIMARY", "MNIP", "ND", "NORM"]],
            [20.0],
            GRE_3T,
            "SWI",
            "minIP",
            True,
        ),
        # Philips SWIp (4 echoes) and its minIP, which carries only the first, short TE
        (
            "SWIp",
            [PHILIPS_M],
            [7.2, 13.4, 19.6, 25.8],
            GRE_3T,
            "other",
            "multi-echo GRE, magnitude",
            False,
        ),
        # ReproIn name of a Siemens QSM protocol (openneuro ds008825), phase of each echo
        (
            "swi-swi_acq-QSM",
            [["ORIGINAL", "PRIMARY", "P", "DIS3D", "DIS2D", "PHASE"]],
            [6.34, 12.6, 18.9, 25.2, 31.5],
            {**GRE_3T, "SequenceName": "*fl3d5r", "RepetitionTime": 33},
            "other",
            "multi-echo GRE, phase",
            False,
        ),
        (
            "mIP_SWIp",
            [["DERIVED", "PRIMARY", "PROJECTION IMAGE", "M", "FFE"]],
            [7.2],
            GRE_3T,
            "SWI",
            "minIP",
            True,
        ),
        # QSM maps: scanner-made, and made outside the scanner (secondary capture)
        (
            "QSM_Images",
            [["DERIVED", "PRIMARY", "QSM", "ND"]],
            [20.0],
            GRE_3T,
            "other",
            "QSM map",
            True,
        ),
        ("QSM", [["DERIVED", "SECONDARY"]], [None], {}, "other", "QSM map", True),
        (
            "chimap MEDI",
            [["DERIVED", "SECONDARY", "OTHER"]],
            [4.92],
            GRE_3T,
            "other",
            "QSM map",
            True,
        ),
        # Unchanged: ME-MPRAGE stays T1w, a dual-echo SE pair is not multi-echo GRE
        (
            "T1_MEMPRAGE",
            [SIEMENS_M],
            [1.64, 3.5, 5.36, 7.22],
            {
                **GRE_3T,
                "ScanningSequence": ["GR", "IR"],
                "RepetitionTime": 2530,
                "InversionTime": 1100,
                "FlipAngle": 7,
            },
            "T1w",
            None,
            False,
        ),
        (
            "PD_T2_tse",
            [SIEMENS_M],
            [12.0, 90.0],
            {"ScanningSequence": "SE", "RepetitionTime": 3000, "MagneticFieldStrength": 3},
            "PD",
            None,
            False,
        ),
    ],
)
def test_swi_multi_echo_and_qsm(
    tmp_path: Path,
    description: str,
    image_types: list[list[str]],
    echo_times: list[float | None],
    tags: dict[str, Any],
    weighting: str,
    detail: str | None,
    derived: bool,
) -> None:
    """Vendor-typical SWI / multi-echo GRE / QSM headers are not read as T1w, PD or unknown."""
    _echo_series(tmp_path, description, image_types, echo_times, tags)
    s = _one(tmp_path)
    assert (s["weighting"], s["weighting_detail"], s["derived"]) == (weighting, detail, derived)
    assert s["echo_times_ms"] == sorted(t for t in echo_times if t is not None)


def test_multi_echo_gre_is_not_a_repeated_t1_protocol(tmp_path: Path) -> None:
    """Two multi-echo GRE series (magnitude, phase) must not pair up as T1w pre/post."""
    for name, it in (("mag", SIEMENS_M), ("pha", SIEMENS_P)):
        _echo_series(tmp_path / name, "QSM", [it], ME_TE, {**GRE_3T, "FlipAngle": 20})
    series = _all_series(classify_series_detail(tmp_path))
    assert all(s["contrast"] == "unknown" for s in series)
    assert {s["weighting_detail"] for s in series} == {
        "multi-echo GRE, magnitude",
        "multi-echo GRE, phase",
    }


@pytest.mark.parametrize(
    ("header", "weighting", "detail"),
    [
        # NIfTI of one echo (dcm2niix sidecar): EchoNumber 4 alone says multi-echo
        (
            _hdr(
                scanning_sequence=["GR"],
                te_ms=19.7,
                tr_ms=35,
                flip_deg=15,
                field_t=3,
                echo_numbers=[4],
                image_types=[SIEMENS_M],
            ),
            "other",
            "multi-echo GRE, magnitude",
        ),
        # QSM map without any header, file name only (BIDS Chimap)
        (_hdr(description="sub 01 Chimap"), "other", "QSM map"),
        # QSM map whose sidecar was copied from the first echo
        (
            _hdr(
                description="qsm",
                scanning_sequence=["GR"],
                te_ms=4.9,
                tr_ms=35,
                flip_deg=15,
                field_t=3,
            ),
            "other",
            "QSM map",
        ),
        (_hdr(description="sub 01 echo 1 part mag MEGRE"), "other", "multi-echo GRE, magnitude"),
        # Sparse sidecar (EchoTime only), BIDS T2star suffix, six echo files (ds007418)
        (
            _hdr(
                description="sub 01 ses 7t echo 1 part pha T2star",
                echo_times=[10.2, 14.0, 18.0, 22.0, 26.0, 30.0],
            ),
            "other",
            "multi-echo GRE, phase",
        ),
        (_hdr(description="sub 01 echo 1 part phase MEGRE"), "other", "multi-echo GRE, phase"),
    ],
)
def test_swi_qsm_header_rules(header: SeriesHeader, weighting: str, detail: str | None) -> None:
    """Sidecar-like and name-only headers reach the same labels."""
    lab = label_series(header)
    assert (lab.weighting, lab.weighting_detail) == (weighting, detail)


def test_multi_echo_described_as_swi_is_flagged(tmp_path: Path) -> None:
    """Separate echoes named SWI are GRE source images; the label says so and asks."""
    _echo_series(tmp_path, "t2_swi_me", [SIEMENS_M], ME_TE, GRE_3T)
    s = _one(tmp_path)
    assert (s["weighting"], s["weighting_detail"]) == ("other", "multi-echo GRE, magnitude")
    assert any("description says SWI" in r for r in s["review_reasons"])


# --------------------------------------------------------------------------- field maps


def test_two_echo_field_map_is_not_t1(tmp_path: Path) -> None:
    """A 2-echo gre_field_mapping reads as a field map, not as T1w.

    Short TE and long TR pass the GRE rules as T1w; the protocol name decides, so there
    is no review and no T1w contrast question.
    """
    tags = {**GRE_3T, "MRAcquisitionType": "2D", "RepetitionTime": 400, "FlipAngle": 60}
    _echo_series(tmp_path, "gre_field_mapping", [SIEMENS_M], [5.19, 7.65], tags)
    s = _one(tmp_path)
    assert (s["weighting"], s["weighting_detail"]) == ("other", "field map")
    assert s["needs_review"] is False


@pytest.mark.parametrize(
    "text",
    ["gre_field_mapping", "fmap_magnitude", "B0 map", "B0_map_phase", "FieldMap", "field map"],
)
def test_field_map_words(text: str) -> None:
    """Common field-map protocol names read as a field map."""
    assert description_weighting(text) == ("other", "field map")


@pytest.mark.parametrize("text", ["ep2d_diff b0", "t1_mprage", "T2 map", "B0 DWI"])
def test_not_field_map_words(text: str) -> None:
    """A bare b0 (diffusion) or a relaxation map is not a field map."""
    assert description_weighting(text) != ("other", "field map")


# --------------------------------------------------------------------------- tool result


def _t1_pair(root: Path, patient_id: str = "P1") -> None:
    """One T1w series with no contrast evidence: needs review."""
    _series(root, f"{patient_id}_t1", patient_id=patient_id, tags=T1_MPRAGE)


def test_tool_result_lists_review_rows_and_writes_details(tmp_path: Path) -> None:
    """needs_review_series is compact; every series with evidence is in the CSV."""
    _t1_pair(tmp_path)
    _series(
        tmp_path,
        "t2",
        series_number="2",
        tags={"ScanningSequence": "SE", "EchoTime": 100, "RepetitionTime": 4000},
    )
    result = classify_series(tmp_path)
    (row,) = result["needs_review_series"]
    assert set(row) == {
        "patient_id",
        "study_date",
        "series_number",
        "series_uid",
        "series_description",
        "weighting",
        "weighting_detail",
        "contrast",
        "echo_times_ms",
        "reasons",
    }
    assert (row["weighting"], row["contrast"]) == ("T1w", "unknown")
    assert row["echo_times_ms"] == [2.98]
    assert all("evidence" not in s for s in _all_series(result))
    details = Path(result["details_file"])
    assert details == tmp_path / ".medmcp" / "classify_series.csv"
    with details.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    assert all(r["evidence"] for r in rows)
    assert {r["needs_review"] for r in rows} == {"True", "False"}
    # A second run does not read its own CSV as a DICOM file.
    assert classify_series(tmp_path)["summary"]["skipped_files"] == 0


def test_many_series_stay_out_of_the_result(tmp_path: Path) -> None:
    """Above 60 series the per-series rows are only in the details file."""
    for i in range(61):
        _series(
            tmp_path,
            f"t2_{i}",
            n=1,
            series_number=str(i),
            tags={"ScanningSequence": "SE", "EchoTime": 100, "RepetitionTime": 4000},
        )
    _t1_pair(tmp_path, "P2")
    result = classify_series(tmp_path)
    assert result["patients"] == []
    assert result["summary"]["mr_series"] == 62
    assert len(result["needs_review_series"]) == 1
    assert "details_file" in result["_render"]


def _unwritable_root(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    _t1_pair(data)
    (data / ".medmcp").write_text("not a folder")  # mkdir fails like on a read-only mount
    return data


def test_details_fall_back_to_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read-only data folder: the details go to <workspace>/results/medmcp/dicom/."""
    data = _unwritable_root(tmp_path)
    monkeypatch.setenv("MEDMCP_WORKSPACE", str(tmp_path / "ws"))
    result = classify_series(data)
    details = Path(result["details_file"])
    assert details.parent == tmp_path / "ws" / "results" / "medmcp" / "dicom"
    assert details.name.startswith("classify_series-") and details.is_file()


def test_no_details_path_when_nothing_is_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a container without a usable workspace there is no dead /tmp path."""
    data = _unwritable_root(tmp_path)
    monkeypatch.delenv("MEDMCP_WORKSPACE", raising=False)
    monkeypatch.setattr(cs, "workspace_root", lambda: None)
    monkeypatch.setattr(cs, "in_container", lambda: True)
    result = classify_series(data)
    assert result["details_file"] is None
    assert "No per-series file was written" in result["_render"]


def test_development_install_uses_the_temp_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside a container and without a workspace, the temp folder is readable."""
    data = _unwritable_root(tmp_path)
    monkeypatch.setattr(cs, "workspace_root", lambda: None)
    monkeypatch.setattr(cs, "in_container", lambda: False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    result = classify_series(data)
    assert Path(result["details_file"]).parent == tmp_path / "tmp" / "medmcp-dicom"


def test_workspace_mount_from_mountinfo(tmp_path: Path) -> None:
    """The single top-level non-system bind mount is the workspace."""
    ws = tmp_path / "ws"
    (ws / "ext").mkdir(parents=True)
    info = tmp_path / "mountinfo"
    info.write_text(
        "1 0 0:1 / / rw - overlay overlay rw\n"
        "2 1 0:2 / /proc rw - proc proc rw\n"
        f"3 1 8:1 /x {ws} rw - ext4 /dev/sda1 rw\n"
        f"4 3 8:2 /y {ws}/ext rw - ext4 /dev/sdb1 rw\n"
        "5 1 8:1 /z /etc/hosts rw - ext4 /dev/sda1 rw\n"
    )
    assert detect_workspace_mount(info) == ws
