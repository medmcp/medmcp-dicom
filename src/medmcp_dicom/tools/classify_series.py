"""MRI series classification from DICOM headers (weighting, contrast, derived)."""

from __future__ import annotations

import csv
import hashlib
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pydicom
from pydicom.dataset import Dataset

from medmcp_dicom import _outputs
from medmcp_dicom.tools._series_rules import (
    LABEL_SOURCE,
    Evidence,
    SeriesHeader,
    SeriesLabel,
    finish,
    label_series,
    protocol_signature,
)
from medmcp_dicom.tools._workspace import MEDMCP_DIR, in_container, walk_data, workspace_root

_CONTRAST_KEYWORDS = (
    "ContrastBolusAgent",
    "ContrastBolusIngredient",
    "ContrastBolusRoute",
    "ContrastBolusVolume",
    "ContrastBolusTotalDose",
    "ContrastBolusIngredientConcentration",
)
_GYRO_MHZ_PER_T = 42.577
_MAX_DETAIL_SERIES = 60
_MAX_REVIEW_ROWS = 50
_DETAILS_NAME = "classify_series.csv"


def _str(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip()


def _list(v: Any) -> list[str]:
    if v is None or v == "":
        return []
    if isinstance(v, str):
        return [p.strip() for p in v.split("\\") if p.strip()]
    try:
        return [str(x).strip() for x in v if str(x).strip()]  # pyright: ignore[reportUnknownVariableType]
    except TypeError:
        return [str(v).strip()]


def _float(v: Any) -> float | None:
    try:
        if v is None or v == "":
            return None
        if not isinstance(v, (int, float, str)):
            v = next(iter(v))  # pyright: ignore[reportUnknownArgumentType]
        return float(v)  # pyright: ignore[reportUnknownArgumentType]
    except (TypeError, ValueError, IndexError):
        return None


def _find(ds: Dataset, keyword: str) -> Any:
    """Keyword at top level, else inside the (shared, then first per-frame) functional groups."""
    if keyword in ds:
        return ds.get(keyword)
    for group_kw in ("SharedFunctionalGroupsSequence", "PerFrameFunctionalGroupsSequence"):
        groups: Any = ds.get(group_kw)
        if not groups:
            continue
        for sub in groups[0]:
            if sub.VR == "SQ" and sub.value:
                item = sub.value[0]
                if keyword in item:
                    return item.get(keyword)
    return None


def _b_values(ds: Dataset) -> tuple[list[float], str]:
    """b-values from the standard tag (also per frame) or the vendor private tags."""
    found: list[float] = []
    tag = ""
    std = _float(ds.get("DiffusionBValue"))
    if std is not None:
        found.append(std)
        tag = "DiffusionBValue (0018,9087)"
    frames: Any = ds.get("PerFrameFunctionalGroupsSequence")
    if frames:
        for fr in frames:
            diff: Any = fr.get("MRDiffusionSequence")
            if diff:
                b = _float(diff[0].get("DiffusionBValue"))
                if b is not None:
                    found.append(b)
                    tag = "MRDiffusionSequence/DiffusionBValue"
    if found:
        return found, tag
    for private, name in (
        ((0x0019, 0x100C), "Siemens (0019,100C)"),
        ((0x2001, 0x1003), "Philips (2001,1003)"),
    ):
        if private in ds:
            b = _float(ds[private].value)
            if b is not None:
                return [b], name
    if (0x0043, 0x1039) in ds:  # GE: first value, sometimes offset by 1e9
        b = _float(ds[0x0043, 0x1039].value)
        if b is not None:
            return [b % 100000], "GE (0043,1039)"
    return [], ""


def _header_from(ds: Dataset) -> SeriesHeader:
    h = SeriesHeader(
        description=_str(ds.get("SeriesDescription")),
        protocol=_str(ds.get("ProtocolName")),
        scanning_sequence=[s.upper() for s in _list(ds.get("ScanningSequence"))],
        sequence_variant=_list(ds.get("SequenceVariant")),
        scan_options=_list(ds.get("ScanOptions")),
        sequence_name=_str(ds.get("SequenceName") or _find(ds, "PulseSequenceName")),
        acquisition_type=_str(ds.get("MRAcquisitionType")),
        tr_ms=_float(_find(ds, "RepetitionTime")),
        te_ms=_float(ds.get("EchoTime")) or _float(_find(ds, "EffectiveEchoTime")),
        ti_ms=_float(ds.get("InversionTime")) or _float(_find(ds, "InversionTimes")),
        flip_deg=_float(_find(ds, "FlipAngle")),
        acquisition_contrast=_str(ds.get("AcquisitionContrast")),
        temporal_positions=int(_float(ds.get("NumberOfTemporalPositions")) or 0),
    )
    if not h.scanning_sequence:  # enhanced MR: EchoPulseSequence / InversionRecovery
        eps = _str(ds.get("EchoPulseSequence")).upper()
        seq = {"SPIN": ["SE"], "GRADIENT": ["GR"], "BOTH": ["SE", "GR"]}.get(eps, [])
        if _str(_find(ds, "InversionRecovery")).upper() == "YES":
            seq.append("IR")
        if _str(ds.get("EchoPlanarPulseSequence")).upper() == "YES":
            seq.append("EP")
        h.scanning_sequence = seq
    field_t = _float(ds.get("MagneticFieldStrength"))
    if field_t is not None and field_t > 100:  # some old exports store gauss
        field_t /= 10000.0
    if field_t:
        h.field_t, h.field_from = field_t, ""
    else:
        freq = _float(_find(ds, "ImagingFrequency")) or _float(_find(ds, "TransmitterFrequency"))
        if freq:
            h.field_t, h.field_from = round(freq / _GYRO_MHZ_PER_T, 2), " (from ImagingFrequency)"
    for kw in _CONTRAST_KEYWORDS:
        v = _find(ds, kw)
        if v is not None and _str(v):
            h.contrast_tags[kw] = _str(v)
    agents: Any = _find(ds, "ContrastBolusAgentSequence")
    if agents:
        names = [_str(a.get("CodeMeaning")) for a in agents]
        h.contrast_tags["ContrastBolusAgentSequence"] = (
            ", ".join(n for n in names if n) or "present"
        )
    usage: Any = _find(ds, "ContrastBolusUsageSequence")
    if usage and any(_str(u.get("ContrastBolusAgentAdministered")).upper() == "YES" for u in usage):
        h.contrast_tags["ContrastBolusUsageSequence"] = "agent administered"
    return h


@dataclass
class _Acc:
    """Per-series accumulator over instances."""

    patient_id: str
    patient_name: Any
    study_key: str
    study_uid: str
    study_date: str
    series_number: str
    modality: str
    first: Dataset
    instances: int = 0
    image_types: list[tuple[str, ...]] = field(default_factory=lambda: [])
    b_values: set[float] = field(default_factory=lambda: set())
    b_tag: str = ""
    positions: set[tuple[float, ...]] = field(default_factory=lambda: set())
    echo_times: set[float] = field(default_factory=lambda: set())
    echo_numbers: set[int] = field(default_factory=lambda: set())
    first_time: str = ""


def _order_key(a: _Acc) -> tuple[str, int]:
    try:
        n = int(a.series_number)
    except ValueError:
        n = 9999
    return (a.first_time or "", n)


def _series_number_key(a: _Acc) -> tuple[int, str]:
    try:
        return (int(a.series_number), "")
    except ValueError:
        return (9999, a.series_number)


def _scan(root: Path) -> tuple[dict[str, _Acc], int]:
    series: dict[str, _Acc] = {}
    skipped = 0
    for dirpath, _, filenames in walk_data(root):
        for fname in sorted(filenames):
            try:
                ds: Dataset = pydicom.dcmread(  # type: ignore[assignment]
                    str(Path(dirpath) / fname), stop_before_pixels=True
                )
            except Exception:
                skipped += 1
                continue
            uid = _str(ds.get("SeriesInstanceUID"))
            if not uid:
                skipped += 1
                continue
            acc = series.get(uid)
            if acc is None:
                study_uid = _str(ds.get("StudyInstanceUID"))
                study_date = _str(ds.get("StudyDate"))
                patient_id = _str(ds.get("PatientID")) or "UNKNOWN"
                acc = _Acc(
                    patient_id=patient_id,
                    patient_name=ds.get("PatientName", ""),
                    # Group by patient + date: some archives give each series its own
                    # StudyInstanceUID, which would hide a pre/post pair.
                    study_key=f"{patient_id}|{study_date}"
                    if study_date
                    else f"{patient_id}|{study_uid}",
                    study_uid=study_uid,
                    study_date=study_date,
                    series_number=_str(ds.get("SeriesNumber")),
                    modality=_str(ds.get("Modality")),
                    first=ds,
                )
                series[uid] = acc
            acc.instances += int(_float(ds.get("NumberOfFrames")) or 1)
            it = tuple(t.upper() for t in _list(ds.get("ImageType")))
            if it and it not in acc.image_types:
                acc.image_types.append(it)
            bvals, btag = _b_values(ds)
            if bvals:
                acc.b_values.update(bvals)
                acc.b_tag = acc.b_tag or btag
            te = _float(ds.get("EchoTime"))
            if te is not None and te > 0:
                acc.echo_times.add(round(te, 3))
            for n in _list(ds.get("EchoNumbers")):
                if n.isdigit():
                    acc.echo_numbers.add(int(n))
            pos = ds.get("ImagePositionPatient")
            if pos is not None:
                acc.positions.add(tuple(round(float(p), 1) for p in pos))
            t = _str(ds.get("AcquisitionTime")) or _str(ds.get("SeriesTime"))
            if t and (not acc.first_time or t < acc.first_time):
                acc.first_time = t
    return series, skipped


def _study_pass(members: list[tuple[_Acc, SeriesHeader, SeriesLabel]]) -> None:
    """A T1w protocol repeated later in the same study is typical of a post-contrast repeat."""
    by_sig: dict[tuple[Any, ...], list[tuple[_Acc, SeriesHeader, SeriesLabel]]] = {}
    for m in members:
        acc, h, lab = m
        if lab.weighting == "T1w" and not lab.derived:
            by_sig.setdefault(protocol_signature(h), []).append(m)
    for group in by_sig.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda m: _order_key(m[0]))
        first_acc = group[0][0]
        for acc, _h, lab in group[1:]:
            if lab.pre_hint:  # the description itself says pre-contrast
                continue
            lab.evidence.append(
                Evidence(
                    "contrast",
                    "yes",
                    f"same T1w protocol as series {first_acc.series_number or '—'}, "
                    f"acquired later in the study (series {acc.series_number or '—'})",
                    "repeated T1w protocol in one study (typical pre/post pair)",
                )
            )
            if lab.contrast != "yes":
                lab.contrast = "yes"
                lab.review_reasons.append(
                    "contrast 'yes' rests only on a repeated protocol "
                    "(could also be a repeat for motion)"
                )
        repeats = [a for a, _, lab in group[1:] if not lab.pre_hint]
        if not repeats:
            continue
        later = ", ".join(a.series_number or "—" for a in repeats)
        lab0 = group[0][2]
        lab0.evidence.append(
            Evidence(
                "contrast",
                "pre (hint)",
                f"series {later} repeat this T1w protocol later in the study",
                "earliest of a repeated T1w protocol: likely the pre-contrast acquisition; "
                "not used as 'no'",
            )
        )


def _series_out(acc: _Acc, h: SeriesHeader, lab: SeriesLabel, uid: str) -> dict[str, Any]:
    return {
        "series_uid": uid,
        "series_number": acc.series_number,
        "series_description": h.description,
        "instances": acc.instances,
        "echo_times_ms": h.echo_times,
        "weighting": lab.weighting,
        "weighting_detail": lab.weighting_detail,
        "contrast": lab.contrast,
        "derived": lab.derived,
        "needs_review": lab.needs_review,
        "review_reasons": lab.review_reasons,
        "evidence": [e.as_dict() for e in lab.evidence],
        "label_source": LABEL_SOURCE,
        # Filled by a later image-based classifier; null until then.
        "image_weighting": None,
        "image_contrast": None,
        "agreement": None,
    }


def classify_series_detail(root_dir: Path, include_phi: bool = False) -> dict[str, Any]:
    """Every MR series under ``root_dir`` with its labels and evidence (Python API).

    The full result behind the ``classify_series`` tool, for other stacks that build on
    the header labels: ``summary`` and ``patients`` (Patient → Study → Series), each
    series with ``evidence``, ``review_reasons`` and the reserved image fields. Patient
    IDs are pseudonymised (``PATIENT_001`` …) unless ``include_phi`` is True.
    """
    root = Path(root_dir)
    if not root.is_dir():
        raise ValueError(f"root_dir does not exist or is not a directory: {root_dir}")

    accs, skipped = _scan(root)
    mr = {uid: a for uid, a in accs.items() if a.modality == "MR"}
    non_mr = len(accs) - len(mr)

    labelled: dict[str, tuple[_Acc, SeriesHeader, SeriesLabel]] = {}
    for uid, acc in mr.items():
        h = _header_from(acc.first)
        h.image_types = [list(t) for t in acc.image_types]
        h.b_values = sorted(acc.b_values)
        h.b_value_tag = acc.b_tag
        h.instances = acc.instances
        h.positions = len(acc.positions)
        h.echo_times = sorted(acc.echo_times)
        h.echo_numbers = sorted(acc.echo_numbers)
        labelled[uid] = (acc, h, label_series(h))

    studies: dict[str, list[tuple[_Acc, SeriesHeader, SeriesLabel]]] = {}
    for m in labelled.values():
        studies.setdefault(m[0].study_key, []).append(m)
    for members in studies.values():
        _study_pass(members)
    for _, _, lab in labelled.values():
        finish(lab)

    weighting_counts: dict[str, int] = {}
    contrast_yes = review = derived = 0
    for _, _, lab in labelled.values():
        key = (
            lab.weighting if lab.weighting != "other" else f"other ({lab.weighting_detail or '?'})"
        )
        weighting_counts[key] = weighting_counts.get(key, 0) + 1
        contrast_yes += lab.contrast == "yes"
        review += lab.needs_review
        derived += lab.derived

    patients: list[dict[str, Any]] = []
    by_patient: dict[str, dict[str, list[tuple[str, _Acc, SeriesHeader, SeriesLabel]]]] = {}
    for uid, (acc, h, lab) in labelled.items():
        by_patient.setdefault(acc.patient_id, {}).setdefault(acc.study_key, []).append(
            (uid, acc, h, lab)
        )
    for idx, (pid, pstudies) in enumerate(sorted(by_patient.items()), start=1):
        entry: dict[str, Any] = {"patient_id": pid if include_phi else f"PATIENT_{idx:03d}"}
        if include_phi:
            entry["patient_name"] = str(next(iter(pstudies.values()))[0][1].patient_name)
        study_list: list[dict[str, Any]] = []
        for _key, items in sorted(pstudies.items(), key=lambda kv: kv[0]):
            items.sort(key=lambda it: _series_number_key(it[1]))
            study_list.append(
                {
                    "study_date": items[0][1].study_date,
                    "study_uids": sorted({it[1].study_uid for it in items}),
                    "series": [_series_out(acc, h, lab, uid) for uid, acc, h, lab in items],
                }
            )
        entry["studies"] = study_list
        patients.append(entry)

    n_series = len(labelled)
    return {
        "summary": {
            "mr_series": n_series,
            "non_mr_series_skipped": non_mr,
            "skipped_files": skipped,
            "weighting_counts": dict(
                sorted(weighting_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            ),
            "contrast_yes": contrast_yes,
            "contrast_unknown": n_series - contrast_yes,
            "needs_review": review,
            "derived": derived,
            "label_source": LABEL_SOURCE,
        },
        "patients": patients,
    }


_CSV_COLUMNS: tuple[str, ...] = (
    "patient_id",
    "study_date",
    "series_number",
    "series_description",
    "weighting",
    "weighting_detail",
    "contrast",
    "derived",
    "needs_review",
    "review_reasons",
    "echo_times_ms",
    "instances",
    "evidence",
    "series_uid",
)
# Inline per-series fields; evidence and the reserved image fields stay in the file.
_INLINE_FIELDS = (
    "series_uid",
    "series_number",
    "series_description",
    "instances",
    "echo_times_ms",
    "weighting",
    "weighting_detail",
    "contrast",
    "derived",
    "needs_review",
    "review_reasons",
)


def _evidence_text(evidence: list[dict[str, str]]) -> str:
    return " | ".join(f"{e['label']}={e['points_to']}: {e['from']} ({e['rule']})" for e in evidence)


def _details_paths(root: Path) -> list[Path]:
    """Where the details CSV may go, in order; each a place the agent can read."""
    key = hashlib.sha1(str(root.resolve()).encode()).hexdigest()[:8]
    paths = [root / MEDMCP_DIR / _DETAILS_NAME]
    workspace = workspace_root()
    if workspace is not None:
        paths.append(_outputs.results_root(workspace) / "dicom" / f"classify_series-{key}.csv")
    elif not in_container():
        # Development install without a workspace: the temp folder is on the same machine.
        paths.append(Path(tempfile.gettempdir()) / "medmcp-dicom" / f"classify_series-{key}.csv")
    return paths


def _write_details(root: Path, patients: list[dict[str, Any]]) -> Path | None:
    """One CSV row per series, at the first writable place; None when none is writable."""
    rows: list[dict[str, Any]] = []
    for p in patients:
        for st in p["studies"]:
            for s in st["series"]:
                rows.append(
                    {
                        "patient_id": p["patient_id"],
                        "study_date": st["study_date"],
                        **{k: s[k] for k in _CSV_COLUMNS if k in s},
                        "review_reasons": "; ".join(s["review_reasons"]),
                        "echo_times_ms": " ".join(f"{t:g}" for t in s["echo_times_ms"]),
                        "evidence": _evidence_text(s["evidence"]),
                    }
                )
    for path in _details_paths(root):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(_CSV_COLUMNS))
                writer.writeheader()
                writer.writerows(rows)
            return path
        except OSError:
            continue
    return None


def classify_series(
    root_dir: Path,
    include_phi: bool = False,
    summary_only: bool = False,
) -> dict[str, Any]:
    """Label every MRI series under a folder by weighting and contrast, from DICOM headers only.

    Call this when the user asks which MRI sequences a dataset contains, or to check
    sequence or contrast labels before selecting or converting series (e.g. before a BIDS
    build or a model that needs T1/T1+contrast/T2/FLAIR).

    Reads headers only (no pixel data). Labels per MR series:

    - ``weighting``: T1w, T2w, FLAIR, PD, DWI, ADC, SWI, other (see ``weighting_detail``:
      localizer, STIR, T2*w, multi-echo GRE, QSM map, field map, perfusion, angiography,
      ...) or unknown. SWI and multi-echo GRE details say ``phase`` / ``magnitude`` /
      ``minIP`` when ImageType tells. ``echo_times_ms`` lists the distinct echo times.
      Read from AcquisitionContrast, ScanningSequence, TR/TE/TI/flip angle, b-values and
      ImageType (dcm2niix's rules), with the description as cross-check or last resort.
    - ``contrast``: ``yes`` or ``unknown``, never ``no``. An empty ContrastBolusAgent
      proves nothing: de-identification blanks it and many scanners never fill it.
      ``yes`` needs positive evidence: a filled contrast/bolus attribute, a description
      keyword (post, +C, Gd, KM, ...) or the same T1w protocol repeated later in the study.
    - ``derived``: not an original acquisition (ImageType DERIVED/ADC/TRACE/SUB/MIP, localizer).
    - ``needs_review`` with ``review_reasons``.

    The result stays small: ``needs_review_series`` lists only the series to confirm
    (patient, series number and UID, description, weighting and detail, contrast, echo
    times, reasons). Every series with its evidence (the header fields behind each label)
    is in the CSV at ``details_file``: ``<root_dir>/.medmcp/classify_series.csv``, else
    ``<workspace>/.medmcp/dicom/``; null when neither can be written. ``patients`` lists
    the series inline only for up to 60 series and without ``summary_only``.

    Args:
        root_dir: Root directory to scan recursively.
        include_phi: Use the real PatientID and PatientName. Only set True when the
            user explicitly asks for patient identifiers.
        summary_only: Leave ``patients`` empty; ``summary``, ``needs_review_series``
            and ``details_file`` are still returned.

    Returns:
        Dict with ``summary``, ``needs_review_series``, ``details_file``, ``patients`` and
        ``_render`` with display instructions for this result.
    """
    full = classify_series_detail(root_dir, include_phi=include_phi)
    patients: list[dict[str, Any]] = full["patients"]
    summary: dict[str, Any] = full["summary"]
    n_series = int(summary["mr_series"])
    details = _write_details(Path(root_dir), patients)

    review_rows = [
        {
            "patient_id": p["patient_id"],
            "study_date": st["study_date"],
            "series_number": s["series_number"],
            "series_uid": s["series_uid"],
            "series_description": s["series_description"],
            "weighting": s["weighting"],
            "weighting_detail": s["weighting_detail"],
            "contrast": s["contrast"],
            "echo_times_ms": s["echo_times_ms"],
            "reasons": s["review_reasons"],
        }
        for p in patients
        for st in p["studies"]
        for s in st["series"]
        if s["needs_review"]
    ]
    listed = review_rows[:_MAX_REVIEW_ROWS]

    inline = not summary_only and n_series <= _MAX_DETAIL_SERIES
    inline_patients: list[dict[str, Any]] = []
    if inline:
        for p in patients:
            inline_patients.append(
                {
                    **{k: v for k, v in p.items() if k != "studies"},
                    "studies": [
                        {
                            **{k: v for k, v in st.items() if k != "series"},
                            "series": [{k: s[k] for k in _INLINE_FIELDS} for s in st["series"]],
                        }
                        for st in p["studies"]
                    ],
                }
            )

    if inline:
        detail_rule = (
            "• Per study, one table: # | Description | Weighting | Contrast | Derived | Review.\n"
            "  Weighting: append weighting_detail in brackets when weighting is 'other'.\n"
            "  Review: '⚠ ' + the first review reason, or '—'.\n"
        )
    else:
        detail_rule = (
            f"• {n_series} MR series: render only the summary table and the review table; "
            "do NOT list series one by one (they are in details_file).\n"
        )
    more = len(review_rows) - len(listed)
    render = (
        "DISPLAY RULES — follow exactly:\n"
        f"• Title: **MRI series labels from DICOM headers** — `{root_dir}`\n"
        "• First line under the title: 'Labels come from the DICOM headers only; "
        "no image was looked at.'\n"
        "• Summary table: Weighting | Series (from summary.weighting_counts, as given), then rows\n"
        "  'Contrast: yes', 'Needs review', 'Derived', 'Non-MR series skipped'.\n"
        + detail_rule
        + "• Needs review: one table from needs_review_series: Patient | # | Description | "
        "Label (weighting, plus weighting_detail in brackets) | Contrast | Reason (all reasons, "
        "'; '-joined)"
        + (f"; then say '{more} more in details_file'" if more > 0 else "")
        + ". Omit the table when the list is empty.\n"
        "• Say once: contrast 'unknown' means the header holds no proof either way — "
        "it is NOT 'no contrast'. Pre/post status of a T1w series with 'unknown' contrast "
        "needs the images or the user.\n"
        + (
            f"• Last line: 'Every series with its evidence: `{details}`'.\n"
            if details
            else "• Last line: 'No per-series file was written: neither the data folder nor "
            "the workspace could be written to.'\n"
        )
        + "• Use '—' for missing values. Omit UIDs. "
        "Do not invent labels the result does not contain.\n"
        "NEXT ACTION: if any series needs review, ask the user to confirm or correct those "
        "labels before the series are used further. Within a workflow that already asks the "
        "user something (e.g. a BIDS conversion proposal), put them in that same question."
    )
    return {
        "summary": summary,
        "needs_review_series": listed,
        "details_file": str(details) if details else None,
        "patients": inline_patients,
        "_render": render,
    }
