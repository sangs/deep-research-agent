import { resolveTimeRangeStart } from './date-utils';
import type { NewsDigest } from '@/components/news-dashboard';

export interface SessionMeta {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
}

export async function listResearchSessions(): Promise<SessionMeta[]> {
  try {
    const res = await fetch('/api/history/research', {
    });
    if (!res.ok) return [];
    return res.json();
  } catch {
    return [];
  }
}

export async function loadResearchSession(id: string): Promise<unknown[] | null> {
  try {
    const res = await fetch(`/api/history/research/${id}`, {
    });
    if (!res.ok) return null;
    const { messages } = await res.json();
    return messages;
  } catch {
    return null;
  }
}

export async function saveResearchSession(id: string, title: string, messages: unknown[]): Promise<void> {
  try {
    await fetch('/api/history/research', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, title, messages }),
    });
  } catch {
    // ignore save errors silently
  }
}

export async function deleteResearchSession(id: string): Promise<void> {
  await fetch(`/api/history/research/${id}`, {
    method: 'DELETE',
  });
}

export async function clearAllResearchSessions(): Promise<void> {
  await fetch('/api/history/research', {
    method: 'DELETE',
  });
}

export async function getCachedDigest(cacheKey: string): Promise<NewsDigest | null> {
  try {
    const res = await fetch(`/api/history/news?key=${encodeURIComponent(cacheKey)}`, {
    });
    if (!res.ok) return null;
    const data = await res.json();
    return data.digest ?? null;
  } catch {
    return null;
  }
}

/** What a saved Newsletter digest searched for, read back from its cache key (decision D-18). */
export interface NewsletterSearch {
  phrase: string;        // "Subject or topic" ('' = none)
  hybrid: boolean;       // "Include related by meaning" was on
  bySource: boolean;     // grouped by source instead of topic
  senderFilter: number;  // addresses typed in "From addresses" (0 = the configured senders)
}

export interface SavedDigestMeta {
  cacheKey: string;
  search?: NewsletterSearch | null;
  label: string | null;
  tags: string[];
  locked: boolean;
  articleCount: number;
  rangeStart: string | null;
  rangeEnd: string | null;
  generatedAt: number;
}

export async function saveDigestToCache(
  cacheKey: string,
  digest: NewsDigest,
  ttlSeconds?: number,
  meta?: {
    mode?: string;
    locked?: boolean;
    label?: string;
    tags?: string[];
    articleCount?: number;
    rangeStart?: string;
    rangeEnd?: string;
  }
): Promise<void> {
  try {
    await fetch('/api/history/news', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cacheKey, digest, ttlSeconds, ...meta }),
    });
  } catch {
    // ignore save errors silently
  }
}

/** Inverse of buildNewsletterCacheKey (decision D-18): null for any other key. */
export function parseNewsletterCacheKey(cacheKey: string): NewsletterSearch | null {
  let decoded: string;
  try {
    decoded = atob(cacheKey);
  } catch {
    return null;
  }
  const parts = decoded.split('|');
  if (parts[0] !== 'newsletter' || (parts.length !== 5 && parts.length !== 6)) return null;
  if (parts.length === 6 && parts[5] !== 'hybrid') return null;
  return {
    phrase: parts[3],
    hybrid: parts[5] === 'hybrid',
    bySource: parts[4] === '1',
    senderFilter: parts[2] ? parts[2].split(',').length : 0,
  };
}

/** Permanently delete the signed-in user's saved digests (at most 100). Returns how many were deleted. */
export async function deleteSavedDigests(cacheKeys: string[]): Promise<number> {
  const res = await fetch('/api/history/news/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ keys: cacheKeys }),
  });
  if (!res.ok) throw new Error(`Delete failed (HTTP ${res.status})`);
  return (await res.json()).deleted as number;
}

/** List saved (locked) digests for a mode, newest first — lightweight metadata only. */
export async function listSavedDigests(mode: string, offset = 0): Promise<{ items: SavedDigestMeta[]; hasMore: boolean }> {
  try {
    const res = await fetch(`/api/history/news/list?mode=${encodeURIComponent(mode)}&offset=${offset}`, {
    });
    if (!res.ok) return { items: [], hasMore: false };
    return res.json();
  } catch {
    return { items: [], hasMore: false };
  }
}

export async function renameDigest(cacheKey: string, label: string | null): Promise<void> {
  try {
    await fetch('/api/history/news', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cacheKey, label }),
    });
  } catch {
    // ignore errors silently
  }
}

/** Full-replace a digest's tag list (simplest — a handful of tags per digest, no need for granular add/remove endpoints). */
export async function updateDigestTags(cacheKey: string, tags: string[]): Promise<void> {
  try {
    await fetch('/api/history/news', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cacheKey, tags }),
    });
  } catch {
    // ignore errors silently
  }
}

/** Deterministic cache key from search parameters */
export function buildCacheKey(
  mode: string,
  timeRange: string,
  region: string | undefined,
  question: string
): string {
  return btoa([mode, timeRange, region ?? '', question.trim().toLowerCase()].join('|'));
}

/** Cache key for Newsletter panel — uses resolved start date so the key is
 *  anchored to an actual calendar date, not a relative label.
 *  customStart/customEnd are only used when timeRange === 'custom' — without
 *  them, resolveTimeRangeStart() has no 'custom' case and would silently
 *  fall through to its 'week' default, colliding every custom range with
 *  every other custom range regardless of the actual dates picked. */
export function buildNewsletterCacheKey(
  timeRange: string,
  senders: string,
  subjectKw: string,
  bySource: boolean,
  customStart?: string,
  customEnd?: string,
  hybrid = false,
): string {
  const sortedSenders = senders
    .split(',')
    .map(s => s.trim().toLowerCase())
    .filter(Boolean)
    .sort()
    .join(',');
  const dateKey = timeRange === 'custom'
    ? `${customStart ?? ''}_${customEnd || customStart || ''}`
    : resolveTimeRangeStart(timeRange); // e.g. "2026-03-30"
  const parts = ['newsletter', dateKey, sortedSenders, subjectKw.trim().toLowerCase(), bySource ? '1' : '0'];
  // Design 18 §6: a hybrid digest gets its own key; without hybrid (or a phrase) the key is
  // byte-for-byte the one every existing cached and locked digest was saved under.
  if (hybrid && subjectKw.trim()) parts.push('hybrid');
  // parseNewsletterCacheKey() below reads this format back: change both together.
  return btoa(parts.join('|'));
}
