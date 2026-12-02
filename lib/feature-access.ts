// Who may use voice input and hybrid Newsletter search (decision D-17). Server only.
//
// The owner sets each feature to Off / Owner only / Everyone on /admin. The choice is one
// `app_settings` row (key `feature_access`), read here and by the backend
// (backend/services/feature_access.py) with a short cache. The env vars VOICE_INPUT_ENABLED
// and NEWSLETTER_HYBRID_ENABLED stay as server kill switches: unless one is `true`, its
// feature is off whatever the page says.

import { eq, sql } from 'drizzle-orm';
import { appSettings } from '@/drizzle/schema';
import { withWorker } from '@/lib/db-access';
import { audit } from '@/lib/users';
import { isOwner, type SessionUser } from '@/lib/user-id';

export type FeatureKey = 'voice_input' | 'newsletter_hybrid';
export type AccessLevel = 'off' | 'owner' | 'all';
export const FEATURE_KEYS: FeatureKey[] = ['voice_input', 'newsletter_hybrid'];
export const ACCESS_LEVELS: AccessLevel[] = ['off', 'owner', 'all'];

export const SETTINGS_KEY = 'feature_access';
const CACHE_MS = 5_000;

const KILL_SWITCH_ENV: Record<FeatureKey, string> = {
  voice_input: 'VOICE_INPUT_ENABLED',
  newsletter_hybrid: 'NEWSLETTER_HYBRID_ENABLED',
};
/** Before D-17 the audience came from these env vars; still the default until the owner saves a choice. */
const LEGACY_SCOPE_ENV: Record<FeatureKey, string> = {
  voice_input: 'VOICE_INPUT_SCOPE',
  newsletter_hybrid: 'NEWSLETTER_HYBRID_SCOPE',
};

export interface FeatureAccess {
  levels: Record<FeatureKey, AccessLevel>;
  /** False when the server kill switch is off: the feature is off for everyone. */
  serverEnabled: Record<FeatureKey, boolean>;
  updatedBy: string | null;
  updatedAt: number | null;
}

function isLevel(v: unknown): v is AccessLevel {
  return v === 'off' || v === 'owner' || v === 'all';
}

function defaultLevel(feature: FeatureKey): AccessLevel {
  return process.env[LEGACY_SCOPE_ENV[feature]] === 'all' ? 'all' : 'owner';
}

let cache: { value: FeatureAccess; expires: number } | null = null;

export async function getFeatureAccess(): Promise<FeatureAccess> {
  if (cache && cache.expires > Date.now()) return cache.value;
  const [row] = await withWorker('owner_console', (tx) =>
    tx.select().from(appSettings).where(eq(appSettings.key, SETTINGS_KEY)),
  );
  const stored = (row?.value ?? {}) as Record<string, unknown>;
  const value: FeatureAccess = {
    levels: Object.fromEntries(
      FEATURE_KEYS.map((f) => [f, isLevel(stored[f]) ? stored[f] : defaultLevel(f)]),
    ) as Record<FeatureKey, AccessLevel>,
    serverEnabled: Object.fromEntries(
      FEATURE_KEYS.map((f) => [f, process.env[KILL_SWITCH_ENV[f]] === 'true']),
    ) as Record<FeatureKey, boolean>,
    updatedBy: row?.updatedBy ?? null,
    updatedAt: row?.updatedAt ?? null,
  };
  cache = { value, expires: Date.now() + CACHE_MS };
  return value;
}

/** May `user` (active, from the session) use `feature` right now? */
export async function featureAllowed(feature: FeatureKey, user: SessionUser | null): Promise<boolean> {
  if (!user || process.env[KILL_SWITCH_ENV[feature]] !== 'true') return false;
  const level = (await getFeatureAccess()).levels[feature];
  return level === 'all' || (level === 'owner' && isOwner(user));
}

/** Owner only (the caller checks). Saves both levels, so later reads never fall back to env. Audited. */
export async function setFeatureAccess(owner: SessionUser, feature: FeatureKey, level: AccessLevel): Promise<FeatureAccess> {
  const current = await getFeatureAccessFresh();
  const next = { ...current.levels, [feature]: level };
  const now = Date.now();
  await withWorker('owner_console', async (tx) => {
    await tx
      .insert(appSettings)
      .values({ key: SETTINGS_KEY, value: next, updatedBy: owner.email, updatedAt: now })
      .onConflictDoUpdate({
        target: appSettings.key,
        set: { value: sql`excluded.value`, updatedBy: sql`excluded.updated_by`, updatedAt: sql`excluded.updated_at` },
      });
    await audit(tx, 'feature_access_changed', owner.id, null, { feature, from: current.levels[feature], to: level });
  });
  cache = null;
  return getFeatureAccess();
}

async function getFeatureAccessFresh(): Promise<FeatureAccess> {
  cache = null;
  return getFeatureAccess();
}
