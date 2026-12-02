"""Who may use backend-side features, as the owner set it on /admin (decision D-17).

The twin of lib/feature-access.ts: one app_settings row, key `feature_access`, value
{"voice_input": ..., "newsletter_hybrid": ...} with 'off' | 'owner' | 'all'. Read as app_worker
with a 5 s cache. No stored value → the legacy env scope (`*_SCOPE=all` → 'all', else 'owner').
The kill switches (`*_ENABLED`) are checked by the callers.
"""

import json
import os
import time

from services.db import worker_conn

SETTINGS_KEY = 'feature_access'
CACHE_S = 5.0
LEVELS = ('off', 'owner', 'all')
_LEGACY_SCOPE_ENV = {'voice_input': 'VOICE_INPUT_SCOPE', 'newsletter_hybrid': 'NEWSLETTER_HYBRID_SCOPE'}

_cache: tuple[float, dict] | None = None


async def _stored() -> dict:
    global _cache
    if _cache and _cache[0] > time.monotonic():
        return _cache[1]
    async with worker_conn('settings') as conn:
        row = await conn.fetchrow('SELECT value FROM app_settings WHERE key = $1', SETTINGS_KEY)
    value = row['value'] if row else {}
    value = json.loads(value) if isinstance(value, str) else (value or {})
    _cache = (time.monotonic() + CACHE_S, value)
    return value


async def level(feature: str) -> str:
    v = (await _stored()).get(feature)
    if v in LEVELS:
        return v
    return 'all' if os.getenv(_LEGACY_SCOPE_ENV.get(feature, ''), '').strip().lower() == 'all' else 'owner'


async def allowed(feature: str, role: str | None) -> bool:
    lv = await level(feature)
    return lv == 'all' or (lv == 'owner' and role == 'owner')
