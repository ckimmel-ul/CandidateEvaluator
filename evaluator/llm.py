"""Rubric normalization, system instruction generation, and Gemini API evaluation."""

import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

import google.generativeai as genai
from google.api_core import exceptions as api_exceptions
import pydantic

from .documents import extract_package_text
from .schemas import CandidateEvaluation, ExtractedRequirements, JobDimension, pydantic_to_gemini_schema
from .scoring import _normalize_evaluation_record

logger = logging.getLogger("candidate_evaluator")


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


def process_candidate(
    model: genai.GenerativeModel,
    package: Dict[str, Any],
    run_id: str,
    rubric: ExtractedRequirements,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Extract text from a candidate package (with multimodal PDF fallback) and evaluate via Gemini."""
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
