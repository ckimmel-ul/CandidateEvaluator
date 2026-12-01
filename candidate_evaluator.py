# ==============================================================================
# File: CandidateEvaluator/candidate_evaluator.py
# Description: Dynamic AI Applicant Evidence Review & Ranking System using Gemini.
#              Recursively discovers applicant packages across multi-layered
#              folders, extracts/loads an approved job-specific scoring rubric,
#              evaluates each applicant package with document/page citations and
#              strict location/EEO guardrails, and generates an interactive
#              HTML comparison dashboard and JSON audit log.
# Version: 3.0.0
# Date: 2026-12-01
# ==============================================================================

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import html as html_lib
import json
import logging
import os
import re
import sys
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Dynamic virtual environment site-packages auto-resolution
_current_dir = os.path.dirname(os.path.abspath(__file__))
_venv_site_packages = os.path.join(os.path.dirname(_current_dir), ".venv", "Lib", "site-packages")
if os.path.exists(_venv_site_packages) and _venv_site_packages not in sys.path:
    sys.path.insert(0, _venv_site_packages)

# External library imports
try:
    import docx  # type: ignore
except ImportError:
    docx = None

import fitz  # PyMuPDF
import google.generativeai as genai
from google.api_core import exceptions as api_exceptions
import pydantic
from pydantic import BaseModel, Field

# Setup robust dual logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("candidate_evaluator.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("candidate_evaluator")

SUPPORTED_DOC_EXTS = {".pdf", ".docx", ".txt", ".md"}
SUPPORTED_JD_EXTS = {".docx", ".pdf", ".txt", ".md"}


# ==============================================================================
# PYDANTIC SCHEMAS FOR DYNAMIC RUBRIC EXTRACTION
# ==============================================================================
# NOTE: Do NOT add `default=` values to fields used in Gemini `response_schema`,
# as `google-generativeai` raises `Unknown field for Schema: default`.

class JobDimension(BaseModel):
    name: str = Field(description="Short, clear name for this qualification (e.g., 'Python Automation', 'Relevant Bachelor Degree')")
    description: str = Field(description="Brief description of what this qualification entails based on the job description")
    dimension_type: str = Field(description="Must be either 'Required' or 'Preferred'")
    max_points: int = Field(description="Max points to assign (Required must sum to 60, Preferred must sum to 40)")


class ExtractedRequirements(BaseModel):
    job_title: str = Field(description="The formal extracted job title")
    required_dimensions: List[JobDimension] = Field(description="List of required qualifications (max_points must sum to 60)")
    preferred_dimensions: List[JobDimension] = Field(description="List of preferred qualifications (max_points must sum to 40)")
    duties_and_skills: List[str] = Field(description="Key job duties and supporting skills extracted from the job description")


# ==============================================================================
# PYDANTIC SCHEMAS FOR DYNAMIC CANDIDATE EVALUATION
# ==============================================================================

class RequirementEvaluation(BaseModel):
    dimension_name: str = Field(description="Name of the qualification dimension matching the rubric exactly")
    dimension_type: str = Field(description="Either 'Required' or 'Preferred'")
    max_points: int = Field(description="Maximum score possible for this dimension")
    score_awarded: int = Field(description="Score awarded based strictly on documented evidence (0 to max_points)")
    finding_status: str = Field(description="One of: 'Met', 'Partially demonstrated', 'Not demonstrated in submitted materials', 'Needs human review'")
    met: bool = Field(description="True only if finding_status is 'Met'")
    justification: str = Field(description="Specific, evidence-based justification referencing roles, dates, and concrete details")
    citation: str = Field(description="Document filename and page/section supporting this finding (e.g., 'flattenedapp.pdf, Page 4 - Projects')")


class DegreeAnalysis(BaseModel):
    met: bool = Field(description="Whether the candidate holds the minimum required degree in a relevant field")
    finding_status: str = Field(description="One of: 'Met', 'Partially demonstrated', 'Not demonstrated in submitted materials', 'Needs human review'")
    justification: str = Field(description="Details of the candidate's degree (field, institution) or notes if not demonstrated")
    citation: str = Field(description="Document filename and page/section where degree evidence was found")


class EmploymentEntry(BaseModel):
    employer: str = Field(description="Employer or organization name")
    title: str = Field(description="Job title or role")
    start_date: str = Field(description="Start date (e.g., '2022-05', '08/24', 'May 2022', '2022'), or 'Unknown' if undated")
    end_date: str = Field(description="End date (e.g., '2024-08', 'Present', '2024'), or 'Unknown' if undated")
    location: str = Field(description="Job city/state/country if stated, or 'Not stated'")
    is_current: bool = Field(description="True if this is a current/ongoing role")
    is_relevant_work_experience: bool = Field(description="True ONLY for paid/professional relevant technical, data, software, IT, or research employment/internships; False for student clubs/orgs, fellowships, degree dates, or unrelated non-technical jobs")


class ObservedLocation(BaseModel):
    entity: str = Field(description="School, university, or employer name")
    location: str = Field(description="City/state/country of that entity, or 'Not stated'")


class CandidateEvaluation(BaseModel):
    candidate_name: str = Field(description="Full name of the candidate, formatted as 'Last Name, First Name' if possible")
    minimum_qualifications_status: str = Field(description="Overall Gate 1 status: 'Met', 'Needs review', or 'Not demonstrated'")
    meets_minimum_requirements: bool = Field(description="True ONLY if minimum_qualifications_status is 'Met'")
    bachelors_degree_met: bool = Field(description="True if candidate meets the minimum degree requirement")
    has_cs_or_quant_minor: bool = Field(description="True if candidate holds a minor in CS, Data Science, Statistics, Mathematics, or a related quantitative/computing field")
    has_in_progress_relevant_masters: bool = Field(description="True if candidate is actively enrolled in an in-progress Master's/PhD in CS, Statistics, Mathematics, Data Science, or Business Analytics & AI with stated program and expected graduation/GPA")
    has_borderline_technical_masters: bool = Field(description="True if candidate holds or is pursuing a borderline/non-CS technical Master's (e.g., Technology Management, MLIS, MIS)")
    has_relevant_tech_certifications: bool = Field(description="True if candidate holds verified relevant technical industry certifications (e.g., SAS, Azure/SQL Server, AWS, GCP, Databricks, Snowflake, UiPath, Power Automate, HackerRank Python/SQL)")
    years_of_experience: float = Field(description="Estimated years of direct, hands-on relevant experience")
    employment_history: List[EmploymentEntry] = Field(description="Structured work/internship history extracted from submitted materials; empty list if none/undated")
    personal_residence: str = Field(description="Explicitly stated personal residence city/state/country from Resume or Application (NOT hiring org or employer address), or 'Not stated'")
    personal_residence_source: str = Field(description="Where personal residence was found: 'Resume', 'Application', or 'Not stated'")
    cover_letter_location: str = Field(description="Explicitly stated applicant location in Cover Letter, or 'Not stated'")
    last_or_current_job_location: str = Field(description="Explicitly written physical city/state/country of the applicant's current or most recent chronological job (regardless of whether technical), or 'Not stated'")
    current_education_location: str = Field(description="Explicitly written city/state/country of an active/in-progress degree program ONLY (not completed degrees), or 'Not stated'")
    in_us: bool = Field(description="True if the resolved location is in the US")
    stated_location: str = Field(description="Resolved applicant location, or 'Not stated'")
    location_source: str = Field(description="Resolved location source: 'Resume', 'Application', 'Cover Letter', 'Last/Current Job (Inferred)', 'Current Education (Inferred)', or 'Not stated'")
    observed_locations: List[ObservedLocation] = Field(description="Structured list of school and employer {entity, location} pairs observed in submitted materials (excluding the hiring organization)")
    other_locations_noted: str = Field(description="School or other employer locations observed, or 'None'")
    total_score: int = Field(description="Sum of all score_awarded in evaluations (0 to 100)")
    degree_analysis: DegreeAnalysis = Field(description="Analysis of candidate's academic degree alignment")
    evaluations: List[RequirementEvaluation] = Field(description="Detailed evaluation for each dimension in the rubric")
    key_strengths: List[str] = Field(description="3 to 5 key supporting evidence items with document/page citations")
    gaps_or_weaknesses: List[str] = Field(description="Key gaps, ambiguities, or missing qualifications")
    missing_information: List[str] = Field(description="Specific items that could not be established from submitted materials")
    interview_questions: List[str] = Field(description="3 to 6 tailored interview verification questions based on gaps or partial evidence")
    overall_evaluation_summary: str = Field(description="Objective 4-5 sentence evidence summary")
    reasoning_for_recommendation: str = Field(description="Concise 1-sentence executive reasoning for the assessment label")
    assessment_label: str = Field(description="One of: 'Strong evidence for committee review', 'Evidence supports committee review', 'Potential match, clarification needed', 'Minimum qualification evidence incomplete', 'Does not demonstrate a stated minimum qualification'")
    interview_recommendation: str = Field(description="One of: 'Highly Recommended', 'Recommended', 'Needs Review', 'Do Not Interview'")


_PROTO_TYPE_MAP = {
    "string": genai.protos.Type.STRING,
    "number": genai.protos.Type.NUMBER,
    "integer": genai.protos.Type.INTEGER,
    "boolean": genai.protos.Type.BOOLEAN,
    "array": genai.protos.Type.ARRAY,
    "object": genai.protos.Type.OBJECT,
}


def _json_schema_to_protos(node: Dict[str, Any], defs: Dict[str, Any]) -> genai.protos.Schema:
    """Recursively convert a Pydantic JSON schema node into a Gemini protos.Schema with required fields."""
    if "$ref" in node:
        ref_name = node["$ref"].rsplit("/", 1)[-1]
        resolved = dict(defs.get(ref_name, {}))
        if "description" in node and "description" not in resolved:
            resolved["description"] = node["description"]
        node = resolved

    schema_kwargs: Dict[str, Any] = {
        "type": _PROTO_TYPE_MAP.get(node.get("type", ""), genai.protos.Type.TYPE_UNSPECIFIED),
    }
    if "description" in node:
        schema_kwargs["description"] = node["description"]
    if "enum" in node:
        schema_kwargs["enum"] = [str(v) for v in node["enum"]]
    if "properties" in node:
        schema_kwargs["properties"] = {
            k: _json_schema_to_protos(v, defs) for k, v in node["properties"].items()
        }
    if "required" in node:
        schema_kwargs["required"] = list(node["required"])
    if "items" in node:
        schema_kwargs["items"] = _json_schema_to_protos(node["items"], defs)

    return genai.protos.Schema(**schema_kwargs)


def pydantic_to_gemini_schema(model_cls: type[BaseModel]) -> genai.protos.Schema:
    """Build a Gemini protos.Schema from a Pydantic model, preserving required fields."""
    raw = model_cls.model_json_schema()
    return _json_schema_to_protos(raw, raw.get("$defs", {}))


# ==============================================================================
# KEY RESOLUTION & UTILITY FUNCTIONS
# ==============================================================================

def sanitize_filename(name: str) -> str:
    """Sanitize a string for safe use as a filename on Windows/POSIX."""
    cleaned = re.sub(r'[<>:"/\\|?*\s]+', "_", name.strip())
    return cleaned.strip("_") or "output"


def add_timestamp_to_path(path: str, timestamp: str) -> str:
    """Insert a timestamp suffix before the file extension (e.g. report_20261201_084800.html)."""
    p = Path(path)
    return str(p.with_name(f"{p.stem}_{timestamp}{p.suffix}"))


def path_to_file_uri(path: str) -> str:
    """Convert a local filesystem path to a clickable file:// URI."""
    try:
        return Path(os.path.abspath(path)).as_uri()
    except Exception:
        return "file:///" + os.path.abspath(path).replace("\\", "/")


def fetch_api_key_from_gcp(secret_id: str = "gemini-api-key") -> Optional[str]:
    """Retrieve the Gemini API key from GCP Secret Manager."""
    try:
        from google.cloud import secretmanager
        import google.auth

        credentials, project_id = google.auth.default()
        if not project_id:
            return None

        client = secretmanager.SecretManagerServiceClient(credentials=credentials)
        secret_path = f"projects/{project_id}/secrets/{secret_id}/versions/latest"
        response = client.access_secret_version(request={"name": secret_path})
        secret_value = response.payload.data.decode("UTF-8").strip()
        logger.info("Successfully retrieved Gemini API key from GCP Secret Manager.")
        return secret_value
    except Exception as e:
        logger.debug("GCP Secret Manager retrieval bypassed or failed: %s", e)
        return None


def fetch_local_fallback_key() -> Optional[str]:
    """Retrieve the Gemini API key from pdf2pptinit.py in current or parent folders."""
    dirs_to_check = [
        os.path.dirname(os.path.abspath(__file__)),
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ]
    for d in dirs_to_check:
        init_file = os.path.join(d, "pdf2pptinit.py")
        try:
            if os.path.exists(init_file):
                with open(init_file, "r", encoding="utf-8") as f:
                    content = f.read()
                    match = re.search(r'GEMINI_API_KEY\s*=\s*["\']([^"\']+)["\']', content)
                    if match:
                        logger.info("Successfully extracted API key from pdf2pptinit.py on disk.")
                        return match.group(1).strip()
        except Exception as e:
            logger.debug("Failed parsing local fallback key: %s", e)
    return None


def resolve_api_key(cli_key: Optional[str]) -> str:
    """Resolve the Gemini API key using CLI arg, env vars, GCP Secret Manager, or local fallback."""
    if cli_key and cli_key.strip():
        logger.info("Using Gemini API key provided via command-line arguments.")
        return cli_key.strip()

    for env_var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(env_var)
        if val and val.strip():
            logger.info("Using API key from %s environment variable.", env_var)
            return val.strip()

    gcp_key = fetch_api_key_from_gcp()
    if gcp_key:
        return gcp_key

    fallback_key = fetch_local_fallback_key()
    if fallback_key:
        return fallback_key

    raise ValueError(
        "CRITICAL ERROR: No Gemini API Key could be resolved. "
        "Please set GEMINI_API_KEY, pass --api-key, or configure GCP Secret Manager."
    )


# ==============================================================================
# DOCUMENT EXTRACTION UTILITIES
# ==============================================================================

def extract_docx_text(docx_path: str) -> str:
    """Extract text and tables from a DOCX file, with stdlib XML fallback if python-docx is unavailable."""
    if not os.path.exists(docx_path):
        raise FileNotFoundError(f"DOCX document not found at: {docx_path}")

    if docx is not None:
        doc = docx.Document(docx_path)
        paragraphs_text = [p.text for p in doc.paragraphs if p.text.strip()]
        tables_text = []
        for table in doc.tables:
            for row in table.rows:
                row_text = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if row_text:
                    tables_text.append(" | ".join(row_text))
        full_text = "\n".join(paragraphs_text)
        if tables_text:
            full_text += "\n\n=== Table Information ===\n" + "\n".join(tables_text)
        return full_text

    # Stdlib fallback using zipfile + ElementTree
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(docx_path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    paragraphs = []
    for p in root.iter(f"{ns}p"):
        text = "".join(p.itertext()).strip()
        if text:
            paragraphs.append(text)
    return "\n".join(paragraphs)


def extract_pdf_text(pdf_path: str) -> Tuple[str, int]:
    """Extract text from a PDF with retry for cloud-synced placeholders and block-level fallback."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    filename = os.path.basename(pdf_path)
    last_err: Optional[Exception] = None

    for attempt in range(3):
        try:
            text_parts: List[str] = []
            with fitz.open(pdf_path) as doc:
                total_pages = len(doc)
                for page_num in range(total_pages):
                    page = doc.load_page(page_num)
                    page_text = page.get_text("text").strip()
                    if not page_text:
                        blocks = page.get_text("blocks") or []
                        page_text = "\n".join(
                            str(b[4]).strip() for b in blocks if len(b) > 4 and str(b[4]).strip()
                        ).strip()
                    if page_text:
                        text_parts.append(
                            f"\n--- [File: {filename} | Page {page_num + 1} of {total_pages}] ---\n{page_text}"
                        )
            combined = "\n".join(text_parts)
            if combined.strip() or attempt == 2:
                return combined, total_pages
        except Exception as exc:
            last_err = exc
            if attempt == 2:
                raise
        time.sleep(0.75 * (attempt + 1))

    if last_err:
        raise last_err
    return "", 0


def extract_document_text(file_path: str) -> str:
    """Extract text from a supported document (.pdf, .docx, .txt, .md)."""
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".pdf":
        text, _ = extract_pdf_text(file_path)
        return text
    if ext == ".docx":
        return extract_docx_text(file_path)
    if ext in {".txt", ".md"}:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    raise ValueError(f"Unsupported file format: {ext}")


# ==============================================================================
# RECURSIVE JOB DESCRIPTION & APPLICANT PACKAGE DISCOVERY
# ==============================================================================

def resolve_job_description(target_folder: str, explicit_req_path: Optional[str]) -> str:
    """Resolve the job description file path, searching target_folder recursively if not explicitly provided."""
    if explicit_req_path:
        abs_req = os.path.abspath(explicit_req_path)
        if not os.path.isfile(abs_req):
            raise FileNotFoundError(f"Specified job description file not found: {abs_req}")
        return abs_req

    # Search root first, then nested folders for a job description file
    candidates_root: List[str] = []
    candidates_nested: List[str] = []
    jd_keywords = ("job", "description", "req", "position", "jd", "000_")

    for dirpath, _, filenames in os.walk(target_folder):
        for fname in sorted(filenames):
            if fname.startswith("~$") or fname.startswith("."):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in SUPPORTED_JD_EXTS:
                continue
            full_path = os.path.abspath(os.path.join(dirpath, fname))
            is_root = os.path.abspath(dirpath) == os.path.abspath(target_folder)
            if ext == ".docx" or any(kw in fname.lower() for kw in jd_keywords):
                if is_root:
                    candidates_root.append(full_path)
                else:
                    candidates_nested.append(full_path)

    pool = candidates_root if candidates_root else candidates_nested
    if not pool:
        raise FileNotFoundError(
            f"No job description (.docx/.pdf/.txt/.md) found in '{target_folder}'. "
            "Please specify it explicitly with --requirements."
        )

    # Prefer files matching job description keywords
    for path in pool:
        if any(kw in os.path.basename(path).lower() for kw in jd_keywords):
            return path
    return pool[0]


def extract_applicant_id(folder_or_name: str) -> str:
    """Extract an applicant ID (e.g., 139728_4351 or 139728) from folder/file naming conventions if present."""
    match = re.search(r"(\d{4,}_\d+|\d{5,})", folder_or_name)
    return match.group(1) if match else ""


def discover_candidate_packages(target_folder: str, job_desc_path: str) -> List[Dict[str, Any]]:
    """Recursively discover applicant packages across multi-layered folders.

    - Files directly in `target_folder` are each treated as an individual applicant package.
    - Files inside any nested subfolder are grouped by their containing folder so multi-file
      applicant packets (e.g., resume.pdf + cover_letter.pdf) are evaluated together.
    - The job description file itself is always excluded.
    """
    abs_root = os.path.abspath(target_folder)
    abs_jd = os.path.abspath(job_desc_path)

    grouped_dirs: Dict[str, List[str]] = {}
    root_files: List[str] = []

    for dirpath, dirnames, filenames in os.walk(abs_root):
        # Skip hidden / system directories
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "__pycache__")
        abs_dir = os.path.abspath(dirpath)

        for fname in sorted(filenames):
            if fname.startswith("~$") or fname.startswith("."):
                continue
            full_path = os.path.abspath(os.path.join(abs_dir, fname))
            if full_path == abs_jd:
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in SUPPORTED_DOC_EXTS:
                continue

            if abs_dir == abs_root:
                root_files.append(full_path)
            else:
                grouped_dirs.setdefault(abs_dir, []).append(full_path)

    packages: List[Dict[str, Any]] = []
    idx = 1

    # Add nested folder packages
    for abs_dir in sorted(grouped_dirs.keys()):
        files = sorted(grouped_dirs[abs_dir])
        rel_folder = os.path.relpath(abs_dir, abs_root).replace("\\", "/")
        folder_name = os.path.basename(abs_dir)
        packages.append({
            "package_id": f"pkg_{idx:03d}",
            "package_name": folder_name,
            "applicant_id": extract_applicant_id(folder_name),
            "folder_path": abs_dir,
            "folder_rel_path": rel_folder,
            "folder_uri": path_to_file_uri(abs_dir),
            "files": files,
            "file_rel_paths": [os.path.relpath(f, abs_root).replace("\\", "/") for f in files],
            "file_uris": [path_to_file_uri(f) for f in files],
        })
        idx += 1

    # Add root-level single-file packages
    for fpath in sorted(root_files):
        fname = os.path.basename(fpath)
        stem = os.path.splitext(fname)[0]
        packages.append({
            "package_id": f"pkg_{idx:03d}",
            "package_name": stem,
            "applicant_id": extract_applicant_id(stem),
            "folder_path": abs_root,
            "folder_rel_path": os.path.relpath(fpath, abs_root).replace("\\", "/"),
            "folder_uri": path_to_file_uri(fpath),
            "files": [fpath],
            "file_rel_paths": [os.path.relpath(fpath, abs_root).replace("\\", "/")],
            "file_uris": [path_to_file_uri(fpath)],
        })
        idx += 1

    return packages


def extract_package_text(package: Dict[str, Any]) -> Tuple[str, List[str], List[Tuple[str, str]]]:
    """Extract and combine text from all documents in a candidate package.

    Returns (combined_text, unreadable_files, fallback_pdfs) where fallback_pdfs is a list of
    (abs_path, rel_path) for PDFs whose text layer was empty and should be sent multimodally to Gemini.
    """
    combined_parts: List[str] = []
    unreadable_files: List[str] = []
    fallback_pdfs: List[Tuple[str, str]] = []

    for fpath, rel_path in zip(package["files"], package["file_rel_paths"]):
        try:
            text = extract_document_text(fpath)
            if text and text.strip():
                combined_parts.append(f"=== DOCUMENT: {rel_path} ===\n{text.strip()}")
            elif fpath.lower().endswith(".pdf") and os.path.isfile(fpath) and os.path.getsize(fpath) > 0:
                fallback_pdfs.append((fpath, rel_path))
            else:
                unreadable_files.append(f"{rel_path} (empty or image-only/scanned)")
        except Exception as e:
            if fpath.lower().endswith(".pdf") and os.path.isfile(fpath) and os.path.getsize(fpath) > 0:
                fallback_pdfs.append((fpath, rel_path))
            else:
                unreadable_files.append(f"{rel_path} (read error: {e})")

    return "\n\n".join(combined_parts), unreadable_files, fallback_pdfs


# ==============================================================================
# PIPELINE STAGES: RUBRIC EXTRACTION & NORMALIZATION
# ==============================================================================

def normalize_rubric(rubric: ExtractedRequirements) -> ExtractedRequirements:
    """Normalize and validate rubric weights so Required = 60 and Preferred = 40."""
    reqs = rubric.required_dimensions
    if not reqs:
        reqs = [
            JobDimension(
                name="Required Technical Competency",
                description="Core required technical skills and experience",
                dimension_type="Required",
                max_points=60,
            )
        ]

    for r in reqs:
        r.dimension_type = "Required"
        if not r.description or r.description == "Required experience regarding this dimension.":
            r.description = f"Required experience and core competency regarding {r.name}."

    current_req_sum = sum(d.max_points for d in reqs)
    if current_req_sum != 60:
        if current_req_sum <= 0:
            for d in reqs:
                d.max_points = 60 // len(reqs)
        else:
            scale = 60.0 / current_req_sum
            for d in reqs:
                d.max_points = max(1, round(d.max_points * scale))
        diff = 60 - sum(d.max_points for d in reqs)
        reqs[-1].max_points = max(1, reqs[-1].max_points + diff)

    prefs = rubric.preferred_dimensions
    if not prefs:
        prefs = [
            JobDimension(
                name="Preferred Technical Competency",
                description="Preferred certifications or advanced experience",
                dimension_type="Preferred",
                max_points=40,
            )
        ]

    for p in prefs:
        p.dimension_type = "Preferred"
        if not p.description or p.description == "Required experience regarding this dimension.":
            p.description = f"Preferred qualifications and secondary credentials regarding {p.name}."

    current_pref_sum = sum(d.max_points for d in prefs)
    if current_pref_sum != 40:
        if current_pref_sum <= 0:
            for d in prefs:
                d.max_points = 40 // len(prefs)
        else:
            scale = 40.0 / current_pref_sum
            for d in prefs:
                d.max_points = max(1, round(d.max_points * scale))
        diff = 40 - sum(d.max_points for d in prefs)
        prefs[-1].max_points = max(1, prefs[-1].max_points + diff)

    rubric.required_dimensions = reqs
    rubric.preferred_dimensions = prefs
    return rubric


def extract_dynamic_rubric(
    requirements_text: str,
    api_key: str,
    model_name: str,
) -> ExtractedRequirements:
    """Extract required, preferred, and duty criteria from a job description via Gemini."""
    logger.info("Extracting qualifications and scoring rubric dynamically via Gemini...")
    genai.configure(api_key=api_key)

    system_instruction = (
        "You are an expert Technical Recruiting Specialist and Job Description Analyst.\n"
        "Read the job description and extract:\n"
        "1. Required qualifications (verifiable Gate 1 minimum criteria: degrees, core skills, experience).\n"
        "2. Preferred qualifications (supporting tools, certifications, advanced degrees).\n"
        "3. Key duties and job-related skills.\n\n"
        "RULES FOR MAXIMUM POINTS ASSIGNMENT:\n"
        "- The SUM of all required_dimensions max_points MUST be EXACTLY 60.\n"
        "- The SUM of all preferred_dimensions max_points MUST be EXACTLY 40.\n"
        "- Create at most 5 required dimensions and 6 preferred dimensions; merge closely related items if needed.\n"
        "- Return ONLY valid JSON matching:\n"
        "{\n"
        '  "job_title": "Formal Job Title",\n'
        '  "required_dimensions": [\n'
        '    {"name": "...", "description": "...", "dimension_type": "Required", "max_points": 30}\n'
        "  ],\n"
        '  "preferred_dimensions": [\n'
        '    {"name": "...", "description": "...", "dimension_type": "Preferred", "max_points": 10}\n'
        "  ],\n"
        '  "duties_and_skills": ["...", "..."]\n'
        "}"
    )

    model = genai.GenerativeModel(
        model_name=model_name,
        system_instruction=system_instruction,
        generation_config={
            "temperature": 0.0,
            "response_mime_type": "application/json",
            "response_schema": pydantic_to_gemini_schema(ExtractedRequirements),
        },
    )

    prompt = (
        "Analyze the following job description and extract the structured rubric as valid JSON:\n\n"
        f"=== JOB DESCRIPTION ===\n{requirements_text}\n=== END OF JOB DESCRIPTION ==="
    )

    response = model.generate_content(prompt)
    response_text = response.text.strip()

    if response_text.startswith("```json"):
        response_text = response_text.split("```json", 1)[1]
    if response_text.endswith("```"):
        response_text = response_text.rsplit("```", 1)[0]
    response_text = response_text.strip()

    rubric_data = json.loads(response_text)
    rubric = ExtractedRequirements(**rubric_data)
    rubric = normalize_rubric(rubric)

    logger.info("Extracted & normalized rubric for Job Title: '%s'", rubric.job_title)
    return rubric


def build_candidate_evaluator_instruction(rubric: ExtractedRequirements) -> str:
    """Construct the evidence-review system instructions with EEO and location guardrails."""
    reqs_text = "\n".join(
        f"   - **{d.name}** (Max {d.max_points} points): {d.description}"
        for d in rubric.required_dimensions
    )
    prefs_text = "\n".join(
        f"   - **{d.name}** (Max {d.max_points} points): {d.description}"
        for d in rubric.preferred_dimensions
    )
    duties_text = "\n".join(f"   - {duty}" for duty in rubric.duties_and_skills[:10]) or "   - See job description."

    return f"""You are the Applicant Evidence Review Agent for the Informatics Research Institute (University of Louisiana at Lafayette).
Your purpose is to help authorized hiring reviewers compare submitted application materials against the approved "{rubric.job_title}" rubric.
You organize evidence consistently and transparently; human hiring officials make all interview and disposition decisions.

--- APPROVED EVALUATION RUBRIC ---

1. GATE 1 — REQUIRED QUALIFICATIONS (Maximum 60 points total):
{reqs_text}

2. PREFERRED QUALIFICATIONS (Maximum 40 points total):
{prefs_text}

3. KEY DUTIES & JOB-RELATED SKILLS (Context):
{duties_text}

--- STRICT EVIDENCE & FAIRNESS RULES ---
1. Apply ONLY the approved rubric above. Do not invent requirements, weights, or preferences.
2. Evaluate each applicant independently using ONLY their submitted application materials.
3. For each dimension in `evaluations`, match `dimension_name`, `dimension_type`, and `max_points` from the rubric exactly, and assign:
   - `finding_status`: 'Met', 'Partially demonstrated', 'Not demonstrated in submitted materials', or 'Needs human review'.
   - `citation`: Cite the exact document filename and page/section (e.g., 'flattenedapp.pdf, Page 4 - Projects').
   - Do NOT treat an applicant's bare assertion in a prescreen response as complete evidence when the resume/application provides no supporting detail.
4. For `minimum_qualifications_status`:
   - Set to 'Met' ONLY if all Required dimensions are 'Met'.
   - Never mark 'Not demonstrated' merely because evidence is unclear or ambiguous; use 'Needs review' when evidence is partial or ambiguous.
5. FAIRNESS / EEO GUARDRAILS:
   - Do NOT infer age, race, ethnicity, sex, gender, religion, disability, marital/family status, national origin, citizenship, health, personality, or cultural fit.
   - Do NOT use names, graduation dates, photographs, addresses, or school prestige as scoring factors.
   - Do NOT infer willingness to relocate, commuting feasibility, remote-work eligibility, work authorization, or salary acceptance.
6. LOCATION & EXPERIENCE EXTRACTION RULE:
   - Extract `employment_history` accurately with `employer`, `title`, `start_date`, `end_date`, `location`, `is_current`, and `is_relevant_work_experience` for every role; if a resume/brochure has no dates, use `'Unknown'` for `start_date`/`end_date` (Python will compute `years_of_experience` from merged date intervals).
   - Set `is_relevant_work_experience` to `true` ONLY for relevant technical, data, software, IT, or research employment/internships; set it to `false` for student clubs/organizations, fellowships, degree enrollment dates, and unrelated non-technical roles.
   - Extract `personal_residence` ONLY when the applicant explicitly states a personal residence on their Resume or Application (`personal_residence_source`: `'Resume'`, `'Application'`, or `'Not stated'`). Ignore the hiring organization's address (104 E. University Circle, Lafayette, LA 70503).
   - Extract `cover_letter_location` if explicitly stated in a Cover Letter.
   - Extract `last_or_current_job_location` from the applicant's current (`is_current == true`) or most recent chronological job, REGARDLESS of `is_relevant_work_experience`, provided a physical city/state/country is explicitly written on that job entry (otherwise `'Not stated'`). Do NOT skip a current/newer local job (e.g., 2025–Present) just because it isn't technical, and NEVER fall back to an older job when a newer job has an explicit location. NEVER guess a company's global headquarters when the resume omits the job city/state.
   - Extract `current_education_location` ONLY if the applicant has an active/in-progress degree with an explicitly written city/state/country (otherwise `'Not stated'`). Python will apply the deterministic fallback order (`personal_residence` -> `cover_letter_location` -> `last_or_current_job_location` -> `current_education_location` -> `'Not stated'`).
7. DEGREE PROGRESSION, EQUIVALENCE & GRADUATE CREDIT RULE:
   - Also set the structured flags `has_cs_or_quant_minor`, `has_in_progress_relevant_masters`, `has_borderline_technical_masters`, and `has_relevant_tech_certifications` accurately from the submitted materials.
   - BACHELOR'S PROGRESSION: An earned higher degree (Master's or PhD/Doctorate) in Computer Science, Statistics, Mathematics, Data Science, or a directly related quantitative/computing field (including Business Analytics & AI) satisfies the Bachelor's degree requirement even if the Bachelor's degree is omitted. Set `bachelors_degree_met` to `true`, `degree_analysis.met` to `true`, `degree_analysis.finding_status` to `'Met'`, and award full points (25/25) for the required Bachelor's dimension.
   - EQUIVALENCE GUARDRAIL (Required Bachelor's Dimension): Do NOT mark the required Bachelor's degree dimension as `'Not demonstrated in submitted materials'` (which triggers Do Not Interview) if the applicant lacks a CS/Stats/Math Bachelor's major (or omits their Bachelor's) AND meets ANY of the following:
     (a) 5+ years of documented software engineering, data engineering, ETL, database, or IT automation experience; OR
     (b) Relevant technical industry certifications (e.g., SAS Academy/Platform Admin/SAS Viya, Microsoft Azure/SQL Server, AWS, Google Cloud, Databricks, Snowflake, UiPath, Power Automate, HackerRank Python/SQL); OR
     (c) A Computer Science / Data Science / Statistics / Mathematics minor, or an in-progress quantitative/computing Master's degree (e.g., M.S. in Business Analytics & AI), or a borderline technical Master's (e.g., Technology Management, MLIS).
     In all such cases, set `finding_status` to `'Needs human review'` and `bachelors_degree_met` to `false`, and explicitly note the candidate's minor, in-progress graduate degree, certifications, and/or years of technical experience in `degree_analysis` (Python will assign deterministic provisional credit: 20/25 for 10+ yrs, 15/25 for 5.0–9.9 yrs or 3.0+ yrs + borderline tech Master's, 12/25 for in-progress relevant Master's / minor / certs with <5 yrs, 0/25 for unverifiable education + 0.0 yrs).
   - Reserve `'Not demonstrated in submitted materials'` (Do Not Interview) strictly for applicants who have a non-technical degree AND lack 5+ years of relevant technical experience, relevant technical certifications, and a CS/quantitative minor or in-progress graduate degree.
   - MASTER'S DEGREE IN RELEVANT FIELD (Preferred — Max 6 pts):
     * Earned Master's/PhD in CS, Statistics, Mathematics, Data Science, or a directly related quantitative/computing field (including Business Analytics & AI) -> `'Met'`, 6/6 pts.
     * In-progress Master's/PhD in one of those relevant fields (actively enrolled with a stated program and expected graduation date/GPA) -> `'Partially demonstrated'` (NOT `'Needs human review'` and NOT 0/6), award 4/6 pts (or 5/6 pts if graduating within the current/next semester, e.g., Dec 2026), and explain in justification that full 6/6 points are reserved for conferred degrees.
     * In-progress or earned Master's in a borderline/non-CS field (e.g., Technology Management, MLIS) -> `'Partially demonstrated'` (2–3/6 pts depending on technical coursework).
     * Unrelated Master's (e.g., Communications) -> `'Not demonstrated in submitted materials'` (0/6 pts).
8. PYTHON AUTOMATION & RELATED TECHNOLOGIES EVIDENCE RULE:
   - Certifications (e.g., HackerRank, NPTEL, Azure) credit Preferred dimensions, NOT Gate 1 Required `Python Programming & Automation Experience`.
   - Assign `'Met'` (>=24/35 pts) ONLY when the candidate demonstrates sustained, hands-on Python scripting/automation in job or project bullets (e.g., automated ETL pipelines, REST API integration, Selenium/Playwright browser automation, file/report automation) with >= 0.5 years of relevant engineering/automation work experience (OR 2+ distinct technical roles/internships plus multiple documented non-coursework Python automation projects with concrete tools/tests).
   - Keep < 0.5 years of relevant technical work with only academic coursework or a single capstone (e.g., 0.0–0.2 yrs) at `'Partially demonstrated'` (20–23/35 pts) rather than `'Met'`.
   - Assign `'Partially demonstrated'` when Python appears only via PySpark/AWS Glue/low-code ETL tools without standalone Python automation ownership, OR when Python is listed only in a Skills/Prescreening section without supporting job/project bullets. Award 15–20/35 pts when strong non-Python automation/ETL experience (e.g., PowerShell, VBA/batch automation, SSIS/ETL pipelines, CI/CD automation, SQL/Oracle/NoSQL, enterprise scheduling) is documented alongside a Skills-list Python mention.
   - Assign `'Not demonstrated in submitted materials'` (0/35 pts) when there is no Python evidence in the submitted materials.
   - GENERIC / BUZZWORD-MIRRORING CAP: ONLY when work-history bullets repeat job-description/rubric phrasing generically WITHOUT naming concrete tools/platforms (e.g., SAS Studio, SAS Viya, Cron, Control-M), specific databases/libraries (e.g., SQL Server, Redis, pandas, Selenium), or measurable deliverables (e.g., 40+ reports, 5+ internal tools), cap `Python Programming & Automation Experience` at <= 27/35 pts and cap Preferred dimensions lacking concrete tool/system specifics at <= 50% (3–4 pts). Do NOT penalize candidates who echo some JD verbs when they also document concrete systems, tools, and measurable outcomes.
9. CERTIFICATIONS, SAS PLATFORMS & RELATED AUTOMATION PREFERRED CREDIT:
   - SAS PLATFORMS (`SAS Platforms (Enterprise Guide, Studio, Viya)` — Max 8 pts):
     * Award 0/8 (`'Not demonstrated in submitted materials'`) when SAS appears ONLY as a generic Skills keyword without SAS certifications or SAS macro/batch job bullets.
     * Award 2–3/8 (`'Partially demonstrated'`) when a candidate demonstrates hands-on SAS macro or Base SAS batch programming in work experience even without Enterprise Guide/Studio/Viya GUI tools.
     * Reserve 5+/8 for documented SAS Studio/EG/Viya usage or verified SAS platform badges/certifications.
   - Award strong partial credit (50%–75% of the matching Preferred dimension) for verified vendor/industry certifications even when not detailed in job bullets (and higher when paired with job experience):
     * SAS Certifications/Badges (e.g., SAS Base/Advanced Programming, SAS Academy of Data Science, SAS Platform Administration, SAS Viya / Machine Learning) -> award at least 5/8 on `SAS Platforms` and 4/8 on `SAS Macros, Batch Processing & Scheduling Tools`.
     * Cloud, Data & SQL Certifications (e.g., Microsoft Azure Data Fundamentals/Engineer, MCP SQL Server, AWS Data/Cloud, GCP Data, Databricks, Snowflake, Google Data Analytics, HackerRank Python/SQL) -> award at least 3–4/6 on `Shell Scripting & SQL/NoSQL Databases` and/or 3–4/6 on `RESTful APIs, Data Integration & Web Scraping` as applicable.
     * Automation / RPA Certifications (e.g., UiPath Certified RPA, Microsoft Power Automate, Selenium/Playwright) -> award at least 3–4/6 on `Automation Tools & Libraries`.
   - Also credit extensive hands-on experience in closely related automation/ETL/scripting technologies (PowerShell, VBA/batch automation, SSIS/ETL pipelines, CI/CD automation, SQL/Oracle/NoSQL, enterprise scheduling) in the matching Preferred dimensions (subject to the Generic/Buzzword-Mirroring cap above if concrete tool/system specifics are absent).
   - Always cite the exact certifications and page numbers in `key_strengths` and the dimension justification/citation.
10. Identify missing, contradictory, or ambiguous evidence in `missing_information` and `gaps_or_weaknesses`.
11. Provide 3 to 6 targeted `interview_questions` to verify partial claims, technical ownership, or missing details.
12. OUTPUT HYGIENE: Every string field (`observed_locations`, `other_locations_noted`, justifications, summaries) must contain ONLY clean, final committee-ready text with zero internal reasoning, self-corrections, or scratchpad notes.
13. HIGHLIGHTING CREDENTIALS THAT EXCEED MINIMUM REQUIREMENTS:
    - Whenever a candidate holds qualifications that exceed Gate 1 minimums—such as an earned or active in-progress Master's or PhD in a relevant field (e.g., M.S. in Data Science, M.S. in Computer Science, M.S. in Business Analytics & AI), relevant vendor/industry certifications (e.g., SAS, Azure Data, Snowflake, AWS), or extensive multi-year experience—explicitly highlight those strengths in BOTH `reasoning_for_recommendation` (the main ranking table executive reasoning) and `overall_evaluation_summary`.
    - When an in-progress relevant Master's degree conflicts with a "Masters Degree" prescreening response, still note the graduation status discrepancy in `gaps_or_weaknesses` / `missing_information`, but frame the active in-progress Master's (and GPA/relevant coursework) positively as an asset exceeding minimum requirements in `reasoning_for_recommendation` and `overall_evaluation_summary` rather than omitting it or framing it solely as a negative flag.
"""


# ==============================================================================
# CANDIDATE EVALUATION
# ==============================================================================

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

    # YYYY-MM or YYYY/MM
    m = re.match(r"^(\d{4})[-/](\d{1,2})$", s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if 1950 <= y <= ref_ym[0] + 1 and 1 <= mo <= 12:
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    # MM/YYYY or MM-YYYY
    m = re.match(r"^(\d{1,2})[-/](\d{4})$", s)
    if m:
        mo, y = int(m.group(1)), int(m.group(2))
        if 1950 <= y <= ref_ym[0] + 1 and 1 <= mo <= 12:
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    # MM/YY or MM-YY (e.g., 08/24 -> 2024-08)
    m = re.match(r"^(\d{1,2})[-/](\d{2})$", s)
    if m:
        mo, yy = int(m.group(1)), int(m.group(2))
        y = (2000 + yy) if yy <= (ref_ym[0] % 100) + 1 else (1900 + yy)
        if 1 <= mo <= 12:
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    # Month YYYY or Mon, YYYY
    m = re.match(r"^([a-z]+)\.?,?\s+(\d{4})$", s)
    if m and m.group(1) in _MONTH_MAP:
        mo, y = _MONTH_MAP[m.group(1)], int(m.group(2))
        if 1950 <= y <= ref_ym[0] + 1:
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    # Mon 'YY or Mon YY (e.g., Aug '24 or Aug 24)
    m = re.match(r"^([a-z]+)\.?,?\s+'?(\d{2})$", s)
    if m and m.group(1) in _MONTH_MAP:
        mo, yy = _MONTH_MAP[m.group(1)], int(m.group(2))
        y = (2000 + yy) if yy <= (ref_ym[0] % 100) + 1 else (1900 + yy)
        return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    # Bare YYYY
    m = re.match(r"^(\d{4})$", s)
    if m:
        y = int(m.group(1))
        if 1950 <= y <= ref_ym[0] + 1:
            mo = 12 if is_end else 1
            return min(y * 12 + mo, ref_ym[0] * 12 + ref_ym[1])

    return None


def compute_years_of_experience(employment_history: List[Dict[str, Any]]) -> float:
    """Compute total verified years of experience by merging overlapping date intervals."""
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
    # Match two-letter US state abbreviation as a standalone token (e.g. 'Lafayette, LA' or 'Austin, TX 78701')
    for m in re.finditer(r"\b([A-Z]{2})\b", s):
        if m.group(1) in _US_STATES:
            return True
    return False


def _strip_scratchpad(text: str) -> str:
    """Remove accidental LLM chain-of-thought or self-correction fragments from output strings."""
    s = (text or "").strip()
    s = re.split(r"(?:->\s*wait\b|—\s*let's\s+output\b|\blet's\s+output\b|\bwait\s+keep\s+concise\b)", s, maxsplit=1, flags=re.IGNORECASE)[0]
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
    # Compute verified experience years first so Gate 1 provisional degree scoring can use it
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
        else:  # Partially demonstrated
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

    # Deterministic score totals
    required_score = sum(item["score_awarded"] for item in aligned_evals if item["dimension_type"] == "Required")
    preferred_score = sum(item["score_awarded"] for item in aligned_evals if item["dimension_type"] == "Preferred")
    total_score = required_score + preferred_score
    evaluation_data["required_score"] = required_score
    evaluation_data["preferred_score"] = preferred_score
    evaluation_data["total_score"] = total_score

    # Deterministic Gate 1 status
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

    # Deterministic Recommendation Tier & Assessment Label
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

    # Deterministic experience years & location hierarchy
    evaluation_data["years_of_experience"] = compute_years_of_experience(evaluation_data.get("employment_history", []))
    stated_loc, loc_src, in_us = resolve_location_hierarchy(evaluation_data)
    evaluation_data["stated_location"] = stated_loc
    evaluation_data["location_source"] = loc_src
    evaluation_data["in_us"] = in_us
    evaluation_data["other_locations_noted"] = build_other_locations_noted(evaluation_data)

    if not evaluation_data.get("candidate_name"):
        evaluation_data["candidate_name"] = package["package_name"]

    # Attach package discovery & location metadata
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


def process_candidate(
    model: genai.GenerativeModel,
    package: Dict[str, Any],
    run_id: str,
    rubric: ExtractedRequirements,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Extract text from a candidate package (with multimodal PDF fallback) and evaluate via Gemini.

    Returns (evaluation_data, failure_record).
    """
    pkg_label = package["folder_rel_path"]
    logger.info("Extracting text from package: %s (%d file(s))", pkg_label, len(package["files"]))
    resume_text, unreadable_files, fallback_pdfs = extract_package_text(package)

    pdf_parts: List[Dict[str, Any]] = []
    for fpath, rel_path in fallback_pdfs:
        try:
            with open(fpath, "rb") as pf:
                pdf_bytes = pf.read()
            if pdf_bytes:
                pdf_parts.append({"mime_type": "application/pdf", "data": pdf_bytes})
                logger.info("Using multimodal PDF fallback for %s (%d bytes)", rel_path, len(pdf_bytes))
            else:
                unreadable_files.append(f"{rel_path} (0-byte PDF)")
        except Exception as pdf_err:
            unreadable_files.append(f"{rel_path} (PDF read error: {pdf_err})")

    if not resume_text.strip() and not pdf_parts:
        logger.warning("Extracted text is empty/unreadable for package %s.", pkg_label)
        return None, {
            "package_id": package["package_id"],
            "package_name": package["package_name"],
            "folder_rel_path": package["folder_rel_path"],
            "folder_uri": package["folder_uri"],
            "file_rel_paths": package["file_rel_paths"],
            "reason": "All files in package were empty, image-only/scanned, or unreadable.",
            "unreadable_files": unreadable_files,
        }

    prompt_text = (
        "Please evaluate the following candidate application package against the approved rubric:\n\n"
        f"=== CANDIDATE APPLICATION PACKAGE (Folder: {pkg_label}) ===\n"
        f"{resume_text if resume_text.strip() else '[See attached PDF document(s) for full application text]'}\n"
        "=== END OF APPLICATION PACKAGE ==="
    )
    contents: Any = [prompt_text] + pdf_parts if pdf_parts else prompt_text

    max_retries = 3
    backoff_factor = 10.0

    for attempt in range(1, max_retries + 1):
        try:
            logger.info("Evaluating %s via Gemini (Attempt %d/%d)...", pkg_label, attempt, max_retries)
            response = model.generate_content(contents, request_options={"timeout": 120.0})
            response_text = response.text.strip()

            candidate_eval = CandidateEvaluation.model_validate_json(response_text)
            eval_data = _normalize_evaluation_record(
                candidate_eval.model_dump(), package, unreadable_files, run_id, rubric
            )

            logger.info(
                "Evaluation complete for %s. Score: %d/100 | Min Quals: %s | Label: %s",
                eval_data["candidate_name"],
                eval_data["total_score"],
                eval_data["minimum_qualifications_status"],
                eval_data["assessment_label"],
            )
            return eval_data, None

        except (api_exceptions.ResourceExhausted, api_exceptions.DeadlineExceeded) as api_err:
            wait_time = backoff_factor * attempt
            logger.warning("API limit/timeout for %s (%s). Sleeping %ds...", pkg_label, type(api_err).__name__, wait_time)
            time.sleep(wait_time)

        except pydantic.ValidationError as ve:
            logger.warning("Pydantic Validation Error for %s (Attempt %d/%d): %s", pkg_label, attempt, max_retries, ve)
            if attempt == max_retries:
                break
            time.sleep(5.0)

        except Exception as e:
            logger.error("Error evaluating %s (Attempt %d/%d): %s", pkg_label, attempt, max_retries, e)
            if attempt == max_retries:
                break
            time.sleep(5.0)

    return None, {
        "package_id": package["package_id"],
        "package_name": package["package_name"],
        "folder_rel_path": package["folder_rel_path"],
        "folder_uri": package["folder_uri"],
        "file_rel_paths": package["file_rel_paths"],
        "reason": f"Evaluation failed after {max_retries} attempts.",
        "unreadable_files": unreadable_files,
    }


# ==============================================================================
# HTML REPORT GENERATOR
# ==============================================================================

def _esc(val: Any) -> str:
    """Safely HTML-escape any value."""
    return html_lib.escape(str(val if val is not None else ""), quote=True)


def generate_html_report(
    evaluations: List[Dict[str, Any]],
    job_title: str,
    output_path: str,
    rubric: Optional[ExtractedRequirements] = None,
    flagged_packages: Optional[List[Dict[str, Any]]] = None,
    run_meta: Optional[Dict[str, Any]] = None,
) -> None:
    """Generate a self-contained, interactive HTML Evidence Review & Ranking Dashboard."""
    flagged_packages = flagged_packages or []
    run_meta = run_meta or {}
    evaluations = list(evaluations)
    sort_evaluations(evaluations)

    total_candidates = len(evaluations)
    highly_recommended = sum(1 for c in evaluations if c.get("interview_recommendation") == "Highly Recommended")
    recommended = sum(1 for c in evaluations if c.get("interview_recommendation") == "Recommended")
    needs_review_cnt = sum(1 for c in evaluations if c.get("interview_recommendation") == "Needs Review" or (c.get("interview_recommendation") not in {"Highly Recommended", "Recommended", "Do Not Interview"} and c.get("minimum_qualifications_status") == "Needs review"))
    reject_count = sum(1 for c in evaluations if c.get("interview_recommendation") == "Do Not Interview")
    avg_score = sum(c.get("total_score", 0) for c in evaluations) / total_candidates if total_candidates > 0 else 0.0

    # Rubric summary HTML
    rubric_html = ""
    if rubric:
        req_items = "".join(
            f"<li><strong>{_esc(d.name)}</strong> ({d.max_points} pts): {_esc(d.description)}</li>"
            for d in rubric.required_dimensions
        )
        pref_items = "".join(
            f"<li><strong>{_esc(d.name)}</strong> ({d.max_points} pts): {_esc(d.description)}</li>"
            for d in rubric.preferred_dimensions
        )
        rubric_html = f"""
        <details class="dashboard-section" style="padding: 1rem 1.5rem;">
            <summary style="cursor: pointer; font-weight: 700; color: var(--secondary-color); font-size: 1rem;">
                Approved Scoring Rubric ({len(rubric.required_dimensions)} Required = 60 pts, {len(rubric.preferred_dimensions)} Preferred = 40 pts) — Click to Expand
            </summary>
            <div class="grid-2" style="margin-top: 1rem; margin-bottom: 0;">
                <div class="card-sub-box">
                    <h4>Gate 1: Required Qualifications (60 pts)</h4>
                    <ul style="padding-left: 1.25rem; font-size: 0.85rem; color: var(--text-main);">{req_items}</ul>
                </div>
                <div class="card-sub-box">
                    <h4>Preferred Qualifications (40 pts)</h4>
                    <ul style="padding-left: 1.25rem; font-size: 0.85rem; color: var(--text-main);">{pref_items}</ul>
                </div>
            </div>
        </details>
        """

    meta_line = ""
    if run_meta:
        jd_name = _esc(os.path.basename(run_meta.get("job_description", "")))
        folder_root = _esc(run_meta.get("applications_folder", ""))
        run_id = _esc(run_meta.get("run_id", ""))
        model_used = _esc(run_meta.get("model", ""))
        ts = _esc(run_meta.get("timestamp", ""))
        meta_line = (
            f'<div style="font-size: 0.8rem; opacity: 0.85; margin-top: 0.5rem;">'
            f'Run ID: <code>{run_id}</code> | Job Description: <strong>{jd_name}</strong> | '
            f'Folder: <code>{folder_root}</code> | Model: <code>{model_used}</code> | Generated: {ts}'
            f'</div>'
        )

    html_parts: List[str] = [f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>IRI — {_esc(job_title)} Applicant Evidence & Ranking Dashboard</title>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800&display=swap" rel="stylesheet">
    <style>
        :root {{
            --primary-color: #9E1B32;
            --primary-light: #F9EBEF;
            --primary-dark: #701020;
            --secondary-color: #2D3748;
            --bg-color: #F7FAFC;
            --card-bg: #FFFFFF;
            --text-main: #1A202C;
            --text-muted: #718096;
            --success: #2F855A;
            --success-light: #EBF8F2;
            --warning: #B7791F;
            --warning-light: #FEFCBF;
            --danger: #C53030;
            --danger-light: #FFF5F5;
            --info: #2B6CB0;
            --info-light: #EBF8FF;
            --border-color: #E2E8F0;
        }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
            background-color: var(--bg-color);
            color: var(--text-main);
            line-height: 1.5;
            padding: 2rem 1rem;
        }}
        .container {{ max-width: 1480px; margin: 0 auto; }}
        header {{
            background: linear-gradient(135deg, var(--primary-dark) 0%, var(--primary-color) 100%);
            color: white; padding: 2rem 2.5rem; border-radius: 12px;
            box-shadow: 0 4px 10px rgba(0,0,0,0.08); margin-bottom: 1.5rem;
        }}
        .header-tag {{
            display: inline-block; background: rgba(255, 255, 255, 0.2);
            padding: 0.25rem 0.75rem; border-radius: 999px;
            font-size: 0.75rem; font-weight: 600; text-transform: uppercase;
            letter-spacing: 0.05em; margin-bottom: 0.6rem;
        }}
        h1 {{ font-size: 2rem; font-weight: 800; margin-bottom: 0.35rem; letter-spacing: -0.02em; }}
        .subheader {{ font-size: 1.05rem; font-weight: 400; opacity: 0.95; }}
        .notice-banner {{
            background: #EDF2F7; border-left: 4px solid var(--secondary-color);
            padding: 0.85rem 1.25rem; border-radius: 6px; font-size: 0.85rem;
            color: var(--secondary-color); margin-bottom: 1.5rem;
        }}
        .stats-grid {{
            display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
            gap: 1.25rem; margin-bottom: 1.5rem;
        }}
        .stat-card {{
            background: var(--card-bg); border-radius: 10px; padding: 1.25rem 1.5rem;
            border: 1px solid var(--border-color); display: flex;
            align-items: center; justify-content: space-between;
        }}
        .stat-info h3 {{
            font-size: 0.78rem; font-weight: 600; text-transform: uppercase;
            letter-spacing: 0.05em; color: var(--text-muted); margin-bottom: 0.2rem;
        }}
        .stat-info .stat-val {{ font-size: 1.85rem; font-weight: 800; color: var(--secondary-color); }}
        .stat-icon {{ width: 44px; height: 44px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 1.2rem; }}
        .icon-total {{ background: var(--info-light); color: var(--info); }}
        .icon-hrec {{ background: var(--success-light); color: var(--success); }}
        .icon-rec {{ background: var(--warning-light); color: var(--warning); }}
        .icon-avg {{ background: var(--primary-light); color: var(--primary-color); }}
        .controls-row {{
            display: flex; justify-content: space-between; align-items: center;
            margin-bottom: 1.25rem; flex-wrap: wrap; gap: 0.75rem;
        }}
        .filter-tabs {{ display: flex; gap: 0.45rem; flex-wrap: wrap; }}
        .tab-btn {{
            background: white; border: 1px solid var(--border-color); padding: 0.45rem 0.9rem;
            border-radius: 8px; font-weight: 600; font-size: 0.82rem; color: var(--text-muted);
            cursor: pointer; transition: all 0.15s ease;
        }}
        .tab-btn:hover {{ border-color: var(--primary-color); color: var(--primary-color); }}
        .tab-btn.active {{ background-color: var(--primary-color); color: white; border-color: var(--primary-color); }}
        .search-export {{ display: flex; gap: 0.5rem; align-items: center; }}
        .search-input {{
            padding: 0.45rem 0.85rem; border: 1px solid var(--border-color);
            border-radius: 8px; font-size: 0.85rem; min-width: 240px;
        }}
        .dashboard-section {{
            background: var(--card-bg); border-radius: 12px; border: 1px solid var(--border-color);
            box-shadow: 0 2px 4px rgba(0,0,0,0.02); overflow: hidden; margin-bottom: 1.5rem;
        }}
        .section-header {{ padding: 1.25rem 1.5rem; border-bottom: 1px solid var(--border-color); font-weight: 700; font-size: 1.15rem; color: var(--secondary-color); }}
        .table-responsive {{ overflow-x: auto; }}
        table {{ width: 100%; border-collapse: collapse; text-align: left; font-size: 0.88rem; }}
        th {{
            background-color: #F8FAFC; color: var(--text-muted); font-weight: 600;
            padding: 0.85rem 1rem; border-bottom: 2px solid var(--border-color);
            text-transform: uppercase; font-size: 0.73rem; letter-spacing: 0.05em;
        }}
        td {{ padding: 0.85rem 1rem; border-bottom: 1px solid var(--border-color); vertical-align: middle; }}
        tr.candidate-row {{ transition: background-color 0.15s ease; cursor: pointer; }}
        tr.candidate-row:hover {{ background-color: #F7FAFC; }}
        .badge {{ display: inline-block; padding: 0.22rem 0.55rem; border-radius: 999px; font-size: 0.73rem; font-weight: 700; }}
        .badge-success {{ background-color: var(--success-light); color: var(--success); }}
        .badge-warning {{ background-color: var(--warning-light); color: var(--warning); }}
        .badge-danger {{ background-color: var(--danger-light); color: var(--danger); }}
        .badge-info {{ background-color: var(--info-light); color: var(--info); }}
        .score-circle {{
            width: 38px; height: 38px; border-radius: 50%; display: flex;
            align-items: center; justify-content: center; font-weight: 700; font-size: 0.92rem;
        }}
        .score-high {{ background-color: var(--success-light); color: var(--success); border: 2px solid var(--success); }}
        .score-med {{ background-color: var(--warning-light); color: var(--warning); border: 2px solid var(--warning); }}
        .score-low {{ background-color: var(--danger-light); color: var(--danger); border: 2px solid var(--danger); }}
        .folder-link {{
            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
            font-size: 0.76rem; color: var(--info); text-decoration: none; word-break: break-all;
        }}
        .folder-link:hover {{ text-decoration: underline; }}
        .candidate-card {{
            background: white; border: 1px solid var(--border-color); border-radius: 12px;
            margin-bottom: 1.25rem; overflow: hidden;
        }}
        .card-header-clickable {{
            padding: 1.25rem 1.5rem; background: #FFFFFF; display: flex; justify-content: space-between;
            align-items: center; cursor: pointer; user-select: none;
        }}
        .card-header-clickable:hover {{ background-color: #FAFBFD; }}
        .card-header-title {{ display: flex; align-items: center; gap: 1rem; }}
        .card-header-title h2 {{ font-size: 1.15rem; font-weight: 700; color: var(--secondary-color); }}
        .expand-icon {{ font-size: 1.2rem; color: var(--text-muted); transition: transform 0.2s ease; }}
        .candidate-card.active .expand-icon {{ transform: rotate(180deg); }}
        .card-content {{ display: none; padding: 1.5rem; border-top: 1px solid var(--border-color); background-color: #FCFDFE; }}
        .candidate-card.active .card-content {{ display: block; }}
        .grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 1.25rem; margin-bottom: 1.25rem; }}
        .card-sub-box {{ background: white; border: 1px solid var(--border-color); border-radius: 8px; padding: 1.15rem; }}
        .card-sub-box h4 {{
            font-size: 0.85rem; font-weight: 700; color: var(--secondary-color); margin-bottom: 0.65rem;
            text-transform: uppercase; letter-spacing: 0.05em; border-bottom: 1px solid var(--border-color); padding-bottom: 0.4rem;
        }}
        .text-justification {{ font-size: 0.83rem; color: var(--text-muted); line-height: 1.45; }}
        .list-items li {{ list-style: none; padding-left: 1.35rem; position: relative; font-size: 0.84rem; margin-bottom: 0.45rem; }}
        .list-items-strength li::before {{ content: "✓"; position: absolute; left: 0; color: var(--success); font-weight: bold; }}
        .list-items-gaps li::before {{ content: "⚠"; position: absolute; left: 0; color: var(--danger); font-weight: bold; }}
        .list-items-q li::before {{ content: "?"; position: absolute; left: 0; color: var(--info); font-weight: bold; }}
        .score-matrix-table {{ width: 100%; font-size: 0.8rem; margin-top: 0.4rem; }}
        .score-matrix-table th {{ background-color: #F8FAFC; padding: 0.45rem 0.65rem; border-bottom: 1px solid var(--border-color); }}
        .score-matrix-table td {{ padding: 0.45rem 0.65rem; border-bottom: 1px solid #EDF2F7; }}
        .score-bar-bg {{ width: 100%; background-color: #EDF2F7; height: 6px; border-radius: 999px; overflow: hidden; margin-top: 4px; }}
        .score-bar-fill {{ background-color: var(--primary-color); height: 100%; }}
        code {{ background: rgba(0,0,0,0.08); padding: 0.1rem 0.35rem; border-radius: 4px; font-size: 0.82em; }}
    </style>
</head>
<body>
<div class="container">
    <header>
        <span class="header-tag">University of Louisiana at Lafayette — IRI</span>
        <h1>Applicant Evidence Review & Candidate Rankings</h1>
        <div class="subheader">{_esc(job_title)} Position</div>
        {meta_line}
    </header>

    <div class="notice-banner">
        <strong>Committee Review Notice:</strong> Scores and assessment labels organize rubric-grounded evidence from submitted materials.
        Human hiring officials make all interview, hold, and disposition decisions.
    </div>

    <div class="stats-grid">
        <div class="stat-card">
            <div class="stat-info"><h3>Total Evaluated</h3><div class="stat-val">{total_candidates}</div></div>
            <div class="stat-icon icon-total">👥</div>
        </div>
        <div class="stat-card">
            <div class="stat-info"><h3>Highly Recommended</h3><div class="stat-val" style="color: var(--success);">{highly_recommended}</div></div>
            <div class="stat-icon icon-hrec">🟢</div>
        </div>
        <div class="stat-card">
            <div class="stat-info"><h3>Recommended</h3><div class="stat-val" style="color: var(--warning);">{recommended}</div></div>
            <div class="stat-icon icon-rec">🟡</div>
        </div>
        <div class="stat-card">
            <div class="stat-info"><h3>Needs Review</h3><div class="stat-val" style="color: var(--info);">{needs_review_cnt}</div></div>
            <div class="stat-icon icon-total">🔍</div>
        </div>
        <div class="stat-card">
            <div class="stat-info"><h3>Average Score</h3><div class="stat-val">{avg_score:.1f}</div></div>
            <div class="stat-icon icon-avg">📈</div>
        </div>
    </div>

    {rubric_html}

    <div class="controls-row">
        <div class="filter-tabs">
            <button class="tab-btn active" onclick="filterCandidates('all', this)">All ({total_candidates})</button>
            <button class="tab-btn" onclick="filterCandidates('highly', this)">Highly Recommended ({highly_recommended})</button>
            <button class="tab-btn" onclick="filterCandidates('recommended', this)">Recommended ({recommended})</button>
            <button class="tab-btn" onclick="filterCandidates('review', this)">Needs Review ({needs_review_cnt})</button>
            <button class="tab-btn" onclick="filterCandidates('reject', this)">Do Not Interview ({reject_count})</button>
        </div>
        <div class="search-export">
            <input type="text" id="search-box" class="search-input" placeholder="Search name, folder, or location..." oninput="applySearch()">
            <button class="tab-btn" onclick="exportTableCSV()">Export CSV</button>
        </div>
    </div>

    <div class="dashboard-section">
        <div class="section-header">Candidate Ranking & Evidence Matrix</div>
        <div class="table-responsive">
            <table id="ranking-table">
                <thead>
                    <tr>
                        <th style="width: 55px; text-align: center;">Rank</th>
                        <th>Candidate</th>
                        <th>Package Folder Location</th>
                        <th>Stated Geographic Location</th>
                        <th style="text-align: center;">Min Quals</th>
                        <th style="text-align: center;">Score (100)</th>
                        <th>Assessment / Recommendation</th>
                        <th>Executive Reasoning</th>
                    </tr>
                </thead>
                <tbody id="candidate-table-body">
"""]

    dossier_parts: List[str] = []

    for rank, candidate in enumerate(evaluations, 1):
        pkg_id = _esc(candidate.get("package_id") or f"rank_{rank}")
        name = _esc(candidate.get("candidate_name", "Unknown"))
        applicant_id = _esc(candidate.get("applicant_id", ""))
        folder_rel = _esc(candidate.get("folder_rel_path", "N/A"))
        folder_uri = _esc(candidate.get("folder_uri", "#"))

        rec = candidate.get("interview_recommendation", "Do Not Interview")
        label = _esc(candidate.get("assessment_label", rec))
        tot_score = int(candidate.get("total_score", 0))
        yrs = float(candidate.get("years_of_experience", 0.0))
        reasoning = _esc(candidate.get("reasoning_for_recommendation", "No reasoning provided."))
        summary = _esc(candidate.get("overall_evaluation_summary", "No summary provided."))

        # Support both v3 (stated_location) and v2 (location) JSON fields
        stated_loc = candidate.get("stated_location") or candidate.get("location") or "Not stated"
        loc_source = candidate.get("location_source", "Not stated")
        other_locs = candidate.get("other_locations_noted", "None")
        in_us = bool(candidate.get("in_us", False))

        min_status = candidate.get("minimum_qualifications_status") or (
            "Met" if candidate.get("meets_minimum_requirements") else "Not demonstrated"
        )

        if rec == "Highly Recommended":
            rec_class = "highly"
            rec_badge = '<span class="badge badge-success">Highly Recommended</span>'
            score_class = "score-high"
        elif rec == "Recommended":
            rec_class = "recommended"
            rec_badge = '<span class="badge badge-warning">Recommended</span>'
            score_class = "score-med"
        elif rec == "Needs Review" or min_status == "Needs review":
            rec_class = "review"
            rec_badge = '<span class="badge badge-info">Needs Review</span>'
            score_class = "score-med"
        else:
            rec_class = "reject"
            rec_badge = '<span class="badge badge-danger">Do Not Interview</span>'
            score_class = "score-low"

        if min_status == "Met":
            min_badge = '<span class="badge badge-success">Met</span>'
        elif min_status == "Needs review":
            min_badge = '<span class="badge badge-info">Needs review</span>'
        else:
            min_badge = '<span class="badge badge-danger">Not demonstrated</span>'

        if stated_loc not in ("Not stated", "Unknown/Not specified on resume", ""):
            loc_badge_class = "badge-success" if in_us else "badge-warning"
            loc_prefix = "🇺🇸 " if in_us else "📍 "
            loc_html = (
                f'<span class="badge {loc_badge_class}">{loc_prefix}{_esc(stated_loc)}</span>'
                f'<div style="font-size:0.72rem;color:var(--text-muted);margin-top:2px;">Source: {_esc(loc_source)}</div>'
            )
        else:
            loc_html = '<span class="badge badge-danger">Not stated</span>'
            if other_locs and other_locs != "None":
                loc_html += f'<div style="font-size:0.72rem;color:var(--text-muted);margin-top:2px;">Other: {_esc(other_locs)}</div>'

        search_blob = _esc(f"{name} {applicant_id} {folder_rel} {stated_loc} {other_locs}".lower())
        id_sub = f'<div style="font-size:0.72rem;color:var(--text-muted);">ID: {applicant_id}</div>' if applicant_id else ""

        html_parts.append(f"""
                    <tr class="candidate-row {rec_class}" data-search="{search_blob}" onclick="expandCandidateCard('{pkg_id}')">
                        <td style="text-align: center; font-weight: 700;">{rank}</td>
                        <td><strong>{name}</strong>{id_sub}</td>
                        <td><a class="folder-link" href="{folder_uri}" onclick="event.stopPropagation();" title="Open folder">{folder_rel}</a></td>
                        <td>{loc_html}</td>
                        <td style="text-align: center;">{min_badge}</td>
                        <td style="text-align: center;"><div class="score-circle {score_class}" style="margin: 0 auto;">{tot_score}</div></td>
                        <td>{rec_badge}<div style="font-size:0.73rem;color:var(--text-muted);margin-top:3px;">{label}</div></td>
                        <td style="font-size: 0.8rem; color: var(--text-muted);">{reasoning}</td>
                    </tr>
        """)

        # Build Dossier Card
        req_evals = [e for e in candidate.get("evaluations", []) if e.get("dimension_type") == "Required"]
        pref_evals = [e for e in candidate.get("evaluations", []) if e.get("dimension_type") == "Preferred"]

        def _score_rows(items: List[Dict[str, Any]], bar_color: str) -> str:
            rows = []
            for e in items:
                d_name = _esc(e.get("dimension_name", "Dimension"))
                f_status = _esc(e.get("finding_status", "Met" if e.get("met") else "Not demonstrated"))
                sc = int(e.get("score_awarded", 0))
                mx = max(1, int(e.get("max_points", 1)))
                pct = min(100, (sc / mx) * 100)
                rows.append(
                    f"<tr><td><div>{d_name} <span style='font-size:0.72rem;color:var(--text-muted);'>({f_status})</span></div>"
                    f"<div class='score-bar-bg'><div class='score-bar-fill' style='width:{pct}%;background-color:{bar_color};'></div></div></td>"
                    f"<td style='text-align:center;font-weight:700;'>{sc}/{mx}</td></tr>"
                )
            return "".join(rows)

        req_rows_html = _score_rows(req_evals, "var(--primary-color)")
        pref_rows_html = _score_rows(pref_evals, "var(--secondary-color)")

        audit_rows_html = ""
        for e in candidate.get("evaluations", []):
            d_name = _esc(e.get("dimension_name", "Dimension"))
            e_type = _esc(e.get("dimension_type", "Required"))
            f_status = _esc(e.get("finding_status", "Met" if e.get("met") else "Not demonstrated"))
            sc = int(e.get("score_awarded", 0))
            mx = int(e.get("max_points", 1))
            just = _esc(e.get("justification", ""))
            cit = _esc(e.get("citation", "Not cited"))
            audit_rows_html += (
                f"<tr><td><strong>{d_name}</strong><div style='font-size:0.72rem;color:var(--text-muted);'>{e_type} · {f_status}</div></td>"
                f"<td style='text-align:center;font-weight:700;'>{sc}/{mx}</td>"
                f"<td class='text-justification'>{just}<div style='font-size:0.74rem;color:var(--info);margin-top:2px;'>Citation: {cit}</div></td></tr>"
            )

        file_links = "".join(
            f'<li><a class="folder-link" href="{_esc(uri)}">{_esc(rel)}</a></li>'
            for rel, uri in zip(candidate.get("file_rel_paths", []), candidate.get("file_uris", []))
        ) or f'<li><a class="folder-link" href="{folder_uri}">{folder_rel}</a></li>'

        strengths_html = "".join(f"<li>{_esc(s)}</li>" for s in candidate.get("key_strengths", [])) or "<li>None highlighted.</li>"
        gaps_html = "".join(f"<li>{_esc(g)}</li>" for g in candidate.get("gaps_or_weaknesses", [])) or "<li>No critical gaps identified.</li>"
        missing_html = "".join(f"<li>{_esc(m)}</li>" for m in candidate.get("missing_information", [])) or "<li>No missing items flagged.</li>"
        questions_html = "".join(f"<li>{_esc(q)}</li>" for q in candidate.get("interview_questions", [])) or "<li>No verification questions generated.</li>"

        deg = candidate.get("degree_analysis", {})
        deg_status = _esc(deg.get("finding_status", "Met" if deg.get("met") else "Not demonstrated"))
        deg_just = _esc(deg.get("justification", ""))
        deg_cit = _esc(deg.get("citation", "Not cited"))

        dossier_parts.append(f"""
        <div class="candidate-card {rec_class}" id="card-{pkg_id}" data-search="{search_blob}">
            <div class="card-header-clickable" onclick="toggleCard('{pkg_id}')">
                <div class="card-header-title">
                    <div class="score-circle {score_class}">{tot_score}</div>
                    <div>
                        <h2>#{rank} — {name}</h2>
                        <div style="font-size: 0.8rem; color: var(--text-muted); margin-top: 0.2rem; display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center;">
                            <span>Min Quals: {min_badge}</span> |
                            <span>{yrs:.1f} yrs exp</span> |
                            <span>Location: <strong>{_esc(stated_loc)}</strong></span> |
                            <span>Folder: <code>{folder_rel}</code></span>
                        </div>
                    </div>
                </div>
                <div style="display: flex; align-items: center; gap: 1rem;">
                    {rec_badge}
                    <div class="expand-icon">▼</div>
                </div>
            </div>

            <div class="card-content">
                <div class="grid-2">
                    <div class="card-sub-box">
                        <h4>Overall Evaluation Summary & Package Location</h4>
                        <p style="font-size: 0.85rem; margin-bottom: 0.75rem;">{summary}</p>
                        <p style="font-size: 0.84rem; font-weight: 600; border-top: 1px dashed var(--border-color); padding-top: 0.5rem; margin-bottom: 0.75rem;">
                            Assessment: <span style="font-weight: 500; color: var(--text-muted);">{label} — "{reasoning}"</span>
                        </p>
                        <div style="font-size: 0.8rem; border-top: 1px dashed var(--border-color); padding-top: 0.5rem;">
                            <strong>Package Folder:</strong> <a class="folder-link" href="{folder_uri}">{folder_rel}</a>
                            <ul style="padding-left: 1.2rem; margin-top: 0.3rem;">{file_links}</ul>
                        </div>
                    </div>

                    <div class="card-sub-box">
                        <h4>Rubric Scoring Breakdown</h4>
                        <table class="score-matrix-table">
                            <thead><tr><th>Required Qualifications (60)</th><th style="width:75px;text-align:center;">Score</th></tr></thead>
                            <tbody>{req_rows_html}</tbody>
                        </table>
                        <table class="score-matrix-table" style="margin-top: 0.85rem;">
                            <thead><tr><th>Preferred Qualifications (40)</th><th style="width:75px;text-align:center;">Score</th></tr></thead>
                            <tbody>{pref_rows_html}</tbody>
                        </table>
                    </div>
                </div>

                <div class="grid-2">
                    <div class="card-sub-box">
                        <h4 style="color: var(--success);">Key Supporting Evidence</h4>
                        <ul class="list-items list-items-strength">{strengths_html}</ul>
                    </div>
                    <div class="card-sub-box">
                        <h4 style="color: var(--danger);">Gaps & Missing Information</h4>
                        <ul class="list-items list-items-gaps">{gaps_html}</ul>
                        <h4 style="color: var(--warning); margin-top: 0.75rem;">Missing / Unverified Items</h4>
                        <ul class="list-items list-items-gaps">{missing_html}</ul>
                    </div>
                </div>

                <div class="grid-2">
                    <div class="card-sub-box">
                        <h4>Suggested Interview Verification Questions</h4>
                        <ul class="list-items list-items-q">{questions_html}</ul>
                    </div>
                    <div class="card-sub-box">
                        <h4>Location & Academic Verification</h4>
                        <table class="score-matrix-table">
                            <tbody>
                                <tr>
                                    <td><strong>Stated Location</strong></td>
                                    <td><strong>{_esc(stated_loc)}</strong> (Source: {_esc(loc_source)}, US Verified: {"Yes" if in_us else "No"})<div class="text-justification">Other locations noted: {_esc(other_locs)}</div></td>
                                </tr>
                                <tr>
                                    <td><strong>Degree Analysis</strong></td>
                                    <td><strong>{deg_status}</strong><div class="text-justification">{deg_just}</div><div style="font-size:0.74rem;color:var(--info);">Citation: {deg_cit}</div></td>
                                </tr>
                            </tbody>
                        </table>
                    </div>
                </div>

                <div class="card-sub-box">
                    <h4>Detailed Qualification Audit Log (With Citations)</h4>
                    <div class="table-responsive">
                        <table class="score-matrix-table">
                            <thead><tr><th style="width:230px;">Dimension</th><th style="width:75px;text-align:center;">Score</th><th>Evidence Justification & Citation</th></tr></thead>
                            <tbody>{audit_rows_html}</tbody>
                        </table>
                    </div>
                </div>
            </div>
        </div>
        """)

    html_parts.append("""
                </tbody>
            </table>
        </div>
    </div>

    <div class="candidate-detail-section">
        <h3 style="font-size: 1.2rem; font-weight: 700; margin-bottom: 1rem; color: var(--secondary-color);">Detailed Candidate Dossiers (Click to Expand)</h3>
    """)
    html_parts.extend(dossier_parts)
    html_parts.append("</div>")

    if flagged_packages:
        flagged_rows = "".join(
            f"<tr><td><strong>{_esc(fp.get('package_name'))}</strong></td>"
            f"<td><a class='folder-link' href='{_esc(fp.get('folder_uri', '#'))}'>{_esc(fp.get('folder_rel_path'))}</a></td>"
            f"<td style='color:var(--danger);font-size:0.84rem;'>{_esc(fp.get('reason'))}</td></tr>"
            for fp in flagged_packages
        )
        html_parts.append(f"""
        <div class="dashboard-section" style="margin-top: 2rem;">
            <div class="section-header" style="color: var(--danger);">Flagged / Unreadable Packages ({len(flagged_packages)})</div>
            <div class="table-responsive">
                <table>
                    <thead><tr><th>Package</th><th>Folder Location</th><th>Issue</th></tr></thead>
                    <tbody>{flagged_rows}</tbody>
                </table>
            </div>
        </div>
        """)

    html_parts.append("""
</div>
<script>
    let currentFilter = 'all';

    function filterCandidates(filter, btn) {
        currentFilter = filter;
        document.querySelectorAll('.filter-tabs .tab-btn').forEach(t => t.classList.remove('active'));
        if (btn) btn.classList.add('active');
        applyVisibility();
    }

    function applySearch() {
        applyVisibility();
    }

    function applyVisibility() {
        const q = (document.getElementById('search-box').value || '').toLowerCase().trim();
        document.querySelectorAll('.candidate-row').forEach(row => {
            const matchFilter = currentFilter === 'all' || row.classList.contains(currentFilter);
            const matchSearch = !q || (row.getAttribute('data-search') || '').includes(q);
            row.style.display = (matchFilter && matchSearch) ? 'table-row' : 'none';
        });
        document.querySelectorAll('.candidate-card').forEach(card => {
            const matchFilter = currentFilter === 'all' || card.classList.contains(currentFilter);
            const matchSearch = !q || (card.getAttribute('data-search') || '').includes(q);
            card.style.display = (matchFilter && matchSearch) ? 'block' : 'none';
        });
    }

    function toggleCard(id) {
        const card = document.getElementById('card-' + id);
        if (card) card.classList.toggle('active');
    }

    function expandCandidateCard(id) {
        const card = document.getElementById('card-' + id);
        if (card) {
            card.scrollIntoView({ behavior: 'smooth', block: 'center' });
            card.classList.add('active');
        }
    }

    function exportTableCSV() {
        const rows = Array.from(document.querySelectorAll('#ranking-table tr'))
            .filter(r => r.style.display !== 'none');
        const csv = rows.map(r => Array.from(r.querySelectorAll('th, td'))
            .map(c => '"' + c.innerText
                .replace(/[\\u{1F1E6}-\\u{1F1FF}\\u{1F300}-\\u{1FAFF}\\u{2600}-\\u{27BF}]/gu, '')
                .replace(/\\s+/g, ' ').trim().replace(/"/g, '""') + '"')
            .join(',')).join('\\n');
        const blob = new Blob(['\\uFEFF' + csv], { type: 'text/csv;charset=utf-8;' });
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = 'candidate_rankings.csv';
        a.click();
    }
</script>
</body>
</html>
""")

    with open(output_path, "w", encoding="utf-8") as f:
        f.write("".join(html_parts))
    logger.info("Successfully generated HTML Report at: %s", output_path)


def export_combined_applications(
    packages: List[Dict[str, Any]],
    job_title: str,
    req_path: str,
    output_path: str,
    extracted_cache: Optional[Dict[str, str]] = None,
) -> None:
    """Export all discovered applicant packages into a single structured text/markdown file for standalone LLM review."""
    extracted_cache = extracted_cache or {}
    sorted_pkgs = sorted(packages, key=lambda p: str(p.get("folder_rel_path", "")).lower())

    try:
        jd_text = extract_document_text(req_path).strip()
    except Exception as exc:
        jd_text = f"[Unable to extract job description: {exc}]"

    parts: List[str] = [
        f"# Consolidated Applicant Packages — {job_title}\n",
        f"- **Generated:** {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n",
        f"- **Job Description:** {os.path.basename(req_path)}\n",
        f"- **Total Applicant Packages:** {len(sorted_pkgs)}\n\n",
        "## Job Description\n\n",
        jd_text,
        "\n\n## Applicant Index\n\n",
    ]

    for idx, pkg in enumerate(sorted_pkgs, 1):
        files_str = ", ".join(pkg.get("file_rel_paths", []))
        parts.append(
            f"{idx}. **{pkg.get('package_name', 'Unknown')}** "
            f"(ID: `{pkg.get('applicant_id', 'N/A')}`) — `{pkg.get('folder_rel_path', '')}` [{files_str}]\n"
        )

    parts.append("\n---\n")

    for idx, pkg in enumerate(sorted_pkgs, 1):
        pkg_id = pkg.get("package_id", "")
        text = extracted_cache.get(pkg_id)
        if text is None:
            text, unreadable, fallback_pdfs = extract_package_text(pkg)
            if not text.strip() and fallback_pdfs:
                pdf_names = ", ".join(rel for _, rel in fallback_pdfs)
                text = f"[No embedded text extracted; image-only/scanned PDF(s): {pdf_names}]"
            elif not text.strip() and unreadable:
                text = f"[Unreadable/empty files: {', '.join(unreadable)}]"

        parts.append(
            f"\n================================================================================\n"
            f"APPLICANT {idx} OF {len(sorted_pkgs)}: {pkg.get('package_name', 'Unknown')} "
            f"(ID: {pkg.get('applicant_id', 'N/A')})\n"
            f"Folder: {pkg.get('folder_rel_path', '')}\n"
            f"Files: {', '.join(pkg.get('file_rel_paths', []))}\n"
            f"================================================================================\n\n"
            f"{text.strip() if text else '[No text extracted]'}\n"
        )

    with open(output_path, "w", encoding="utf-8") as out_f:
        out_f.write("".join(parts))
    logger.info("Saved combined applications file for standalone LLM review to: %s", output_path)


# ==============================================================================
# MAIN ENTRYPOINT
# ==============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Dynamic Applicant Evidence Review & Ranking System using Gemini."
    )
    parser.add_argument(
        "--folder", "-f",
        default=".",
        help="Path to the root folder containing applicant packages (supports nested subfolders)."
    )
    parser.add_argument(
        "--requirements", "-r",
        default=None,
        help="Path to the job description file (.docx/.pdf/.txt/.md). Auto-discovers in --folder if omitted."
    )
    parser.add_argument(
        "--rubric",
        default=None,
        help="Optional path to a pre-approved rubric JSON file. Auto-loads locked rubric per job description if omitted."
    )
    parser.add_argument(
        "--refresh-rubric",
        action="store_true",
        help="Force re-extraction of the rubric via Gemini even if a locked rubric JSON already exists."
    )
    parser.add_argument(
        "--api-key", "-k",
        default=None,
        help="Google Gemini API Key (optional if configured via env or local fallback)."
    )
    parser.add_argument(
        "--model", "-m",
        default="gemini-4-hydrogen",
        help="Gemini model identifier (default: gemini-4-hydrogen)."
    )
    parser.add_argument(
        "--output", "-o",
        default="candidate_ranking_report.html",
        help="Output path for the interactive HTML dashboard report."
    )
    parser.add_argument(
        "--json-output", "-j",
        default="candidate_evaluations.json",
        help="Output path for the structured JSON evaluation results."
    )
    parser.add_argument(
        "--combined-text-output",
        default=None,
        help="Output path for a single combined text/markdown file of all applicant packages (auto-named & timestamped if omitted)."
    )
    parser.add_argument(
        "--from-json",
        default=None,
        help="Regenerate the HTML report from an existing JSON evaluation file without calling Gemini."
    )
    parser.add_argument(
        "--job-title",
        default=None,
        help="Optional job title override (useful with --from-json)."
    )
    parser.add_argument(
        "--workers", "-w",
        type=int,
        default=5,
        help="Number of concurrent worker threads for evaluating applicants (default: 5)."
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="Optional seconds to sleep per worker before each API call (default: 0.0)."
    )
    args = parser.parse_args()

    run_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    # Fast path: Regenerate HTML report from existing JSON
    if args.from_json:
        if not os.path.isfile(args.from_json):
            logger.error("JSON file not found: %s", args.from_json)
            sys.exit(1)
        with open(args.from_json, "r", encoding="utf-8") as jf:
            evaluations = json.load(jf)
        rubric_obj = None
        if args.rubric and os.path.isfile(args.rubric):
            with open(args.rubric, "r", encoding="utf-8") as rf:
                rubric_obj = ExtractedRequirements(**json.load(rf))
        title = args.job_title or (rubric_obj.job_title if rubric_obj else "Evaluated Position")
        output_path = add_timestamp_to_path(args.output, run_timestamp)
        generate_html_report(evaluations, title, output_path, rubric=rubric_obj)
        print(f"HTML report regenerated from {args.from_json} -> {output_path}")
        return

    run_id = run_timestamp + "_" + uuid.uuid4().hex[:6]
    logger.info("Starting Applicant Evidence Review pipeline (Run ID: %s)...", run_id)

    target_folder = os.path.abspath(args.folder)
    if not os.path.isdir(target_folder):
        logger.error("Applications folder does not exist or is not a directory: %s", target_folder)
        sys.exit(1)

    try:
        req_path = resolve_job_description(target_folder, args.requirements)
    except FileNotFoundError as fnf:
        logger.error("%s", fnf)
        sys.exit(1)

    logger.info("Applications Folder: %s", target_folder)
    logger.info("Job Description: %s", req_path)

    # Discover all applicant packages recursively
    packages = discover_candidate_packages(target_folder, req_path)
    if not packages:
        logger.error("No applicant documents (%s) found in: %s", ", ".join(sorted(SUPPORTED_DOC_EXTS)), target_folder)
        sys.exit(1)
    logger.info("Discovered %d applicant package(s) across folder tree.", len(packages))

    # Resolve locked rubric JSON path (auto-reuse existing locked rubric unless --refresh-rubric is set)
    try:
        api_key = resolve_api_key(args.api_key)
    except ValueError as ve:
        logger.error("%s", ve)
        sys.exit(1)
    genai.configure(api_key=api_key)

    jd_stem = sanitize_filename(Path(req_path).stem)
    default_locked_rubric = os.path.join(_current_dir, f"rubric_{jd_stem}.json")
    rubric_path_to_load = args.rubric or (default_locked_rubric if os.path.isfile(default_locked_rubric) else None)

    if rubric_path_to_load and not args.refresh_rubric:
        with open(rubric_path_to_load, "r", encoding="utf-8") as rf:
            rubric = normalize_rubric(ExtractedRequirements(**json.load(rf)))
        logger.info("Loaded locked rubric from %s for '%s'.", rubric_path_to_load, rubric.job_title)
    else:
        try:
            requirements_text = extract_document_text(req_path)
            logger.info("Extracted job description text (%d characters).", len(requirements_text))
        except Exception as e:
            logger.error("Failed to read job description: %s", e)
            sys.exit(1)

        try:
            rubric = extract_dynamic_rubric(requirements_text, api_key, args.model)
        except Exception as e:
            logger.critical("Rubric extraction failed: %s", e)
            sys.exit(1)

        rubric_filename = args.rubric or os.path.join(_current_dir, f"rubric_{sanitize_filename(rubric.job_title)}.json")
        with open(rubric_filename, "w", encoding="utf-8") as rf:
            json.dump(rubric.model_dump(), rf, indent=2, ensure_ascii=False)
        logger.info("Saved locked rubric for audit/reuse to: %s", rubric_filename)

    if args.job_title:
        rubric.job_title = args.job_title

    # Save system instructions for audit
    sys_instruction = build_candidate_evaluator_instruction(rubric)
    instr_filename = f"system_instructions_{sanitize_filename(rubric.job_title)}.txt"
    try:
        with open(instr_filename, "w", encoding="utf-8") as f:
            f.write(sys_instruction)
        logger.info("Saved system instructions for audit to: %s", instr_filename)
    except Exception as e:
        logger.warning("Failed to save audit system instructions: %s", e)

    # Configure evaluation model
    model = genai.GenerativeModel(
        model_name=args.model,
        system_instruction=sys_instruction,
        generation_config={
            "temperature": 0.0,
            "response_mime_type": "application/json",
            "response_schema": pydantic_to_gemini_schema(CandidateEvaluation),
        },
    )

    # Evaluate each applicant package concurrently
    evaluations: List[Dict[str, Any]] = []
    flagged_packages: List[Dict[str, Any]] = []
    max_workers = max(1, args.workers)
    total_pkgs = len(packages)
    logger.info("Evaluating %d applicant package(s) using %d worker thread(s)...", total_pkgs, max_workers)

    def _run_pkg(pkg_item: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        if args.delay > 0:
            time.sleep(args.delay)
        return process_candidate(model, pkg_item, run_id, rubric)

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_pkg = {executor.submit(_run_pkg, pkg): pkg for pkg in packages}
        for completed_count, future in enumerate(as_completed(future_to_pkg), 1):
            pkg = future_to_pkg[future]
            try:
                eval_result, failure_record = future.result()
            except Exception as exc:
                logger.error("Unhandled worker error for %s: %s", pkg["folder_rel_path"], exc)
                flagged_packages.append({
                    "package_id": pkg["package_id"],
                    "package_name": pkg["package_name"],
                    "folder_rel_path": pkg["folder_rel_path"],
                    "folder_uri": pkg["folder_uri"],
                    "file_rel_paths": pkg["file_rel_paths"],
                    "reason": f"Unhandled worker exception: {exc}",
                    "unreadable_files": [],
                })
                continue

            logger.info("=== Completed %d of %d (%s) ===", completed_count, total_pkgs, pkg["folder_rel_path"])
            if eval_result:
                evaluations.append(eval_result)
            elif failure_record:
                flagged_packages.append(failure_record)

    if not evaluations and not flagged_packages:
        logger.error("No packages were processed. Terminating.")
        sys.exit(1)

    # Rank candidates deterministically: tier_priority, -total_score, -required_score, candidate_name
    sort_evaluations(evaluations)

    json_output_path = add_timestamp_to_path(args.json_output, run_timestamp)
    html_output_path = add_timestamp_to_path(args.output, run_timestamp)
    combined_base = args.combined_text_output or f"all_applications_{sanitize_filename(rubric.job_title)}.md"
    combined_output_path = add_timestamp_to_path(combined_base, run_timestamp)

    # Save single combined file of all applications for standalone LLM review
    export_combined_applications(packages, rubric.job_title, req_path, combined_output_path)

    # Save JSON audit data
    with open(json_output_path, "w", encoding="utf-8") as jf:
        json.dump(evaluations, jf, indent=2, ensure_ascii=False)
    logger.info("Saved JSON evaluations to: %s", json_output_path)

    # Generate HTML report
    run_meta = {
        "run_id": run_id,
        "job_description": req_path,
        "applications_folder": target_folder,
        "model": args.model,
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    generate_html_report(
        evaluations,
        rubric.job_title,
        html_output_path,
        rubric=rubric,
        flagged_packages=flagged_packages,
        run_meta=run_meta,
    )

    # Print terminal summary
    print("\n" + "=" * 145)
    print(f"CANDIDATE RANKING SUMMARY — {rubric.job_title.upper()}")
    print("=" * 145)
    print(f"{'Rank':<5} | {'Candidate Name':<26} | {'Min Quals':<16} | {'Stated Location':<22} | {'Score':<5} | {'Folder Location'}")
    print("-" * 145)
    for r, c in enumerate(evaluations, 1):
        name = c.get("candidate_name", "Unknown")[:26]
        mq = c.get("minimum_qualifications_status", "N/A")[:16]
        loc = c.get("stated_location", "Not stated")[:22]
        sc = c.get("total_score", 0)
        fld = c.get("folder_rel_path", "")
        print(f"{r:<5} | {name:<26} | {mq:<16} | {loc:<22} | {sc:<5} | {fld}")
    print("=" * 145)
    print(f"Pipeline complete! HTML report saved to: {html_output_path}")
    print(f"Combined applications file saved to: {combined_output_path}\n")


if __name__ == "__main__":
    main()
