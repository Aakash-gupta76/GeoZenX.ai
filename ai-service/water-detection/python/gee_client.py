"""Google Earth Engine initialisation for the water-detection service.

Credentials are never handled here: Earth Engine reads the user's local OAuth credentials
(created once with ``ee.Authenticate()``). Only the Cloud project id comes from the environment
(``GEE_PROJECT_ID`` in ``ai-service/water-detection/.env``, which is git-ignored).
"""

import os
import threading
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = MODULE_ROOT / ".env"

AUTH_COMMAND = r".venv-water\Scripts\python.exe -c \"import ee; ee.Authenticate()\""


class GeeUnavailableError(RuntimeError):
    """Earth Engine is not configured, not authenticated or not reachable (maps to HTTP 503)."""


_lock = threading.Lock()
_initialised = False


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:  # python-dotenv optional: plain environment variables still work
        return
    load_dotenv(ENV_FILE, override=False)  # never overrides variables already set


def project_id() -> str:
    _load_env()
    value = (os.getenv("GEE_PROJECT_ID") or "").strip()
    if not value:
        raise GeeUnavailableError(
            f"GEE_PROJECT_ID is not set. Add GEE_PROJECT_ID=<your Cloud project id> to {ENV_FILE.name} "
            "in ai-service/water-detection/."
        )
    return value


def is_configured() -> bool:
    """Cheap check for /health: no network call."""
    try:
        project_id()
        import ee  # noqa: F401
    except (GeeUnavailableError, ImportError):
        return False
    return True


def get_ee():
    """Return the initialised ``ee`` module (initialises once, thread-safe)."""
    global _initialised
    try:
        import ee
    except ImportError as error:
        raise GeeUnavailableError(
            "The earthengine-api package is not installed in this environment "
            "(pip install -r requirements-water.txt)."
        ) from error
    if _initialised:
        return ee
    with _lock:
        if _initialised:
            return ee
        project = project_id()
        try:
            ee.Initialize(project=project)
        except Exception as error:  # ee raises several types (EEException, google auth errors, OSError)
            raise GeeUnavailableError(
                "Could not initialise Google Earth Engine "
                f"(project '{project}'). If your login is missing or expired, run once: {AUTH_COMMAND} "
                "then restart the service. Also check that the project is registered for Earth Engine "
                f"and the Earth Engine API is enabled. Details: {type(error).__name__}"
            ) from error
        _initialised = True
    return ee
