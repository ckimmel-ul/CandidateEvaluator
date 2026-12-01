"""Modular Applicant Evidence Review & Ranking package."""

from .config import add_timestamp_to_path, path_to_file_uri, resolve_api_key, sanitize_filename
from .documents import (
    SUPPORTED_DOC_EXTS,
    SUPPORTED_JD_EXTS,
    discover_candidate_packages,
    extract_document_text,
    extract_package_text,
    extract_pdf_text,
    resolve_job_description,
)
from .llm import build_candidate_evaluator_instruction, extract_dynamic_rubric, normalize_rubric, process_candidate
from .reporting import export_combined_applications, generate_html_report
from .schemas import (
    CandidateEvaluation,
    DegreeAnalysis,
    EmploymentEntry,
    ExtractedRequirements,
    JobDimension,
    ObservedLocation,
    RequirementEvaluation,
    pydantic_to_gemini_schema,
)
from .scoring import (
    TIER_PRIORITY,
    _normalize_evaluation_record,
    build_other_locations_noted,
    compute_years_of_experience,
    resolve_location_hierarchy,
    sort_evaluations,
)

__all__ = [
    "SUPPORTED_DOC_EXTS",
    "SUPPORTED_JD_EXTS",
    "TIER_PRIORITY",
    "JobDimension",
    "ExtractedRequirements",
    "RequirementEvaluation",
    "DegreeAnalysis",
    "EmploymentEntry",
    "ObservedLocation",
    "CandidateEvaluation",
    "pydantic_to_gemini_schema",
    "sanitize_filename",
    "add_timestamp_to_path",
    "path_to_file_uri",
    "resolve_api_key",
    "extract_pdf_text",
    "extract_document_text",
    "resolve_job_description",
    "discover_candidate_packages",
    "extract_package_text",
    "compute_years_of_experience",
    "build_other_locations_noted",
    "resolve_location_hierarchy",
    "sort_evaluations",
    "_normalize_evaluation_record",
    "normalize_rubric",
    "extract_dynamic_rubric",
    "build_candidate_evaluator_instruction",
    "process_candidate",
    "generate_html_report",
    "export_combined_applications",
]
