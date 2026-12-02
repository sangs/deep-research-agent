// Newsletter hybrid subject search (design 18): who may use it, and the user's own toggle.
// Server only. Who: the owner's choice on /admin (decision D-17), read here and again by the
// backend (services/feature_access.py). NEWSLETTER_HYBRID_ENABLED=true on Vercel and on Cloud Run
// is the kill switch; either side off = word match only.

import { eq } from 'drizzle-orm';
import { userPreferences } from '@/drizzle/schema';
import { withUser } from '@/lib/db-access';
import { featureAllowed } from '@/lib/feature-access';
import type { SessionUser } from '@/lib/user-id';

export function newsletterHybridAvailableFor(user: SessionUser | null): Promise<boolean> {
  return featureAllowed('newsletter_hybrid', user);
}

/** The "Include related by meaning" toggle. Default on (design 18 D7) until the user changes it. */
export async function getNewsletterHybrid(userId: string): Promise<boolean> {
  const [row] = await withUser(userId, (tx) =>
    tx.select({ on: userPreferences.newsletterHybrid }).from(userPreferences).where(eq(userPreferences.userId, userId)),
  );
  return row?.on ?? true;
}

export async function setNewsletterHybrid(userId: string, on: boolean): Promise<void> {
  const updatedAt = Date.now();
  await withUser(userId, (tx) =>
    tx
      .insert(userPreferences)
      .values({ userId, newsletterHybrid: on, updatedAt })
      .onConflictDoUpdate({ target: userPreferences.userId, set: { newsletterHybrid: on, updatedAt } }),
  );
}
