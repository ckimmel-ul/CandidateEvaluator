"""Document text extraction and recursive applicant package discovery."""

import os
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

try:
    import docx  # type: ignore
except ImportError:
    docx = None

import fitz  # PyMuPDF

from .config import path_to_file_uri

SUPPORTED_DOC_EXTS = {".pdf", ".docx", ".txt", ".md"}
SUPPORTED_JD_EXTS = {".docx", ".pdf", ".txt", ".md"}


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


def resolve_job_description(target_folder: str, explicit_req_path: Optional[str]) -> str:
    """Resolve the job description file path, searching target_folder recursively if not explicitly provided."""
    if explicit_req_path:
        abs_req = os.path.abspath(explicit_req_path)
        if not os.path.isfile(abs_req):
            raise FileNotFoundError(f"Specified job description file not found: {abs_req}")
        return abs_req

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

    for path in pool:
        if any(kw in os.path.basename(path).lower() for kw in jd_keywords):
            return path
    return pool[0]


def extract_applicant_id(folder_or_name: str) -> str:
    """Extract an applicant ID (e.g., 139728_4351 or 139728) from folder/file naming conventions if present."""
    match = re.search(r"(\d{4,}_\d+|\d{5,})", folder_or_name)
    return match.group(1) if match else ""


def discover_candidate_packages(target_folder: str, job_desc_path: str) -> List[Dict[str, Any]]:
    """Recursively discover applicant packages across multi-layered folders."""
    abs_root = os.path.abspath(target_folder)
    abs_jd = os.path.abspath(job_desc_path)

    grouped_dirs: Dict[str, List[str]] = {}
    root_files: List[str] = []

    for dirpath, dirnames, filenames in os.walk(abs_root):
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
    """Extract and combine text from all documents in a candidate package."""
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
