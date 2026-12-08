"""AI spend pause (decision D-26; finops-admin D-3 option 3).

One switch for every paid AI call (OpenRouter, Exa, speech), for everyone, the owner included:
  - the owner pauses or resumes it on /finops;
  - it turns on by itself when this month's recorded AI + search spend (usage_events, UTC month) reaches the
    monthly limit (default $20). The owner may resume until the month ends ("override").
Skipped work is counted, never dropped silently: /finops shows how many runs and sweeps were skipped this month.

Stored in app_settings under key 'ai_spend'. The Next.js app reads the same row (lib/ai-pause.ts) so its routes refuse
paid runs before they reach the backend; the backend checks again so nothing (MCP, the ingest job) gets around it.
"""

import json
import time
from datetime import datetime, timezone

from services.db import worker_conn

KEY = 'ai_spend'
DEFAULT_LIMIT_USD = 20.0


def month_key(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime('%Y-%m')


def month_start_ms(now: datetime | None = None) -> int:
    n = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return int(datetime(n.year, n.month, 1, tzinfo=timezone.utc).timestamp() * 1000)


def evaluate(value: dict, spent: float, month: str) -> dict:
    """Pure: the stored value + this month's spend -> state. Same rules as lib/ai-pause.ts evaluate()."""
    limit = float(value.get('limit_usd') or DEFAULT_LIMIT_USD)
    manual = bool(value.get('paused'))
    over = spent >= limit
    overridden = value.get('override_month') == month
    skipped = value.get('skipped') if (value.get('skipped') or {}).get('month') == month else None
    reason = 'owner' if manual else ('limit' if over and not overridden else None)
    return {
        'paused': reason is not None,
        'reason': reason,
        'month': month,
        'month_spent_usd': round(spent, 4),
        'limit_usd': limit,
        'override_month': value.get('override_month'),
        'skipped': skipped or {'month': month, 'count': 0, 'last_at': None, 'last_what': None},
    }


async def _read(conn) -> tuple[dict, str | None, int | None]:
    row = await conn.fetchrow('SELECT value, updated_by, updated_at FROM app_settings WHERE key = $1', KEY)
    if not row:
        return {}, None, None
    value = row['value']
    return (json.loads(value) if isinstance(value, str) else dict(value)), row['updated_by'], row['updated_at']


async def _month_spent(conn) -> float:
    return float(await conn.fetchval(
        'SELECT coalesce(sum(cost_usd), 0) FROM usage_events WHERE created_at >= $1', month_start_ms()))


async def state() -> dict:
    async with worker_conn('ai_pause') as conn:
        value, by, at = await _read(conn)
        spent = await _month_spent(conn)
    return {**evaluate(value, spent, month_key()), 'updated_by': by, 'updated_at': at}


async def paused_reason() -> str | None:
    """'owner' | 'limit' | None. Fails open on a database error: the per-user and app-wide daily budgets still
    apply, and the OpenRouter key's monthly limit is the backstop (D-26)."""
    try:
        return (await state())['reason']
    except Exception as e:
        print(f'[ai-pause] state unavailable ({type(e).__name__}: {e}); not paused')
        return None


async def record_skip(what: str) -> None:
    """Count one skipped run/sweep this month (atomic; resets when the month changes)."""
    month, now = month_key(), int(time.time() * 1000)
    try:
        async with worker_conn('ai_pause') as conn:
            await conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_by, updated_at)
                VALUES ($1, jsonb_build_object('skipped', jsonb_build_object('month', $2::text, 'count', 1,
                        'last_at', $3::bigint, 'last_what', $4::text)), 'system', $3)
                ON CONFLICT (key) DO UPDATE SET value = app_settings.value || jsonb_build_object('skipped',
                  jsonb_build_object('month', $2::text,
                    'count', CASE WHEN app_settings.value->'skipped'->>'month' = $2
                                  THEN coalesce((app_settings.value->'skipped'->>'count')::int, 0) + 1 ELSE 1 END,
                    'last_at', $3::bigint, 'last_what', $4::text))
                """,
                KEY, month, now, what,
            )
    except Exception as e:
        print(f'[ai-pause] could not record skip ({type(e).__name__}: {e})')
    print(f'[ai-pause] skipped: {what}')


PAUSED_MESSAGE = {
    'owner': 'AI spend is paused by the owner. Saved and cached results still open.',
    'limit': "AI spend reached this month's limit, so it is paused until the owner resumes it or the month ends.",
}
