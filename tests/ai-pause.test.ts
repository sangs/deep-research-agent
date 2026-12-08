// AI spend pause rules (decision D-26). Same cases as backend/tests/test_ai_pause.py: both evaluate()s must agree.
import { describe, expect, it } from 'vitest';
import { evaluate } from '@/lib/ai-pause';
import { blockedRunMessage } from '@/lib/usage-client';

const CASES: [Record<string, unknown>, number, 'owner' | 'limit' | null][] = [
  [{}, 0, null],
  [{}, 19.99, null],
  [{}, 20, 'limit'],
  [{ paused: true }, 0, 'owner'],
  [{ paused: true, override_month: '2026-12' }, 25, 'owner'],
  [{ override_month: '2026-12' }, 25, null],
  [{ override_month: '2026-11' }, 25, 'limit'],
  [{ limit_usd: 30 }, 25, null],
  [{ limit_usd: 0 }, 20, 'limit'],
];

describe('AI spend pause rules', () => {
  it.each(CASES)('%j with $%d spent -> %s', (value, spent, reason) => {
    const s = evaluate(value, spent, '2026-12');
    expect(s.reason).toBe(reason);
    expect(s.paused).toBe(reason !== null);
  });

  it('counts skipped runs per month only', () => {
    const v = { skipped: { month: '2026-11', count: 7, last_at: 1, last_what: 'x' } };
    expect(evaluate(v, 0, '2026-12').skipped.count).toBe(0);
    expect(evaluate({ skipped: { ...v.skipped, month: '2026-12' } }, 0, '2026-12').skipped.count).toBe(7);
  });

  it('tells the user why a run was refused', () => {
    expect(blockedRunMessage({ error: 'ai_paused', reason: 'limit' })).toMatch(/this month's limit/);
    expect(blockedRunMessage({ error: 'ai_paused', reason: 'owner' })).toMatch(/paused by the owner/);
  });
});
