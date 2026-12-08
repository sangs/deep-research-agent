// AI spend pause (decision D-26; finops-admin D-3 option 3). Server-only.
//
// One switch for every paid AI call (Deep Research, News Hub, Newsletter, voice, background summarizing),
// for everyone, the owner included. It is on when
//   - the owner paused it on /finops, or
//   - this month's recorded AI + search spend (usage_events, UTC month, all users) reached the monthly limit
//     (default $20), unless the owner resumed it for the rest of this month.
// Skipped runs are counted (shown on /finops), never dropped silently.
//
// Stored in app_settings 'ai_spend'. The backend applies the same rules (backend/services/ai_pause.py evaluate()),
// so a run that gets past this check (MCP, the ingest job) is still refused there.

import { eq, gte, sql } from 'drizzle-orm';
import { appSettings, usageEvents } from '@/drizzle/schema';
import { withWorker } from '@/lib/db-access';
import { audit } from '@/lib/users';
import type { SessionUser } from '@/lib/user-id';

const KEY = 'ai_spend';
export const DEFAULT_AI_LIMIT_USD = 20;

export type PauseReason = 'owner' | 'limit';

export interface AiPauseState {
  paused: boolean;
  reason: PauseReason | null;
  month: string; // 'YYYY-MM', UTC
  monthSpentUsd: number;
  limitUsd: number;
  overrideMonth: string | null; // resumed past the limit for this month
  skipped: { month: string; count: number; lastAt: number | null; lastWhat: string | null };
  updatedBy: string | null;
  updatedAt: number | null;
}

interface StoredValue {
  paused?: boolean;
  limit_usd?: number;
  override_month?: string | null;
  skipped?: { month?: string; count?: number; last_at?: number | null; last_what?: string | null };
}

export function monthKey(now = new Date()): string {
  return now.toISOString().slice(0, 7);
}

function monthStartMs(now = new Date()): number {
  return Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1);
}

/** Pure: stored value + this month's spend -> state. Same rules as backend/services/ai_pause.py evaluate(). */
export function evaluate(value: StoredValue, spent: number, month: string): Omit<AiPauseState, 'updatedBy' | 'updatedAt'> {
  const limitUsd = Number(value.limit_usd) > 0 ? Number(value.limit_usd) : DEFAULT_AI_LIMIT_USD;
  const manual = Boolean(value.paused);
  const over = spent >= limitUsd;
  const overridden = value.override_month === month;
  const reason: PauseReason | null = manual ? 'owner' : over && !overridden ? 'limit' : null;
  const s = value.skipped?.month === month ? value.skipped : null;
  return {
    paused: reason !== null,
    reason,
    month,
    monthSpentUsd: Math.round(spent * 10_000) / 10_000,
    limitUsd,
    overrideMonth: value.override_month ?? null,
    skipped: { month, count: s?.count ?? 0, lastAt: s?.last_at ?? null, lastWhat: s?.last_what ?? null },
  };
}

export async function aiPauseState(): Promise<AiPauseState> {
  const [row, spent] = await withWorker('ai_pause', async (tx) => [
    (await tx.select().from(appSettings).where(eq(appSettings.key, KEY)))[0],
    Number(
      (
        await tx
          .select({ total: sql<number>`coalesce(sum(${usageEvents.costUsd}), 0)` })
          .from(usageEvents)
          .where(gte(usageEvents.createdAt, monthStartMs()))
      )[0]?.total ?? 0,
    ),
  ] as const);
  return {
    ...evaluate((row?.value ?? {}) as StoredValue, spent, monthKey()),
    updatedBy: row?.updatedBy ?? null,
    updatedAt: row?.updatedAt ?? null,
  };
}

/** Count one skipped run (atomic; resets when the month changes). Never throws. */
export async function recordAiSkip(what: string): Promise<void> {
  const month = monthKey();
  const now = Date.now();
  await withWorker('ai_pause', (tx) =>
    tx.execute(sql`
      INSERT INTO app_settings (key, value, updated_by, updated_at)
      VALUES (${KEY}, jsonb_build_object('skipped', jsonb_build_object('month', ${month}::text, 'count', 1,
              'last_at', ${now}::bigint, 'last_what', ${what}::text)), 'system', ${now})
      ON CONFLICT (key) DO UPDATE SET value = app_settings.value || jsonb_build_object('skipped',
        jsonb_build_object('month', ${month}::text,
          'count', CASE WHEN app_settings.value->'skipped'->>'month' = ${month}
                        THEN coalesce((app_settings.value->'skipped'->>'count')::int, 0) + 1 ELSE 1 END,
          'last_at', ${now}::bigint, 'last_what', ${what}::text))`),
  ).catch((e) => console.error('[ai-pause] could not record skip:', e));
}

/** Owner only (the caller checks). 'pause' = paused until resumed. 'resume' = off; when this month is already
 *  over the limit it also overrides the automatic pause until the month ends. Audited. */
export async function setAiPause(owner: SessionUser, action: 'pause' | 'resume'): Promise<AiPauseState> {
  const before = await aiPauseState();
  const month = monthKey();
  const now = Date.now();
  const patch =
    action === 'pause'
      ? { paused: true }
      : { paused: false, override_month: before.monthSpentUsd >= before.limitUsd ? month : null };
  await withWorker('ai_pause', async (tx) => {
    await tx.execute(sql`
      INSERT INTO app_settings (key, value, updated_by, updated_at)
      VALUES (${KEY}, ${JSON.stringify(patch)}::jsonb, ${owner.email}, ${now})
      ON CONFLICT (key) DO UPDATE SET value = app_settings.value || ${JSON.stringify(patch)}::jsonb,
        updated_by = excluded.updated_by, updated_at = excluded.updated_at`);
    await audit(tx, action === 'pause' ? 'ai_spend_paused' : 'ai_spend_resumed', owner.id, null, {
      month,
      month_spent_usd: before.monthSpentUsd,
      limit_usd: before.limitUsd,
      ...(action === 'resume' && patch.override_month ? { override_month: month } : {}),
    });
  });
  return aiPauseState();
}

/** The JSON a paid route returns when paused (shown by blockedRunMessage in lib/usage-client.ts). */
export function aiPausedResponse(reason: PauseReason): Response {
  return Response.json({ error: 'ai_paused', reason }, { status: 503 });
}
