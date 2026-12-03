// Design 18 §6: the hybrid toggle must never change the key existing cached and locked
// digests were saved under. No database needed.

import { describe, expect, it } from 'vitest';
import { buildNewsletterCacheKey } from '@/lib/history-client';

const decode = (k: string) => atob(k);

describe('buildNewsletterCacheKey', () => {
  it('toggle off is byte-for-byte the pre-hybrid key', () => {
    // The exact format used before design 18 (custom range, so no dependency on today's date).
    const before = btoa(['newsletter', '2026-11-01_2026-11-07', 'a@x.com,b@y.com', 'agent frameworks', '0'].join('|'));
    expect(buildNewsletterCacheKey('custom', 'B@y.com, a@x.com', ' Agent Frameworks ', false, '2026-11-01', '2026-11-07')).toBe(before);
    expect(buildNewsletterCacheKey('custom', 'B@y.com, a@x.com', ' Agent Frameworks ', false, '2026-11-01', '2026-11-07', false)).toBe(before);
  });

  it('toggle on adds |hybrid, and only when there is a phrase', () => {
    const on = buildNewsletterCacheKey('custom', 'a@x.com', 'agent', true, '2026-11-01', '2026-11-07', true);
    expect(decode(on)).toBe('newsletter|2026-11-01_2026-11-07|a@x.com|agent|1|hybrid');
    const noPhrase = buildNewsletterCacheKey('custom', 'a@x.com', '  ', false, '2026-11-01', '2026-11-07', true);
    expect(noPhrase).toBe(buildNewsletterCacheKey('custom', 'a@x.com', '', false, '2026-11-01', '2026-11-07'));
  });
});

describe('parseNewsletterCacheKey (decision D-18)', () => {
  it('reads back what buildNewsletterCacheKey wrote', async () => {
    const { parseNewsletterCacheKey } = await import('@/lib/history-client');
    const hybrid = buildNewsletterCacheKey('custom', 'b@y.com, a@x.com', 'Agent Frameworks', true, '2026-11-01', '2026-11-07', true);
    expect(parseNewsletterCacheKey(hybrid)).toEqual({ phrase: 'agent frameworks', hybrid: true, bySource: true, senderFilter: 2 });
    const plain = buildNewsletterCacheKey('custom', '', '', false, '2026-11-01', '2026-11-07');
    expect(parseNewsletterCacheKey(plain)).toEqual({ phrase: '', hybrid: false, bySource: false, senderFilter: 0 });
  });

  it('returns null for other tabs, garbage, or an unknown suffix', async () => {
    const { parseNewsletterCacheKey, buildCacheKey } = await import('@/lib/history-client');
    expect(parseNewsletterCacheKey(buildCacheKey('general', 'week', undefined, 'ai'))).toBeNull();
    expect(parseNewsletterCacheKey('%%%not-base64')).toBeNull();
    expect(parseNewsletterCacheKey(btoa('newsletter|d|s|p|0|other'))).toBeNull();
  });
});
