"""Deterministic scoring, experience interval merging, location resolution, and sorting."""

import datetime
import re
from typing import Any, Dict, List, Optional, Tuple

from .schemas import ExtractedRequirements

_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}

_US_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
    "delaware", "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa",
    "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan",
    "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york", "north carolina",
    "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island",
    "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west virginia", "wisconsin", "wyoming", "district of columbia",
}

TIER_PRIORITY = {
    "Highly Recommended": 0,
    "Recommended": 1,
    "Needs Review": 2,
    "Do Not Interview": 3,
}


def _parse_date_to_month_index(date_str: str, is_end: bool, ref_ym: Tuple[int, int]) -> Optional[int]:
    """Parse a date string into a linear month index (year * 12 + month)."""
    s = (date_str or "").strip().lower()
    if not s or s in {"unknown", "n/a", "na", "none", "undated", "not stated"}:
        return None
    if any(tok in s for tok in ("present", "current", "now", "ongoing", "to date", "till date")):
        return ref_ym[0] * 12 + ref_ym[1]

    m = re.match(r"^(\d{4})[-/](\d{1,2})$", s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if 1950 <= y <= ref_ym[0] + 1 and 1 <= mo <= 12:
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    m = re.match(r"^(\d{1,2})[-/](\d{4})$", s)
    if m:
        mo, y = int(m.group(1)), int(m.group(2))
        if 1950 <= y <= ref_ym[0] + 1 and 1 <= mo <= 12:
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    m = re.match(r"^(\d{1,2})[-/](\d{2})$", s)
    if m:
        mo, yy = int(m.group(1)), int(m.group(2))
        y = (2000 + yy) if yy <= (ref_ym[0] % 100) + 1 else (1900 + yy)
        if 1 <= mo <= 12:
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    m = re.match(r"^([a-z]+)\.?,?\s+(\d{4})$", s)
    if m and m.group(1) in _MONTH_MAP:
        mo, y = _MONTH_MAP[m.group(1)], int(m.group(2))
        if 1950 <= y <= ref_ym[0] + 1:
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    m = re.match(r"^([a-z]+)\.?,?\s+'?(\d{2})$", s)
    if m and m.group(1) in _MONTH_MAP:
        mo, yy = _MONTH_MAP[m.group(1)], int(m.group(2))
        y = (2000 + yy) if yy <= (ref_ym[0] % 100) + 1 else (1900 + yy)
        return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    m = re.match(r"^(\d{4})$", s)
    if m:
        y = int(m.group(1))
        if 1950 <= y <= ref_ym[0] + 1:
            mo = 12 if is_end else 1
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    return None


def compute_years_of_experience(employment_history: List[Dict[str, Any]]) -> float:
    """Compute total verified years of relevant experience by merging overlapping date intervals."""
    now = datetime.date.today()
    ref_ym = (now.year, now.month)
    intervals: List[Tuple[int, int]] = []

    for entry in employment_history or []:
        if not entry.get("is_relevant_work_experience", True):
            continue
        start_m = _parse_date_to_month_index(str(entry.get("start_date", "")), is_end=False, ref_ym=ref_ym)
        end_raw = str(entry.get("end_date", ""))
        if entry.get("is_current") and (not end_raw.strip() or end_raw.strip().lower() in {"unknown", "not stated"}):
            end_raw = "Present"
        end_m = _parse_date_to_month_index(end_raw, is_end=True, ref_ym=ref_ym)
        if start_m is not None and end_m is not None and end_m >= start_m:
            intervals.append((start_m, end_m))

    if not intervals:
        return 0.0

    intervals.sort()
    merged: List[Tuple[int, int]] = [intervals[0]]
    for s, e in intervals[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e + 1:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))

    total_months = sum((e - s + 1) for s, e in merged)
    return round(total_months / 12.0, 1)


def _is_us_location(loc: str) -> bool:
    """Return True if a location string refers to a US city/state."""
    s = (loc or "").strip()
    if not s or s.lower() in {"not stated", "none", "unknown"}:
        return False
    lower = s.lower()
    if any(tok in lower for tok in ("usa", "u.s.", "united states")):
        return True
    if any(re.search(rf"\b{re.escape(name)}\b", lower) for name in _US_STATE_NAMES):
        return True
    for m in re.finditer(r"\b([A-Z]{2})\b", s):
        if m.group(1) in _US_STATES:
            return True
    return False


def _strip_scratchpad(text: str) -> str:
    """Remove accidental LLM chain-of-thought or self-correction fragments from output strings."""
    s = (text or "").strip()
    s = re.split(
        r"(?:->\s*wait\b|—\s*let's\s+output\b|\blet's\s+output\b|\bwait\s+keep\s+concise\b)",
        s,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return s.strip(" \t\r\n;,-—")


def _is_hiring_org_location(entity: str, loc: str) -> bool:
    """Return True if an entity/location refers to the hiring organization address."""
    combined = f"{entity} {loc}".lower()
    if any(tok in combined for tok in ("104 e. university circle", "104 e university", "informatics research institute")):
        return True
    if "university of louisiana" in entity.lower() and "lafayette" in loc.lower():
        return True
    return False


def _clean_location_val(val: Optional[str]) -> str:
    s = _strip_scratchpad(val or "")
    if not s or s.lower() in {"not stated", "none", "unknown", "n/a", "na"}:
        return ""
    if "hq guess" in s.lower() or "headquarters" in s.lower():
        return ""
    if _is_hiring_org_location("", s):
        return ""
    return s


def build_other_locations_noted(evaluation_data: Dict[str, Any]) -> str:
    """Build a clean, deduplicated other_locations_noted string from structured observed_locations and employment_history."""
    seen: set = set()
    formatted: List[str] = []

    raw_items: List[Tuple[str, str]] = []
    for item in evaluation_data.get("observed_locations") or []:
        raw_items.append((str(item.get("entity", "")), str(item.get("location", ""))))
    for emp in evaluation_data.get("employment_history") or []:
        raw_items.append((str(emp.get("employer", "")), str(emp.get("location", ""))))

    for raw_entity, raw_loc in raw_items:
        entity = _strip_scratchpad(raw_entity)
        loc = _clean_location_val(raw_loc)
        if not loc or loc.lower() == "remote":
            continue
        if _is_hiring_org_location(entity, loc):
            continue
        dedup_key = (entity.lower(), loc.lower())
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        formatted.append(f"{entity} ({loc})" if entity else loc)

    return "; ".join(formatted) if formatted else "None"


def resolve_location_hierarchy(evaluation_data: Dict[str, Any]) -> Tuple[str, str, bool]:
    """Resolve location deterministically: Residence -> Cover Letter -> Last/Current Job -> Current Education -> Not stated."""
    res = _clean_location_val(evaluation_data.get("personal_residence"))
    res_src = (evaluation_data.get("personal_residence_source") or "").strip()
    if res:
        src = res_src if res_src in {"Resume", "Application"} else "Resume"
        return res, src, _is_us_location(res)

    cov = _clean_location_val(evaluation_data.get("cover_letter_location"))
    if cov:
        return cov, "Cover Letter", _is_us_location(cov)

    job_loc = _clean_location_val(evaluation_data.get("last_or_current_job_location"))
    if not job_loc or job_loc.lower() == "remote":
        job_loc = ""
        now = datetime.date.today()
        ref_ym = (now.year, now.month)
        ranked_jobs: List[Tuple[Tuple[int, int, int], str]] = []
        for entry in evaluation_data.get("employment_history") or []:
            cand_loc = _clean_location_val(entry.get("location"))
            if not cand_loc or cand_loc.lower() == "remote":
                continue
            is_curr = 1 if entry.get("is_current") else 0
            start_m = _parse_date_to_month_index(str(entry.get("start_date", "")), is_end=False, ref_ym=ref_ym) or 0
            end_raw = "Present" if is_curr else str(entry.get("end_date", ""))
            end_m = _parse_date_to_month_index(end_raw, is_end=True, ref_ym=ref_ym) or start_m
            ranked_jobs.append(((is_curr, end_m, start_m), cand_loc))
        if ranked_jobs:
            ranked_jobs.sort(key=lambda item: item[0], reverse=True)
            job_loc = ranked_jobs[0][1]
    if job_loc:
        tagged = job_loc if "(inferred" in job_loc.lower() else f"{job_loc} (Inferred)"
        return tagged, "Last/Current Job (Inferred)", _is_us_location(job_loc)

    edu_loc = _clean_location_val(evaluation_data.get("current_education_location"))
    if edu_loc and edu_loc.lower() != "remote":
        tagged = edu_loc if "(inferred" in edu_loc.lower() else f"{edu_loc} (Inferred)"
        return tagged, "Current Education (Inferred)", _is_us_location(edu_loc)

    return "Not stated", "Not stated", False


def sort_evaluations(evaluations: List[Dict[str, Any]]) -> None:
    """Sort evaluations deterministically by tier priority, total score, required score, and name."""
    evaluations.sort(
        key=lambda x: (
            TIER_PRIORITY.get(x.get("interview_recommendation", "Do Not Interview"), 3),
            -int(x.get("total_score", 0)),
            -int(x.get("required_score", 0)),
            str(x.get("candidate_name", "")).lower(),
        )
    )


def _normalize_evaluation_record(
    evaluation_data: Dict[str, Any],
    package: Dict[str, Any],
    unreadable_files: List[str],
    run_id: str,
    rubric: ExtractedRequirements,
) -> Dict[str, Any]:
    """Validate against locked rubric and deterministically compute scores, Gate 1, tiers, experience, and location."""
    computed_years = compute_years_of_experience(evaluation_data.get("employment_history", []))
    evaluation_data["years_of_experience"] = computed_years

    has_minor = bool(evaluation_data.get("has_cs_or_quant_minor", False))
    has_in_prog_ms = bool(evaluation_data.get("has_in_progress_relevant_masters", False))
    has_borderline_ms = bool(evaluation_data.get("has_borderline_technical_masters", False))
    has_tech_certs = bool(evaluation_data.get("has_relevant_tech_certifications", False))

    raw_evals = evaluation_data.get("evaluations", [])
    by_name: Dict[str, Dict[str, Any]] = {}
    for item in raw_evals:
        key = str(item.get("dimension_name", "")).strip().lower()
        if key and key not in by_name:
            by_name[key] = item

    expected_dims = list(rubric.required_dimensions) + list(rubric.preferred_dimensions)
    aligned_evals: List[Dict[str, Any]] = []

    for dim in expected_dims:
        matched = by_name.get(dim.name.strip().lower())
        if matched is None:
            aligned_evals.append({
                "dimension_name": dim.name,
                "dimension_type": dim.dimension_type,
                "max_points": dim.max_points,
                "score_awarded": 0,
                "finding_status": "Needs human review",
                "met": False,
                "justification": "Dimension omitted by model response; flagged for human review.",
                "citation": "N/A",
            })
            continue

        status = str(matched.get("finding_status", "Needs human review")).strip()
        if status not in {"Met", "Partially demonstrated", "Not demonstrated in submitted materials", "Needs human review"}:
            status = "Needs human review"

        max_pts = dim.max_points
        raw_awarded = int(matched.get("score_awarded", 0))
        is_binary_degree = any(tok in dim.name.lower() for tok in ("degree", "bachelor", "master"))
        is_req_bachelor = dim.dimension_type == "Required" and any(tok in dim.name.lower() for tok in ("bachelor", "degree"))

        if status == "Not demonstrated in submitted materials":
            awarded = 0
            met_flag = False
        elif status == "Needs human review":
            met_flag = False
            if is_req_bachelor:
                if computed_years >= 10.0:
                    provisional_base = 20
                elif computed_years >= 5.0 or (computed_years >= 3.0 and has_borderline_ms):
                    provisional_base = 15
                elif has_in_prog_ms or has_minor or has_tech_certs:
                    provisional_base = 12
                else:
                    provisional_base = 0
                awarded = round(provisional_base * max_pts / 25.0) if max_pts != 25 else provisional_base
            else:
                awarded = 0
        elif status == "Met":
            met_flag = True
            awarded = max_pts if is_binary_degree else max(0, min(max_pts, raw_awarded))
        else:
            met_flag = False
            cap = max(0, max_pts - 1) if max_pts > 1 else 0
            awarded = max(0, min(cap, raw_awarded))

        aligned_evals.append({
            "dimension_name": dim.name,
            "dimension_type": dim.dimension_type,
            "max_points": max_pts,
            "score_awarded": awarded,
            "finding_status": status,
            "met": met_flag,
            "justification": str(matched.get("justification", "")),
            "citation": str(matched.get("citation", "N/A")),
        })

    evaluation_data["evaluations"] = aligned_evals

    required_score = sum(item["score_awarded"] for item in aligned_evals if item["dimension_type"] == "Required")
    preferred_score = sum(item["score_awarded"] for item in aligned_evals if item["dimension_type"] == "Preferred")
    total_score = required_score + preferred_score
    evaluation_data["required_score"] = required_score
    evaluation_data["preferred_score"] = preferred_score
    evaluation_data["total_score"] = total_score

    req_statuses = [item["finding_status"] for item in aligned_evals if item["dimension_type"] == "Required"]
    if req_statuses and all(s == "Met" for s in req_statuses):
        min_status = "Met"
        meets_min = True
    elif any(s == "Not demonstrated in submitted materials" for s in req_statuses):
        min_status = "Not demonstrated"
        meets_min = False
    else:
        min_status = "Needs review"
        meets_min = False

    evaluation_data["minimum_qualifications_status"] = min_status
    evaluation_data["meets_minimum_requirements"] = meets_min

    if min_status == "Not demonstrated":
        rec = "Do Not Interview"
        label = "Does not demonstrate a stated minimum qualification"
    elif min_status == "Needs review":
        rec = "Needs Review"
        label = "Minimum qualification evidence incomplete" if total_score < 60 else "Potential match, clarification needed"
    else:
        if total_score >= 85:
            rec = "Highly Recommended"
            label = "Strong evidence for committee review"
        elif total_score >= 70:
            rec = "Recommended"
            label = "Evidence supports committee review"
        else:
            rec = "Needs Review"
            label = "Met Gate 1, score below Recommended threshold (<70)"

    evaluation_data["interview_recommendation"] = rec
    evaluation_data["assessment_label"] = label

    stated_loc, loc_src, in_us = resolve_location_hierarchy(evaluation_data)
    evaluation_data["stated_location"] = stated_loc
    evaluation_data["location_source"] = loc_src
    evaluation_data["in_us"] = in_us
    evaluation_data["other_locations_noted"] = build_other_locations_noted(evaluation_data)

    if not evaluation_data.get("candidate_name"):
        evaluation_data["candidate_name"] = package["package_name"]

    evaluation_data["package_id"] = package["package_id"]
    evaluation_data["package_name"] = package["package_name"]
    evaluation_data["applicant_id"] = package["applicant_id"]
    evaluation_data["folder_rel_path"] = package["folder_rel_path"]
    evaluation_data["folder_path"] = package["folder_path"]
    evaluation_data["folder_uri"] = package["folder_uri"]
    evaluation_data["file_rel_paths"] = package["file_rel_paths"]
    evaluation_data["file_uris"] = package["file_uris"]
    evaluation_data["unreadable_files"] = unreadable_files
    evaluation_data["run_id"] = run_id
    evaluation_data["evaluated_at"] = datetime.datetime.now().isoformat(timespec="seconds")

    if unreadable_files:
        gaps = evaluation_data.setdefault("gaps_or_weaknesses", [])
        gaps.append(f"Unreadable/empty files in package: {', '.join(unreadable_files)}")

    return evaluation_data
