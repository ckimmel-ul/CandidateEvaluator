"""HTML dashboard and consolidated Markdown export generators."""

import datetime
import html as html_lib
import logging
import os
from typing import Any, Dict, List, Optional

from .documents import extract_document_text, extract_package_text
from .schemas import ExtractedRequirements
from .scoring import sort_evaluations

logger = logging.getLogger("candidate_evaluator")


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
    needs_review_cnt = sum(
        1
        for c in evaluations
        if c.get("interview_recommendation") == "Needs Review"
        or (
            c.get("interview_recommendation") not in {"Highly Recommended", "Recommended", "Do Not Interview"}
            and c.get("minimum_qualifications_status") == "Needs review"
        )
    )
    reject_count = sum(1 for c in evaluations if c.get("interview_recommendation") == "Do Not Interview")
    avg_score = sum(c.get("total_score", 0) for c in evaluations) / total_candidates if total_candidates > 0 else 0.0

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
            card.classList.add('active');
            card.scrollIntoView({ behavior: 'smooth', block: 'start' });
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
