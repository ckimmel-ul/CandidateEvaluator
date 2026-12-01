# ==============================================================================
# File: CandidateEvaluator/candidate_evaluator.py
# Description: CLI entrypoint for the Applicant Evidence Review & Ranking System.
#              Core logic lives in the modular `evaluator` package:
#                - evaluator/schemas.py   (Pydantic & Gemini schemas)
#                - evaluator/config.py    (API key & path utilities)
#                - evaluator/documents.py (PDF/DOCX extraction & discovery)
#                - evaluator/scoring.py   (Deterministic scoring, experience & location)
#                - evaluator/llm.py       (Rubric & Gemini evaluation)
#                - evaluator/reporting.py (HTML dashboard & consolidated export)
# Version: 3.1.0
# ==============================================================================

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

# Dynamic virtual environment site-packages auto-resolution
_current_dir = os.path.dirname(os.path.abspath(__file__))
_venv_site_packages = os.path.join(os.path.dirname(_current_dir), ".venv", "Lib", "site-packages")
if os.path.exists(_venv_site_packages) and _venv_site_packages not in sys.path:
    sys.path.insert(0, _venv_site_packages)

import google.generativeai as genai

# Re-export package symbols for backward compatibility with existing scripts/tests
from evaluator import (  # noqa: E402
    SUPPORTED_DOC_EXTS,
    SUPPORTED_JD_EXTS,
    TIER_PRIORITY,
    CandidateEvaluation,
    DegreeAnalysis,
    EmploymentEntry,
    ExtractedRequirements,
    JobDimension,
    ObservedLocation,
    RequirementEvaluation,
    _normalize_evaluation_record,
    add_timestamp_to_path,
    build_candidate_evaluator_instruction,
    build_other_locations_noted,
    compute_years_of_experience,
    discover_candidate_packages,
    export_combined_applications,
    extract_document_text,
    extract_dynamic_rubric,
    extract_package_text,
    extract_pdf_text,
    generate_html_report,
    normalize_rubric,
    path_to_file_uri,
    process_candidate,
    pydantic_to_gemini_schema,
    resolve_api_key,
    resolve_job_description,
    resolve_location_hierarchy,
    sanitize_filename,
    sort_evaluations,
)

DEFAULT_RUN_DIR = os.path.join(_current_dir, "evaluations_run")
os.makedirs(DEFAULT_RUN_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(os.path.join(DEFAULT_RUN_DIR, "candidate_evaluator.log"), encoding="utf-8"),
    ],
)
logger = logging.getLogger("candidate_evaluator")


def _resolve_output_path(raw_path: str, timestamp: str) -> str:
    """Place bare output filenames inside evaluations_run/ and append the run timestamp."""
    target = raw_path if os.path.dirname(raw_path) else os.path.join(DEFAULT_RUN_DIR, raw_path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    return add_timestamp_to_path(target, timestamp)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dynamic Applicant Evidence Review & Ranking System using Gemini."
    )
    parser.add_argument("--folder", "-f", default=".", help="Path to the root folder containing applicant packages.")
    parser.add_argument("--requirements", "-r", default=None, help="Path to the job description file (.docx/.pdf/.txt/.md).")
    parser.add_argument("--rubric", default=None, help="Optional path to a pre-approved rubric JSON file.")
    parser.add_argument("--refresh-rubric", action="store_true", help="Force re-extraction of the rubric via Gemini.")
    parser.add_argument("--api-key", "-k", default=None, help="Google Gemini API Key.")
    parser.add_argument("--model", "-m", default="gemini-4-hydrogen", help="Gemini model identifier (default: gemini-4-hydrogen).")
    parser.add_argument("--output", "-o", default="candidate_ranking_report.html", help="Output path for the HTML dashboard report.")
    parser.add_argument("--json-output", "-j", default="candidate_evaluations.json", help="Output path for the JSON evaluation results.")
    parser.add_argument("--combined-text-output", default=None, help="Output path for the combined Markdown file of all applications.")
    parser.add_argument("--from-json", default=None, help="Regenerate the HTML report from an existing JSON evaluation file.")
    parser.add_argument("--job-title", default=None, help="Optional job title override (useful with --from-json).")
    parser.add_argument("--workers", "-w", type=int, default=5, help="Concurrent worker threads (default: 5).")
    parser.add_argument("--delay", type=float, default=0.0, help="Optional seconds to sleep per worker before each API call.")
    return parser.parse_args()


def _run_from_json(args: argparse.Namespace, run_timestamp: str) -> None:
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
    output_path = _resolve_output_path(args.output, run_timestamp)
    generate_html_report(evaluations, title, output_path, rubric=rubric_obj)
    print(f"HTML report regenerated from {args.from_json} -> {output_path}")


def _load_or_extract_rubric(args: argparse.Namespace, req_path: str, api_key: str) -> ExtractedRequirements:
    jd_stem = sanitize_filename(Path(req_path).stem)
    default_locked_rubric = os.path.join(_current_dir, f"rubric_{jd_stem}.json")
    rubric_path_to_load = args.rubric or (default_locked_rubric if os.path.isfile(default_locked_rubric) else None)

    if rubric_path_to_load and not args.refresh_rubric:
        with open(rubric_path_to_load, "r", encoding="utf-8") as rf:
            rubric = normalize_rubric(ExtractedRequirements(**json.load(rf)))
        logger.info("Loaded locked rubric from %s for '%s'.", rubric_path_to_load, rubric.job_title)
        return rubric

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
    return rubric


def _evaluate_packages_concurrently(
    model: genai.GenerativeModel,
    packages: List[Dict[str, Any]],
    run_id: str,
    rubric: ExtractedRequirements,
    workers: int,
    delay: float,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    evaluations: List[Dict[str, Any]] = []
    flagged_packages: List[Dict[str, Any]] = []
    max_workers = max(1, workers)
    total_pkgs = len(packages)
    logger.info("Evaluating %d applicant package(s) using %d worker thread(s)...", total_pkgs, max_workers)

    def _run_pkg(pkg_item: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        if delay > 0:
            time.sleep(delay)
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

    return evaluations, flagged_packages


def _print_summary(evaluations: List[Dict[str, Any]], job_title: str, html_path: str, combined_path: str) -> None:
    print("\n" + "=" * 145)
    print(f"CANDIDATE RANKING SUMMARY — {job_title.upper()}")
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
    print(f"Pipeline complete! HTML report saved to: {html_path}")
    print(f"Combined applications file saved to: {combined_path}\n")


def main() -> None:
    args = _parse_args()
    run_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    if args.from_json:
        _run_from_json(args, run_timestamp)
        return

    run_id = f"{run_timestamp}_{uuid.uuid4().hex[:6]}"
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

    packages = discover_candidate_packages(target_folder, req_path)
    if not packages:
        logger.error("No applicant documents (%s) found in: %s", ", ".join(sorted(SUPPORTED_DOC_EXTS)), target_folder)
        sys.exit(1)
    logger.info("Discovered %d applicant package(s) across folder tree.", len(packages))

    try:
        api_key = resolve_api_key(args.api_key, base_dir=_current_dir)
    except ValueError as ve:
        logger.error("%s", ve)
        sys.exit(1)
    genai.configure(api_key=api_key)

    rubric = _load_or_extract_rubric(args, req_path, api_key)
    if args.job_title:
        rubric.job_title = args.job_title

    sys_instruction = build_candidate_evaluator_instruction(rubric)
    instr_filename = f"system_instructions_{sanitize_filename(rubric.job_title)}.txt"
    try:
        with open(instr_filename, "w", encoding="utf-8") as f:
            f.write(sys_instruction)
        logger.info("Saved system instructions for audit to: %s", instr_filename)
    except Exception as e:
        logger.warning("Failed to save audit system instructions: %s", e)

    model = genai.GenerativeModel(
        model_name=args.model,
        system_instruction=sys_instruction,
        generation_config={
            "temperature": 0.0,
            "response_mime_type": "application/json",
            "response_schema": pydantic_to_gemini_schema(CandidateEvaluation),
        },
    )

    evaluations, flagged_packages = _evaluate_packages_concurrently(
        model, packages, run_id, rubric, args.workers, args.delay
    )
    if not evaluations and not flagged_packages:
        logger.error("No packages were processed. Terminating.")
        sys.exit(1)

    sort_evaluations(evaluations)

    json_output_path = _resolve_output_path(args.json_output, run_timestamp)
    html_output_path = _resolve_output_path(args.output, run_timestamp)
    combined_base = args.combined_text_output or f"all_applications_{sanitize_filename(rubric.job_title)}.md"
    combined_output_path = _resolve_output_path(combined_base, run_timestamp)

    export_combined_applications(packages, rubric.job_title, req_path, combined_output_path)

    with open(json_output_path, "w", encoding="utf-8") as jf:
        json.dump(evaluations, jf, indent=2, ensure_ascii=False)
    logger.info("Saved JSON evaluations to: %s", json_output_path)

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
    _print_summary(evaluations, rubric.job_title, html_output_path, combined_output_path)


if __name__ == "__main__":
    main()
