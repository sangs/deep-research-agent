import { NextResponse } from 'next/server';
import { and, eq, inArray } from 'drizzle-orm';
import { newsDigests } from '@/drizzle/schema';
import { withUser } from '@/lib/db-access';
import { sessionUserId } from '@/lib/user-id';

// POST /api/history/news/delete { keys: string[] } — permanently delete the signed-in user's
// saved digests (decision D-18). Runs as that user: row security plus the user_id filter mean
// another user's keys match nothing. Returns { deleted } (keys not found are ignored).
const MAX_DELETE = 100;

export async function POST(req: Request) {
  const userId = await sessionUserId();
  if (!userId) return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  const body = await req.json().catch(() => null);
  const keys: unknown = body?.keys;
  if (!Array.isArray(keys) || keys.length === 0 || keys.length > MAX_DELETE || !keys.every((k) => typeof k === 'string' && k.length > 0)) {
    return NextResponse.json({ error: `keys must be 1–${MAX_DELETE} cache keys` }, { status: 400 });
  }
  const deleted = await withUser(userId, (tx) =>
    tx
      .delete(newsDigests)
      .where(and(eq(newsDigests.userId, userId), inArray(newsDigests.cacheKey, keys as string[])))
      .returning({ key: newsDigests.cacheKey }),
  );
  return NextResponse.json({ deleted: deleted.length }, { headers: { 'Cache-Control': 'no-store' } });
}
