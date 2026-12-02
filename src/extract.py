"""Extract the first five NASA TechPort projects into individual JSON files."""

from __future__ import annotations

import json
import logging
import os
import random
import time
from pathlib import Path
from typing import Any

import requests
from requests.exceptions import RequestException


API_URL = "https://techport.nasa.gov/api/projects"
PROJECT_LIMIT = 5
MAX_ATTEMPTS = 5
REQUEST_TIMEOUT = 30
RETRY_BASE_DELAY = 1.0
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "data" / "raw"
LOG_FILE = Path(__file__).resolve().parents[1] / "data" / "mylog.log"


def make_session() -> requests.Session:
    """Create a session with optional token authentication from the environment."""
    session = requests.Session()
    session.headers.update({
        "Accept": "application/json",
        "User-Agent": "techport-etl/1.0",
    })
    token = os.getenv("TECHPORT_API_TOKEN")
    if token:
        session.headers["Authorization"] = f"Bearer {token}"
    return session


def get_json(session: requests.Session, url: str) -> Any:
    """Fetch JSON with bounded exponential backoff and useful error messages."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            try:
                return response.json()
            except ValueError as exc:
                raise ValueError(f"API returned invalid JSON for {url}") from exc
        except RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            retryable = status is None or status == 429 or status >= 500
            if not retryable or attempt == MAX_ATTEMPTS:
                raise RuntimeError(
                    f"Request failed for {url} after {attempt} attempt(s): {exc}"
                ) from exc
            delay = min(RETRY_BASE_DELAY * (2 ** (attempt - 1)), 30)
            delay += random.uniform(0, 0.25)
            logging.warning("Request attempt %d/%d failed; retrying in %.2fs: %s",
                            attempt, MAX_ATTEMPTS, delay, exc)
            time.sleep(delay)
    raise RuntimeError(f"Request failed for {url}")  # Defensive; loop always returns/raises.


def extract_project_ids(payload: Any) -> list[str]:
    """Read project IDs from the common TechPort list response shapes."""
    projects: Any = payload
    if isinstance(payload, dict):
        projects = payload.get("projects", payload.get("project", payload))
        if isinstance(projects, dict):
            projects = projects.get("projects", projects.get("project", projects))

    if not isinstance(projects, list):
        raise ValueError("Unexpected projects response: expected a list of projects")

    project_ids: list[str] = []
    for project in projects:
        if not isinstance(project, dict):
            logging.warning("Skipping malformed project entry: expected an object")
            continue
        project_id = project.get("projectId", project.get("id"))
        if project_id is None or str(project_id).strip() == "":
            logging.warning("Skipping project entry without a projectId")
            continue
        project_id = str(project_id).strip()
        if project_id not in project_ids:
            project_ids.append(project_id)
        if len(project_ids) == PROJECT_LIMIT:
            break

    if not project_ids:
        raise ValueError("Projects response contained no usable project IDs")
    return project_ids


def save_json(data: Any, destination: Path) -> None:
    """Write JSON atomically so an interrupted run does not leave a partial file."""
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
        temporary.replace(destination)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            logging.exception("Could not clean up temporary file %s", temporary)
        raise


def run() -> int:
    """Run the extraction, continuing with other projects after an individual failure."""
    logging.basicConfig(
        filename=LOG_FILE,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logger = logging.getLogger(__name__)
    session = make_session()
    try:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        logger.info("Starting TechPort extraction")
        ids = extract_project_ids(get_json(session, API_URL))
        logger.info("Found %d project IDs: %s", len(ids), ", ".join(ids))
    except (RuntimeError, ValueError, OSError) as exc:
        logger.exception("Could not retrieve project list: %s", exc)
        print(f"ERROR: Could not retrieve project list: {exc}")
        return 1

    failures = 0
    for project_id in ids:
        url = f"{API_URL}/{project_id}"
        destination = OUTPUT_DIR / f"{project_id}.json"
        try:
            details = get_json(session, url)
            save_json(details, destination)
            logger.info("Saved project %s to %s", project_id, destination)
            print(f"Saved project {project_id} to {destination}")
        except (RuntimeError, ValueError, OSError) as exc:
            failures += 1
            logger.exception("Failed to extract project %s: %s", project_id, exc)
            print(f"ERROR: Failed to extract project {project_id}: {exc}")

    if failures:
        print(f"Extraction finished with {failures} project failure(s).")
        return 1
    print(f"Extraction complete: {len(ids)} project file(s) saved in {OUTPUT_DIR}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
