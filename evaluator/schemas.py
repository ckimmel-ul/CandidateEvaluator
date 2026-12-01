"""Pydantic schemas and Gemini Schema proto conversion utilities."""

from typing import Any, Dict, List

import google.generativeai as genai
from pydantic import BaseModel, Field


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
    is_relevant_work_experience: bool = Field(
        description="True ONLY for paid/professional relevant technical, data, software, IT, or research employment/internships; False for student clubs/orgs, fellowships, degree dates, or unrelated non-technical jobs"
    )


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
