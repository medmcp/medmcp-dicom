"""Header rules that label an MRI series: weighting, contrast, derived.

Pure functions over :class:`SeriesHeader` (no file access), so the rules can be tested
with synthetic headers. Every label carries its evidence; every evidence item names the
header field(s) it was read from.

Weighting follows the order of dcm2niix's ``MRWeightingGuess`` (BSD-3-Clause,
github.com/rordenlab/dcm2niix, ``console/nii_dicom_batch.cpp``): the standard
AcquisitionContrast (0008,9209) first, then sequence physics: spin echo by TE/TR,
gradient echo by an Ernst-angle test scaled with field strength. Inversion recovery,
diffusion, perfusion, SWI and derived maps are recognised before that from
ScanningSequence, TI, b-values and ImageType. A gradient echo with three or more echo
times is a multi-echo GRE (the source of QSM and R2* maps), not a T1/PD/T2* series, and
a reconstructed susceptibility map (QSM) is recognised from ImageType or, when the map was
made outside the scanner, from its description.

Contrast is ``"yes"`` or ``"unknown"``, never ``"no"``: an empty ContrastBolusAgent
is what de-identification and most scanners leave behind, so it proves nothing.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Literal

Weighting = Literal["T1w", "T2w", "FLAIR", "PD", "DWI", "ADC", "SWI", "other", "unknown"]
Contrast = Literal["yes", "unknown"]

LABEL_SOURCE = "dicom_header"

# Ernst-angle / T2* constants from dcm2niix MRWeightingGuess.
_T2_TE_MS = 45.0  # spin echo: TE >= 45 ms is T2-weighted
_T1_TR_MS = 1000.0  # spin echo: short TE and TR <= 1 s is T1-weighted
_FLAIR_TI_MS = 1400.0  # inversion recovery: TI above this nulls fluid (FLAIR)
_STIR_TI_MS = 300.0  # inversion recovery: TI below this nulls fat (STIR)
_MIN_INVERSION_TI_MS = 50.0  # GRE "TI" below this is a fat-sat/prep delay, not an inversion
_SPOILED_GRE_TR_MS = 50.0  # 3D spoiled GRE (VIBE/SPGR/FLASH) range for the borderline rule
_BSSFP_NAMES = ("ci3d", "tfi", "trufi", "fiesta", "ssfp", "bffe")
_BSSFP_WORDS = ("ciss", "fiesta", "truefisp", "trufi", "bffe", "b-ffe", "b_ffe", "bssfp")

_MIN_MULTI_ECHO = 3  # two echoes are a field map or a PD/T2 pair, not a multi-echo GRE
MULTI_ECHO_GRE = "multi-echo GRE"
QSM_MAP = "QSM map"
FIELD_MAP = "field map"
_QSM_IMAGE_TYPES = frozenset({"QSM", "CHI", "CHIMAP", "SUSCEPTIBILITY"})
_PHASE_IMAGE_TYPES = frozenset({"P", "PHASE", "P_FFE", "PHASE MAP", "PHA"})
_MAGNITUDE_IMAGE_TYPES = frozenset({"M", "M_FFE", "MAGNITUDE", "MAG"})

_NONE_LIKE = frozenset({"", "NONE", "NO", "N/A", "NA", "-", "0", "NIL", "NOT USED", "NO CONTRAST"})


@dataclass
class SeriesHeader:
    """The header fields the rules read, for one series (from its instances)."""

    description: str = ""
    protocol: str = ""
    scanning_sequence: list[str] = field(default_factory=lambda: [])
    sequence_variant: list[str] = field(default_factory=lambda: [])
    scan_options: list[str] = field(default_factory=lambda: [])
    sequence_name: str = ""
    acquisition_type: str = ""  # MRAcquisitionType: 2D / 3D
    tr_ms: float | None = None
    te_ms: float | None = None
    ti_ms: float | None = None
    flip_deg: float | None = None
    field_t: float | None = None
    field_from: str = ""  # which tag gave field_t
    acquisition_contrast: str = ""  # (0008,9209), enhanced MR only
    image_types: list[list[str]] = field(default_factory=lambda: [])  # distinct ImageType values
    b_values: list[float] = field(default_factory=lambda: [])  # distinct, from any b-value tag
    b_value_tag: str = ""
    echo_times: list[float] = field(default_factory=lambda: [])  # distinct TEs (ms)
    echo_numbers: list[int] = field(default_factory=lambda: [])  # distinct EchoNumbers
    instances: int = 0
    positions: int = 0  # distinct slice positions
    temporal_positions: int = 0  # NumberOfTemporalPositions
    contrast_tags: dict[str, str] = field(default_factory=lambda: {})  # keyword -> value


@dataclass
class Evidence:
    """One piece of evidence: which label it supports and which header fields say so."""

    label: Literal["weighting", "contrast", "derived"]
    points_to: str
    fields: str
    rule: str

    def as_dict(self) -> dict[str, str]:
        """JSON-ready form; ``source`` is always the DICOM header."""
        return {
            "label": self.label,
            "points_to": self.points_to,
            "from": self.fields,
            "rule": self.rule,
            "source": LABEL_SOURCE,
        }


@dataclass
class SeriesLabel:
    """Result of the header rules for one series."""

    weighting: Weighting = "unknown"
    weighting_detail: str | None = None
    contrast: Contrast = "unknown"
    derived: bool = False
    review_reasons: list[str] = field(default_factory=lambda: [])
    evidence: list[Evidence] = field(default_factory=lambda: [])
    # Internal: the description says "pre" (the study pass must not call it post-contrast),
    # and the GRE flip angle sat in the grey zone between PD and T1 (description may decide).
    pre_hint: bool = False
    borderline_gre: bool = False

    @property
    def needs_review(self) -> bool:
        """True when any rule left the label unknown or found conflicting evidence."""
        return bool(self.review_reasons)


# ----------------------------------------------------------------------------- text


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9+*]+", text.lower()) if t}


def _all_image_type_tokens(h: SeriesHeader) -> set[str]:
    return {t.strip().upper() for it in h.image_types for t in it if t.strip()}


def _fmt(v: float | None, unit: str) -> str:
    if v is None:
        return "—"
    return f"{v:g} {unit}"


def description_weighting(text: str) -> tuple[str, str] | None:
    """(weighting, detail) suggested by free text (SeriesDescription/ProtocolName), or None."""
    t = text.lower()
    tok = _tokens(text)
    if (
        tok & {"scout", "localizer", "localiser", "survey", "loc", "3plane", "aahead"}
        or "scout" in t
    ):
        return "other", "localizer"
    dark_fluid = "dark-fluid" in t or "dark_fluid" in t or "darkfluid" in t or "dark fluid" in t
    if "t1" in t and ("flair" in t or dark_fluid):
        return "T1w", "T1 FLAIR"
    if "flair" in t or "tirm" in t or dark_fluid:
        return "FLAIR", ""
    if "adc" in tok or "apparent" in t:
        return "ADC", ""
    if tok & {"dwi", "diff", "dti", "trace", "diffusion"} or "diff" in t or "dwi" in t:
        return "DWI", ""
    if _field_map_words(text):
        return "other", FIELD_MAP
    if _qsm_words(text):
        return "other", QSM_MAP
    if tok & {"swi", "swan", "swip", "venobold"} or "swi" in t or "swan" in t:
        return "SWI", ""
    if _multi_echo_words(text):
        return "other", MULTI_ECHO_GRE
    if tok & {"perf", "perfusion", "dsc", "dce", "bolus"} or "perf" in t:
        return "other", "perfusion"
    if tok & {"tof", "mra", "angio"}:
        return "other", "angiography"
    if "stir" in tok:
        return "other", "STIR"
    if "t2*" in t or tok & {"t2star", "gre", "hemo", "t2s"}:
        return "other", "T2*w"
    if (
        tok & {"t1", "t1w", "mprage", "spgr", "bravo", "tfl", "vibe", "fspgr", "tfe"}
        or "t1" in t
        or "mprage" in t
    ):
        return "T1w", ""
    if tok & {"t2", "t2w", "frfse", "space", "cube"} or "t2" in t:
        return "T2w", ""
    if tok & {"pd", "pdw", "proton"}:
        return "PD", ""
    return None


def _qsm_words(text: str) -> bool:
    """Free text names a susceptibility map (QSM, chi map)."""
    t = text.lower()
    tok = _tokens(text)
    return bool(tok & {"qsm", "chimap", "chi", "qsmap"}) or "susceptibility map" in t or "qsm" in t


def _field_map_words(text: str) -> bool:
    """Free text names a B0 field map (gre_field_mapping, fieldmap, fmap, B0 map)."""
    t = text.lower()
    tok = _tokens(text)
    return (
        bool(tok & {"fieldmap", "fieldmapping", "fmap", "b0map"})
        or "field map" in t
        or "field_map" in t
        or "field-map" in t
        or ("b0" in tok and bool(tok & {"map", "mapping"}))
    )


def _multi_echo_words(text: str) -> bool:
    """Free text names a multi-echo gradient echo (ME-GRE, mGRE, mFFE, MEGRE)."""
    t = text.lower()
    tok = _tokens(text)
    if tok & {"megre", "mgre", "mffe", "memgre", "megre3d"}:
        return True
    multi = bool(tok & {"me", "multiecho"}) or "multi-echo" in t or "multi echo" in t
    return multi and bool(tok & {"gre", "ffe", "fl3d", "flash", "gradient"} or "gre" in t)


_POST_TOKENS = frozenset(
    {"post", "+c", "c+", "gd", "gad", "gado", "gadolinium", "km", "ce", "contrast", "kontrast",
     "enhanced", "postcontrast", "postgad", "postgd", "bolus", "mdc"}
)  # fmt: skip
_PRE_TOKENS = frozenset(
    {"pre", "nativ", "native", "noncontrast", "precontrast", "w/o", "without", "plain"}
)


_NEGATED_AGENT = (
    r"\b(?:pre|w/o|without|non|ohne|no)[\s_\-]*"
    r"(?:contrast|kontrast|gad\w*|gd|km|c|ce|mdc)(?![a-z0-9])"
)


def description_contrast(text: str) -> tuple[list[str], list[str]]:
    """Tokens in free text that suggest post-contrast / pre-contrast."""
    low = text.lower()
    # "pre gad", "pre-contrast", "w/o contrast", "non contrast", "ohne KM": the agent word is
    # negated, so it must not count as a post-contrast keyword.
    negated = re.findall(_NEGATED_AGENT, low)
    low = re.sub(_NEGATED_AGENT, " ", low)
    tok = _tokens(low)
    post = sorted(tok & {p.lower() for p in _POST_TOKENS})
    # glued forms: "+gd", "post_gad", "t1+c", "postkm"
    for pat, name in (
        (r"\+ ?c\b", "+C"),
        (r"\+ ?gd", "+GD"),
        (r"post(?!er)", "post"),
        (r"gado", "gado"),
    ):
        if re.search(pat, low) and name.lower() not in post:
            post.append(name)
    pre = sorted((tok & _PRE_TOKENS) | ({"pre"} if negated else set()))
    return post, pre


# ----------------------------------------------------------------------------- weighting


def _seq_str(h: SeriesHeader) -> str:
    return "\\".join(h.scanning_sequence) or "—"


def _is_variable_flip(h: SeriesHeader) -> bool:
    name = h.sequence_name.lower()
    return h.acquisition_type.upper() == "3D" and (
        any(k in name for k in ("spc", "space", "cube", "vista", "vfl", "tse3d"))
        or ("SE" in h.scanning_sequence and "GR" not in h.scanning_sequence)
    )


def n_echoes(h: SeriesHeader) -> int:
    """Number of echoes in the series: distinct echo times, or the highest EchoNumber."""
    return max(len(h.echo_times), max(h.echo_numbers, default=0))


def image_part(h: SeriesHeader) -> str:
    """'magnitude', 'phase', 'magnitude+phase' from ImageType (description as fallback)."""
    it = _all_image_type_tokens(h)
    phase = bool(it & _PHASE_IMAGE_TYPES)
    mag = bool(it & _MAGNITUDE_IMAGE_TYPES)
    if not (phase or mag):
        tok = _tokens(f"{h.description} {h.protocol}")
        phase = bool(tok & {"pha", "phase", "ph", "phs"})
        mag = bool(tok & {"mag", "magnitude"}) and not phase
    if phase and mag:
        return "magnitude+phase"
    return "phase" if phase else "magnitude" if mag else ""


def _field_strength(h: SeriesHeader) -> float | None:
    if h.field_t is None or h.field_t <= 0:
        return None
    return h.field_t


def _physics_weighting(h: SeriesHeader, label: SeriesLabel) -> None:
    """Fill label.weighting from acquisition physics (dcm2niix-style rules)."""
    ss = {s.upper() for s in h.scanning_sequence}
    te, tr, ti, fa = h.te_ms, h.tr_ms, h.ti_ms, h.flip_deg
    is_se = "SE" in ss and "GR" not in ss
    is_gr = "GR" in ss
    is_ir = "IR" in ss or (ti is not None and ti > 0)
    if is_ir and is_gr and ti is not None and 0 < ti < _MIN_INVERSION_TI_MS:
        # GE/Siemens store the fat-saturation / preparation delay of spoiled GRE (SPGR, DCE,
        # VIBE) as a few-ms TI; no inversion nulls tissue that early, so it is not STIR.
        is_ir = False
        ti = None
    is_epi = (
        "EP" in ss or "epi" in h.sequence_name.lower() or h.sequence_name.lower().startswith("*ep")
    )
    dynamic = h.temporal_positions > 5 or (h.positions > 0 and h.instances >= 5 * h.positions)

    def add(points_to: str, fields: str, rule: str) -> None:
        label.evidence.append(Evidence("weighting", points_to, fields, rule))

    # Diffusion: any b-value above 50 s/mm2, or a Siemens diffusion sequence name.
    big_b = [b for b in h.b_values if b > 50]
    if big_b or re.match(r"^\*?(ep|re)_b\d", h.sequence_name.lower()):
        label.weighting = "DWI"
        b_txt = ", ".join(f"{b:g}" for b in sorted(h.b_values)) or "—"
        add(
            "DWI",
            f"{h.b_value_tag or 'SequenceName'}: b = {b_txt}; "
            f"SequenceName={h.sequence_name or '—'}",
            "diffusion b-values present",
        )
        return

    # Dynamic EPI without b-values: DSC perfusion (or BOLD fMRI).
    if is_epi and dynamic and not h.b_values:
        label.weighting = "other"
        label.weighting_detail = "dynamic T2*-weighted EPI (DSC perfusion or BOLD)"
        add(
            "other",
            f"ScanningSequence={_seq_str(h)}; {h.instances} images over {h.positions} positions"
            f" (NumberOfTemporalPositions={h.temporal_positions or '—'}); TE={_fmt(te, 'ms')}",
            "repeated EPI volumes without diffusion weighting",
        )
        return

    if is_ir and ti is not None and ti > 0:
        f = (
            f"ScanningSequence={_seq_str(h)}; TI={_fmt(ti, 'ms')}; "
            f"TE={_fmt(te, 'ms')}; TR={_fmt(tr, 'ms')}"
        )
        if ti >= _FLAIR_TI_MS:
            if te is not None and te >= 40:
                label.weighting = "FLAIR"
                add(
                    "FLAIR",
                    f,
                    f"inversion recovery, TI >= {_FLAIR_TI_MS:g} ms nulls fluid, long TE",
                )
            elif te is not None and is_se:
                label.weighting = "T1w"
                label.weighting_detail = "T1 FLAIR"
                add(
                    "T1w",
                    f,
                    f"inversion recovery, TI >= {_FLAIR_TI_MS:g} ms nulls fluid, short TE "
                    "(T1-weighted dark-fluid)",
                )
            else:
                label.weighting = "unknown"
                add("unknown", f, "long-TI inversion recovery with short TE fits no standard class")
            return
        if ti <= _STIR_TI_MS:
            label.weighting = "other"
            label.weighting_detail = "STIR"
            add("other", f, f"inversion recovery, TI <= {_STIR_TI_MS:g} ms nulls fat (STIR)")
            return
        if te is not None and te < 40:
            label.weighting = "T1w"
            add(
                "T1w",
                f,
                "inversion-prepared, intermediate TI, short TE (MPRAGE / IR-SPGR / T1-FLAIR type)",
            )
            return
        label.weighting = "unknown"
        add(
            "unknown",
            f,
            "inversion recovery with intermediate TI and long TE fits no standard class",
        )
        return

    bssfp = _bssfp_hint(h)
    if bssfp:
        label.weighting = "T2w"
        label.weighting_detail = "bSSFP (CISS / FIESTA / TrueFISP / bFFE)"
        add(
            "T2w (bSSFP)",
            f"ScanningSequence={_seq_str(h)}; TE={_fmt(te, 'ms')}; TR={_fmt(tr, 'ms')}; "
            f"FlipAngle={_fmt(fa, 'deg')}; {bssfp}",
            "balanced steady-state free precession: T2/T1 contrast, read as T2-weighted "
            "(not a structural T1 despite short TR/TE)",
        )
        return

    if te is None or te <= 0:
        label.weighting = "unknown"
        add("unknown", f"EchoTime={_fmt(te, 'ms')}", "no echo time: physics rules cannot run")
        return

    if is_se or (_is_variable_flip(h) and not is_gr):
        f = f"ScanningSequence={_seq_str(h)}; TE={_fmt(te, 'ms')}; TR={_fmt(tr, 'ms')}"
        if is_epi:  # SE-EPI without b-values: b0-only DWI, SE perfusion, ...
            label.weighting = "unknown"
            add("unknown", f, "spin-echo EPI without diffusion b-values")
            return
        if te >= _T2_TE_MS:
            label.weighting = "T2w"
            add("T2w", f, f"spin echo, TE >= {_T2_TE_MS:g} ms (dcm2niix MRWeightingGuess)")
        elif tr is not None and tr <= _T1_TR_MS:
            label.weighting = "T1w"
            add(
                "T1w", f, f"spin echo, short TE, TR <= {_T1_TR_MS:g} ms (dcm2niix MRWeightingGuess)"
            )
        elif tr is not None:
            label.weighting = "PD"
            add("PD", f, "spin echo, short TE, long TR (dcm2niix MRWeightingGuess)")
        else:
            label.weighting = "unknown"
            add("unknown", f, "spin echo with short TE but no TR")
        return

    if is_gr:
        b0 = _field_strength(h)
        f = (
            f"ScanningSequence={_seq_str(h)}; TE={_fmt(te, 'ms')}; TR={_fmt(tr, 'ms')}; "
            f"FlipAngle={_fmt(fa, 'deg')}; field={_fmt(b0, 'T')}{h.field_from}"
        )
        if tr is None or b0 is None or fa is None or fa <= 0 or tr <= 0:
            label.weighting = "unknown"
            add("unknown", f, "gradient echo without TR, flip angle or field strength")
            return
        t2star_ms = 50.0 / b0
        if te >= 0.5 * t2star_ms:
            sw = _swi_hint(h)
            if sw:
                label.weighting = "SWI"
                add("SWI", f"{f}; {sw}", "long-TE gradient echo marked as susceptibility-weighted")
            else:
                label.weighting = "other"
                label.weighting_detail = "T2*w"
                add(
                    "other",
                    f,
                    f"gradient echo, TE >= 0.5 x T2* ({0.5 * t2star_ms:.1f} ms at {b0:g} T)",
                )
            return
        t1_s = 0.8 * b0**0.38
        ernst = math.degrees(math.acos(math.exp(-(tr / 1000.0) / t1_s)))
        if fa >= 1.3 * ernst:
            label.weighting = "T1w"
            add(
                "T1w",
                f,
                f"gradient echo, flip >= 1.3 x Ernst angle ({ernst:.1f} deg) "
                "(dcm2niix MRWeightingGuess)",
            )
        else:
            label.weighting = "PD"
            label.borderline_gre = tr < _SPOILED_GRE_TR_MS and fa >= 0.8 * ernst
            add(
                "PD",
                f,
                f"gradient echo, flip < 1.3 x Ernst angle ({ernst:.1f} deg) "
                "(dcm2niix MRWeightingGuess)"
                + (
                    "; flip close to the Ernst angle, borderline T1/PD"
                    if label.borderline_gre
                    else ""
                ),
            )
        return

    label.weighting = "unknown"
    add("unknown", f"ScanningSequence={_seq_str(h)}", "sequence type not recognised")


def _bssfp_hint(h: SeriesHeader) -> str:
    """Why the series is balanced SSFP (CISS/FIESTA/TrueFISP/bFFE), or '' if it is not."""
    name = h.sequence_name.lower()
    if any(k in name for k in _BSSFP_NAMES):
        return f"SequenceName={h.sequence_name}"
    text = f"{h.description} {h.protocol}".lower()
    hits = [w for w in _BSSFP_WORDS if w in text]
    if "drive" in _tokens(text):
        hits.append("drive")
    if hits:
        return f"SeriesDescription/ProtocolName contains {', '.join(hits)}"
    te, tr, fa = h.te_ms, h.tr_ms, h.flip_deg
    if (
        "GR" in h.scanning_sequence
        and te is not None
        and tr is not None
        and fa is not None
        and 0 < tr < 15
        and fa >= 40
        and 0.35 <= te / tr <= 0.65
    ):
        return f"TE/TR={te / tr:.2f} with flip {fa:g} deg (balanced: TE about TR/2, high flip)"
    return ""


def _swi_hint(h: SeriesHeader) -> str:
    it = _all_image_type_tokens(h)
    if it & {"SWI", "MNIP", "MINIP"}:
        return f"ImageType contains {'/'.join(sorted(it & {'SWI', 'MNIP', 'MINIP'}))}"
    if "swi" in h.sequence_name.lower():
        return f"SequenceName={h.sequence_name}"
    return ""


_AC_MAP: dict[str, tuple[Weighting, str | None]] = {
    "T1": ("T1w", None),
    "T2": ("T2w", None),
    "PROTON_DENSITY": ("PD", None),
    "FLUID_ATTENUATED": ("FLAIR", None),
    "DIFFUSION": ("DWI", None),
    "T2_STAR": ("other", "T2*w"),
    "STIR": ("other", "STIR"),
    "PERFUSION": ("other", "perfusion"),
    "FLOW_ENCODED": ("other", "angiography / flow"),
    "TOF": ("other", "angiography (TOF)"),
}


def _derived_and_maps(h: SeriesHeader, label: SeriesLabel) -> bool:
    """Set derived flag; return True when ImageType alone decides the weighting."""
    it = _all_image_type_tokens(h)
    reasons: list[str] = []
    if "DERIVED" in it:
        reasons.append("DERIVED")
    for tok in (
        "ADC",
        "EADC",
        "TRACEW",
        "TRACE",
        "FA",
        "SUB",
        "SUBTRACTION",
        "SUBTRACT",
        "MIP",
        "MNIP",
        "MINIP",
        "MPR",
        "PROJECTION IMAGE",
        "REFORMATTED",
        "LOCALIZER",
        "MOCO",
        "SECONDARY",
    ):
        if tok in it:
            reasons.append(tok)
    desc_tok = _tokens(h.description)
    for tok, name in (
        ("mip", "MIP"), ("mnip", "MNIP"), ("sub", "SUB"), ("subtraction", "SUBTRACTION"),
        ("mpr", "MPR"), ("reformat", "REFORMATTED"),
    ):  # fmt: skip
        if tok in desc_tok and name not in reasons:
            reasons.append(f"{name} (description)")
    loc = description_weighting(h.description or h.protocol)
    is_localizer = "LOCALIZER" in it or (loc is not None and loc[1] == "localizer")
    if is_localizer and "LOCALIZER" not in reasons:
        reasons.append("localizer (description)")
    it_txt = "\\".join(h.image_types[0]) if h.image_types else "—"
    if reasons:
        label.derived = True
        label.evidence.append(
            Evidence(
                "derived",
                "derived",
                f"ImageType={it_txt}; SeriesDescription={h.description or '—'}",
                "not an original acquisition: " + ", ".join(reasons),
            )
        )

    def decide(w: Weighting, detail: str | None, rule: str) -> bool:
        label.weighting = w
        label.weighting_detail = detail
        label.evidence.append(
            Evidence(
                "weighting", w if detail is None else f"{w} ({detail})", f"ImageType={it_txt}", rule
            )
        )
        return True

    if is_localizer:
        return decide("other", "localizer", "localizer / scout series")
    if "ADC" in it:
        return decide("ADC", None, "ImageType marks an ADC map")
    if "EADC" in it:
        return decide("other", "exponential ADC map", "ImageType marks an eADC map")
    if "FA" in it or "TENSOR" in it:
        return decide("other", "diffusion tensor map", "ImageType marks an FA/tensor map")
    if it & {"TRACEW", "TRACE"}:
        return decide("DWI", None, "ImageType marks a diffusion trace image")
    if it & _QSM_IMAGE_TYPES:
        return decide("other", QSM_MAP, "ImageType marks a susceptibility (QSM) map")
    if "DERIVED" in it and _qsm_words(f"{h.description} {h.protocol}"):
        return decide(
            "other", QSM_MAP, "derived series whose description names a susceptibility (QSM) map"
        )
    if it & {"MNIP", "MINIP"}:
        return decide("SWI", "minIP", "ImageType marks a minimum-intensity projection (SWI)")
    if "SWI" in it:
        return decide("SWI", None, "ImageType marks SWI")
    if it & {"TTP", "RCBV", "RCBF", "CBF", "CBV", "MTT", "RELCBF", "RELCBV", "TMAX"}:
        return decide("other", "perfusion map", "ImageType marks a perfusion parameter map")
    return False


def _weighting(h: SeriesHeader, label: SeriesLabel) -> None:
    if not _derived_and_maps(h, label):
        ac = h.acquisition_contrast.upper().strip()
        if ac in _AC_MAP:
            w, detail = _AC_MAP[ac]
            label.weighting, label.weighting_detail = w, detail
            label.evidence.append(
                Evidence(
                    "weighting",
                    w,
                    f"AcquisitionContrast={ac}",
                    "standard (0008,9209) value, trusted first as in dcm2niix",
                )
            )
        else:
            _physics_weighting(h, label)
        _multi_echo(h, label)
    if label.weighting == "T1w" and (
        any(k in h.sequence_name.lower() for k in ("tof", "fl3d1r_t"))
        or "tof" in _tokens(h.description)
    ):
        label.weighting, label.weighting_detail = "other", "angiography (TOF)"
        label.evidence.append(
            Evidence(
                "weighting",
                "other (angiography)",
                f"SequenceName={h.sequence_name or '—'}; SeriesDescription={h.description}",
                "time-of-flight angiography: T1-weighted GRE, but not a structural T1",
            )
        )

    # Free text: fallback when physics gives nothing, and a cross-check otherwise.
    text = " ".join(x for x in (h.description, h.protocol) if x)
    desc = description_weighting(text) if text else None
    _description_check(h, label, text, desc)
    _add_part(h, label)


def _multi_echo(h: SeriesHeader, label: SeriesLabel) -> None:
    """Three or more echo times in one gradient-echo series: a multi-echo GRE."""
    n = n_echoes(h)
    ss = {s.upper() for s in h.scanning_sequence}
    gre = "GR" in ss or h.acquisition_contrast.upper().strip() == "T2_STAR"
    if n < _MIN_MULTI_ECHO or not gre or "IR" in ss or "EP" in ss:
        return
    if label.weighting not in ("T1w", "PD", "other", "unknown", "SWI"):
        return
    if label.weighting == "other" and label.weighting_detail not in ("T2*w", None):
        return
    tes = ", ".join(f"{t:g}" for t in sorted(h.echo_times)) or "—"
    fields = f"ScanningSequence={_seq_str(h)}; {n} echoes; EchoTime={tes} ms"
    if label.weighting == "SWI":
        label.weighting_detail = "multi-echo"
        label.evidence.append(
            Evidence(
                "weighting", "SWI (multi-echo)", fields, "susceptibility-weighted, several echoes"
            )
        )
        return
    replaced = label.weighting if label.weighting != "other" else "T2*w"
    label.weighting, label.weighting_detail = "other", MULTI_ECHO_GRE
    label.borderline_gre = False
    label.evidence.append(
        Evidence(
            "weighting",
            f"other ({MULTI_ECHO_GRE})",
            fields,
            f"gradient echo with {n} echo times: multi-echo GRE (QSM / R2* source data); "
            f"the single-echo rules ({replaced}) do not apply",
        )
    )


def _add_part(h: SeriesHeader, label: SeriesLabel) -> None:
    """Say whether a GRE/SWI series holds magnitude or phase images."""
    if label.weighting == "SWI" and label.weighting_detail != "minIP":
        part = image_part(h)
        if part in ("phase", "magnitude+phase"):
            base = label.weighting_detail
            label.weighting_detail = f"{base}, {part}" if base else part
    elif label.weighting == "other" and label.weighting_detail == MULTI_ECHO_GRE:
        part = image_part(h)
        if part:
            label.weighting_detail = f"{MULTI_ECHO_GRE}, {part}"


def _description_check(
    h: SeriesHeader, label: SeriesLabel, text: str, desc: tuple[str, str] | None
) -> None:
    """Description as fallback (weighting unknown) and as cross-check (otherwise)."""
    if desc is None:
        if label.weighting == "unknown":
            label.review_reasons.append(
                "weighting unknown: acquisition tags and description say nothing usable"
            )
        return
    dw, ddetail = desc
    src = f"SeriesDescription/ProtocolName='{text}'"
    if ddetail == QSM_MAP and label.weighting_detail != QSM_MAP:
        if label.weighting_detail == MULTI_ECHO_GRE:
            label.evidence.append(
                Evidence(
                    "weighting",
                    f"other ({MULTI_ECHO_GRE})",
                    src,
                    "description names QSM; the series holds the multi-echo source images, "
                    "not a QSM map",
                )
            )
            return
        if "ORIGINAL" not in _all_image_type_tokens(h):
            before = label.weighting
            label.weighting, label.weighting_detail, label.derived = "other", QSM_MAP, True
            label.evidence.append(
                Evidence("weighting", f"other ({QSM_MAP})", src, "description names a QSM map")
            )
            label.review_reasons.append(
                "QSM map read from the description only"
                + (
                    f" (acquisition tags, likely copied from the source GRE, say {before})"
                    if before != "unknown"
                    else ""
                )
            )
            return
    if (
        ddetail == FIELD_MAP
        and label.weighting in ("T1w", "PD", "T2w", "other")
        and label.weighting_detail in (None, "T2*w", MULTI_ECHO_GRE)
    ):
        # A field map's magnitude/phase images pass the single-echo rules as T1w or PD
        # (short TE, long TR); the protocol name is what tells.
        before = label.weighting + (
            f" ({label.weighting_detail})" if label.weighting_detail else ""
        )
        label.weighting, label.weighting_detail = "other", FIELD_MAP
        label.evidence.append(
            Evidence(
                "weighting",
                f"other ({FIELD_MAP})",
                src,
                f"description names a B0 field map; the acquisition rules ({before}) do not apply",
            )
        )
        return
    if label.weighting == "unknown":
        label.weighting = dw  # type: ignore[assignment]
        label.weighting_detail = ddetail or None
        if dw == "other" and ddetail == "T2*w" and n_echoes(h) >= _MIN_MULTI_ECHO:
            # Sparse sidecars (EchoTime only): a T2*/GRE name with 3+ echo files.
            label.weighting_detail = MULTI_ECHO_GRE
        label.evidence.append(
            Evidence("weighting", dw, src, "description keywords only (acquisition tags undecided)")
        )
        label.review_reasons.append("weighting read from the free-text description only")
        return
    same = (
        dw == label.weighting
        or (label.weighting == "other" and dw == "other")
        or (label.weighting == "SWI" and dw == "other" and ddetail == "T2*w")
    )
    if label.weighting == "other" and label.weighting_detail == MULTI_ECHO_GRE and dw == "SWI":
        # Protocols named "swi" (ReproIn "swi-swi_acq-QSM", GE SWAN) that store every echo
        # separately are the GRE source images; the SWI image is computed from them.
        label.evidence.append(
            Evidence(
                "weighting",
                f"other ({MULTI_ECHO_GRE})",
                src,
                "description says SWI, but the series holds separate echoes: multi-echo GRE "
                "source images, not a computed SWI image",
            )
        )
        label.review_reasons.append(
            f"description says SWI, but the series holds {n_echoes(h)} separate echoes "
            "(multi-echo GRE); confirm which series is the SWI image"
        )
        return
    if label.weighting == "other" and label.weighting_detail == "T2*w" and dw == "SWI":
        label.weighting, label.weighting_detail = "SWI", None
        label.evidence.append(
            Evidence("weighting", "SWI", src, "T2*-weighted GRE described as SWI")
        )
        return
    if label.weighting == "DWI" and dw == "ADC":
        # Scanners copy the source b-values into the ADC map; ImageType is often stripped.
        label.weighting, label.weighting_detail, label.derived = "ADC", None, True
        label.evidence.append(
            Evidence("weighting", "ADC", src, "description names an ADC map of a diffusion series")
        )
        return
    if label.weighting == "SWI" and dw == "other" and ddetail == MULTI_ECHO_GRE:
        same = True
    if (
        dw == "SWI"
        and label.weighting in ("T1w", "PD")
        and "GR" in {x.upper() for x in h.scanning_sequence}
    ):
        # Philips SWIp and its minIP carry the first echo's TE (below the T2* rule), so the
        # single-echo GRE rules read T1/PD; nobody names a T1 series SWI.
        before = label.weighting
        it = _all_image_type_tokens(h)
        projection = bool(it & {"PROJECTION IMAGE", "MNIP", "MINIP"}) or "mip" in _tokens(text)
        label.weighting, label.weighting_detail = "SWI", "minIP" if projection else None
        label.evidence.append(
            Evidence(
                "weighting",
                "SWI",
                src,
                f"gradient echo described as SWI; the short-TE rule ({before}) is overridden",
            )
        )
        if not label.derived:
            label.review_reasons.append(
                f"SWI read from the description; acquisition tags alone say {before}"
            )
        return
    if label.weighting == "PD" and label.borderline_gre and dw == "T1w":
        label.weighting = "T1w"
        label.evidence.append(
            Evidence(
                "weighting",
                "T1w",
                src,
                "flip angle near the Ernst angle leaves T1/PD open; the description decides",
            )
        )
        return
    if label.weighting == "DWI" and dw == "DWI":
        same = True
    if same:
        label.evidence.append(Evidence("weighting", dw, src, "description agrees"))
    else:
        label.evidence.append(
            Evidence("weighting", dw, src, "description disagrees with the acquisition tags")
        )
        label.review_reasons.append(
            f"acquisition tags say {label.weighting}, description suggests {dw}"
            + (f" ({ddetail})" if ddetail else "")
        )


# ----------------------------------------------------------------------------- contrast


def _contrast(h: SeriesHeader, label: SeriesLabel) -> list[str]:
    """Positive-only contrast evidence. Returns 'pre' tokens seen (for the study pass)."""
    tag_hits: list[str] = []
    none_like: list[str] = []
    for kw, val in h.contrast_tags.items():
        v = val.strip()
        if v.upper() in _NONE_LIKE:
            if v:
                none_like.append(f"{kw}='{v}'")
            continue
        tag_hits.append(f"{kw}='{v}'")
    if tag_hits:
        label.contrast = "yes"
        label.evidence.append(
            Evidence("contrast", "yes", "; ".join(tag_hits), "contrast/bolus attribute filled in")
        )
    if none_like:
        label.evidence.append(
            Evidence(
                "contrast",
                "unknown",
                "; ".join(none_like),
                "placeholder value; scanners and anonymisers write it by default, "
                "so it does not prove 'no'",
            )
        )
    text = " ".join(x for x in (h.description, h.protocol) if x)
    post, pre = description_contrast(text) if text else ([], [])
    if post:
        label.contrast = "yes"
        label.evidence.append(
            Evidence(
                "contrast",
                "yes",
                f"SeriesDescription/ProtocolName='{text}'",
                f"post-contrast keyword(s): {', '.join(post)}",
            )
        )
    if pre:
        label.pre_hint = True
        label.evidence.append(
            Evidence(
                "contrast",
                "pre (hint)",
                f"SeriesDescription/ProtocolName='{text}'",
                f"pre-contrast keyword(s): {', '.join(pre)}; recorded, not used as 'no'",
            )
        )
        if label.contrast == "yes":
            label.review_reasons.append(
                "contrast evidence conflicts: 'yes' evidence but description says pre"
            )
    return pre


def label_series(h: SeriesHeader) -> SeriesLabel:
    """Weighting, contrast and derived flag for one series (study context comes later)."""
    label = SeriesLabel()
    _weighting(h, label)
    _contrast(h, label)
    return label


def protocol_signature(h: SeriesHeader) -> tuple[Any, ...]:
    """Acquisition parameters that a repeated (pre/post) protocol keeps identical."""

    def r(v: float | None) -> float | None:
        return None if v is None else round(v, 2)

    return (
        h.sequence_name,
        tuple(h.scanning_sequence),
        h.acquisition_type,
        r(h.tr_ms),
        r(h.te_ms),
        r(h.ti_ms),
        r(h.flip_deg),
    )


def finish(label: SeriesLabel) -> None:
    """Review rules that need the final weighting and contrast."""
    if label.weighting == "T1w" and label.contrast == "unknown":
        label.review_reasons.append(
            "T1w with no contrast evidence in the header: pre- or post-contrast is not known"
        )
