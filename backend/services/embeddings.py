"""Vertex AI text embeddings for Newsletter hybrid search (design 18 §5.2).

gemini-embedding-001 at 768 dimensions, us-central1, called as the backend's own service
account (backend-run-sa@, roles/aiplatform.user). Documents (subject+snippet, summaries) use
RETRIEVAL_DOCUMENT; the search phrase uses RETRIEVAL_QUERY. Cost goes to the request's usage
tracker (services/usage.py) like OpenRouter and Exa.

P0 (2026-11-30): 50 texts per request ≈ 1.25 s; one phrase p95 0.42 s; batching works.
"""

import asyncio
import os

import httpx

from services.gcp_auth import cloud_platform_token, quota_project_headers
from services.usage import record_cost

EMBED_MODEL = 'gemini-embedding-001'
EMBED_DIMENSIONS = 768
# Bump when the model, dimensions or the embedded text changes: rows with another
# version are re-embedded, never compared with new vectors (design 18 §5.1).
EMBED_VERSION = 1
# Vertex AI pricing page, checked 2026-11-26: ≈ $0.15 per 1M input tokens (online).
USD_PER_MILLION_TOKENS = 0.15

LOCATION = 'us-central1'
BATCH_SIZE = 50
PARALLEL_BATCHES = 4
DOCUMENT_TIMEOUT_S = 15.0
QUERY_TIMEOUT_S = 3.0
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class EmbeddingError(Exception):
    pass


def _project() -> str:
    return os.getenv('VERTEX_PROJECT', 'gmail-digest-488118')


async def _predict(client: httpx.AsyncClient, texts: list[str], task: str, timeout: float) -> tuple[list[list[float]], int]:
    project = _project()
    url = (f'https://{LOCATION}-aiplatform.googleapis.com/v1/projects/{project}/locations/{LOCATION}'
           f'/publishers/google/models/{EMBED_MODEL}:predict')
    headers = {'Authorization': f'Bearer {await cloud_platform_token()}', **quota_project_headers(project)}
    body = {
        'instances': [{'content': t[:8000], 'task_type': task} for t in texts],
        'parameters': {'outputDimensionality': EMBED_DIMENSIONS},
    }
    error = 'Vertex embedding failed'
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(0.5 * 2 ** (attempt - 1))
        try:
            resp = await client.post(url, json=body, headers=headers, timeout=timeout)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            error = f'Vertex {type(e).__name__}'
            continue  # retried
        if resp.status_code == 200:
            preds = resp.json()['predictions']
            vectors = [p['embeddings']['values'] for p in preds]
            tokens = sum(int(p['embeddings'].get('statistics', {}).get('token_count', 0)) for p in preds)
            return vectors, tokens
        error = f'Vertex {resp.status_code}: {resp.text[:200]}'
        if resp.status_code not in RETRYABLE_STATUS:
            break
    raise EmbeddingError(error)


async def _charge(tokens: int) -> None:
    await record_cost('vertex', EMBED_MODEL, tokens / 1_000_000 * USD_PER_MILLION_TOKENS)


async def embed_documents(texts: list[str]) -> list[list[float]]:
    """Embeddings for `texts`, in order. Batches of BATCH_SIZE, up to PARALLEL_BATCHES at a time."""
    if not texts:
        return []
    batches = [texts[i:i + BATCH_SIZE] for i in range(0, len(texts), BATCH_SIZE)]
    sem = asyncio.Semaphore(PARALLEL_BATCHES)
    async with httpx.AsyncClient() as client:
        async def run(batch: list[str]) -> tuple[list[list[float]], int]:
            async with sem:
                return await _predict(client, batch, 'RETRIEVAL_DOCUMENT', DOCUMENT_TIMEOUT_S)
        results = await asyncio.gather(*(run(b) for b in batches))
    await _charge(sum(t for _, t in results))
    return [v for vectors, _ in results for v in vectors]


async def embed_query(text: str) -> list[float]:
    async with httpx.AsyncClient() as client:
        vectors, tokens = await _predict(client, [text], 'RETRIEVAL_QUERY', QUERY_TIMEOUT_S)
    await _charge(tokens)
    return vectors[0]


def vector_literal(v: list[float]) -> str:
    """pgvector text form, for a `$n::extensions.vector` parameter."""
    return '[' + ','.join(f'{x:.7g}' for x in v) + ']'
