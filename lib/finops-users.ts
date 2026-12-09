// /finops "All users" (decision D-31; finops-admin D-11 option 2). Owner only (the route checks). Server-only.
// Per-user AI + search spend this month (UTC, same month as the AI spend pause), by feature, from usage_events.
// Per-user data stays in this app; finops-admin only receives totals by segment (backend/services/finops_push.py).

import { eq, gte, sql } from 'drizzle-orm';
import { users, usageEvents } from '@/drizzle/schema';
import { withWorker } from '@/lib/db-access';
import { FEATURE_LABELS, type SpendFeature } from '@/lib/usage';
import { monthKey } from '@/lib/ai-pause';

/** Same mapping as SEGMENT_SQL in backend/services/finops_push.py. */
export type UserSegment = 'owner' | 'user' | 'system';
export function segmentOf(role: string | null): UserSegment {
  return role === 'owner' ? 'owner' : role === 'system' ? 'system' : 'user';
}

export interface FinopsUserRow {
  userId: string;
  label: string; // name or email (a deleted account's spend is removed with it: usage_events cascades)
  segment: UserSegment;
  totalUsd: number;
  byFeature: { feature: string; label: string; usd: number }[];
}

export interface FinopsUsers {
  month: string; // 'YYYY-MM', UTC
  totalUsd: number;
  bySegment: { segment: UserSegment; usd: number }[];
  users: FinopsUserRow[]; // highest spend first
}

export async function finopsUsers(now = new Date()): Promise<FinopsUsers> {
  const since = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1);
  const rows = await withWorker('owner_console', (tx) =>
    tx
      .select({
        userId: usageEvents.userId,
        feature: usageEvents.feature,
        usd: sql<number>`sum(${usageEvents.costUsd})`,
        email: users.email,
        name: users.name,
        role: users.role,
      })
      .from(usageEvents)
      .leftJoin(users, eq(users.id, usageEvents.userId))
      .where(gte(usageEvents.createdAt, since))
      .groupBy(usageEvents.userId, usageEvents.feature, users.email, users.name, users.role),
  );
  const byUser = new Map<string, FinopsUserRow>();
  for (const r of rows) {
    const usd = Number(r.usd);
    const row = byUser.get(r.userId) ?? {
      userId: r.userId,
      label: r.name || r.email || r.userId,
      segment: segmentOf(r.role),
      totalUsd: 0,
      byFeature: [],
    };
    row.totalUsd += usd;
    row.byFeature.push({ feature: r.feature, label: FEATURE_LABELS[r.feature as SpendFeature] ?? r.feature, usd });
    byUser.set(r.userId, row);
  }
  const list = [...byUser.values()].sort((a, b) => b.totalUsd - a.totalUsd);
  list.forEach((u) => u.byFeature.sort((a, b) => b.usd - a.usd));
  const seg = new Map<UserSegment, number>();
  list.forEach((u) => seg.set(u.segment, (seg.get(u.segment) ?? 0) + u.totalUsd));
  return {
    month: monthKey(now),
    totalUsd: list.reduce((s, u) => s + u.totalUsd, 0),
    bySegment: [...seg].map(([segment, usd]) => ({ segment, usd })).sort((a, b) => b.usd - a.usd),
    users: list,
  };
}
