"""API key resolution and path/filename utilities."""

import logging
import os
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger("candidate_evaluator")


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
        return os.path.abspath(path)


def fetch_api_key_from_gcp(secret_id: str = "gemini-api-key") -> Optional[str]:
    """Attempt to retrieve the Gemini API key from Google Cloud Secret Manager."""
    try:
        from google.cloud import secretmanager  # type: ignore

        project_id = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT")
        if not project_id:
            return None

        client = secretmanager.SecretManagerServiceClient()
        name = f"projects/{project_id}/secrets/{secret_id}/versions/latest"
        response = client.access_secret_version(request={"name": name})
        key = response.payload.data.decode("UTF-8").strip()
        if key:
            logger.info("Successfully retrieved API key from GCP Secret Manager.")
            return key
    except Exception as e:
        logger.debug("GCP Secret Manager unavailable or unconfigured: %s", e)
    return None


def fetch_local_fallback_key(base_dir: Optional[str] = None) -> Optional[str]:
    """Retrieve the Gemini API key from pdf2pptinit.py in current or parent folders."""
    anchor = base_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dirs_to_check = [anchor, os.path.dirname(anchor)]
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


def resolve_api_key(cli_key: Optional[str], base_dir: Optional[str] = None) -> str:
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

    fallback_key = fetch_local_fallback_key(base_dir=base_dir)
    if fallback_key:
        return fallback_key

    raise ValueError(
        "CRITICAL ERROR: No Gemini API Key could be resolved. "
        "Please set GEMINI_API_KEY, pass --api-key, or configure GCP Secret Manager."
    )
