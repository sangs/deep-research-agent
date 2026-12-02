"""Google Cloud access tokens for the backend's own identity.

Cloud Run: the service account the service runs as (backend-run-sa@), from the metadata
server. Locally: Application Default Credentials (`gcloud auth application-default login`).
Credentials are cached and refreshed only when close to expiry, so callers on the request
path (e.g. Vertex embeddings) don't pay a token round trip per call.
"""

import asyncio
import threading

import google.auth
import google.auth.transport.requests

_SCOPE = 'https://www.googleapis.com/auth/cloud-platform'
_lock = threading.Lock()
_creds = None


def _token_sync() -> str:
    global _creds
    with _lock:
        if _creds is None:
            _creds, _ = google.auth.default(scopes=[_SCOPE])
        if not _creds.valid:  # also False within google-auth's refresh margin before expiry
            _creds.refresh(google.auth.transport.requests.Request())
        return _creds.token


async def cloud_platform_token() -> str:
    """Bearer token with the cloud-platform scope (blocking refresh runs in a thread)."""
    return await asyncio.to_thread(_token_sync)


def quota_project_headers(project: str) -> dict[str, str]:
    """Local user credentials must name the project to charge quota to; service accounts don't.
    Always the project being called: a developer's ADC may carry another project's quota_project_id."""
    from google.oauth2 import credentials as user_credentials
    return {'x-goog-user-project': project} if isinstance(_creds, user_credentials.Credentials) else {}
