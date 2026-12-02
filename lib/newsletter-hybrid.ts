// Newsletter hybrid subject search (design 18): who may use it, and the user's own toggle.
// Server only. The backend applies the same switch and scope again (services/newsletter_index.py
// hybrid_enabled), so set NEWSLETTER_HYBRID_ENABLED / NEWSLETTER_HYBRID_SCOPE on both Vercel and
// Cloud Run; either side off = word match only.

import { eq } from 'drizzle-orm';
import { userPreferences } from '@/drizzle/schema';
import { withUser } from '@/lib/db-access';
import { isOwner, type SessionUser } from '@/lib/user-id';

/** NEWSLETTER_HYBRID_ENABLED=true turns it on; owner only (P1) unless NEWSLETTER_HYBRID_SCOPE=all. */
export function newsletterHybridAvailableFor(user: SessionUser | null): boolean {
  if (!user || process.env.NEWSLETTER_HYBRID_ENABLED !== 'true') return false;
  return process.env.NEWSLETTER_HYBRID_SCOPE === 'all' || isOwner(user);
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
