// Voice input (design 17): WAV encode/validate, transcript insertion, silence auto-stop,
// and every check in POST /api/voice/transcribe. No database or Google calls.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { downsampleTo16k, encodeWav, parseWav, VOICE_SAMPLE_RATE } from '@/lib/voice/wav';
import { insertTranscript } from '@/lib/voice/insert';
import { replaceInBox } from '@/lib/text-edit';
import { SilenceDetector, NO_SPEECH_TIMEOUT_S } from '@/lib/voice/silence';

const tone = (seconds: number, rate = VOICE_SAMPLE_RATE) =>
  Float32Array.from({ length: Math.round(seconds * rate) }, (_, i) => 0.3 * Math.sin(i / 5));

describe('WAV', () => {
  it('round-trips: what the browser encodes, the route accepts with the right length', () => {
    const info = parseWav(new Uint8Array(encodeWav(tone(2.5))));
    expect(info).toEqual({ dataBytes: 2.5 * VOICE_SAMPLE_RATE * 2, seconds: 2.5 });
  });

  it('rejects other formats, rates, truncated or padded bodies', () => {
    const good = new Uint8Array(encodeWav(tone(1)));
    expect(parseWav(good.slice(0, 40))).toBeNull();
    expect(parseWav(good.slice(0, good.length - 2))).toBeNull(); // header length ≠ body
    const stereo = good.slice();
    new DataView(stereo.buffer).setUint16(22, 2, true);
    expect(parseWav(stereo)).toBeNull();
    const rate = good.slice();
    new DataView(rate.buffer).setUint32(24, 44_100, true);
    expect(parseWav(rate)).toBeNull();
    expect(parseWav(new TextEncoder().encode('not audio at all, definitely not RIFF....................'))).toBeNull();
  });

  it('downsamples 48 kHz to 16 kHz and refuses lower rates', () => {
    expect(downsampleTo16k(tone(1, 48_000), 48_000).length).toBe(16_000);
    expect(downsampleTo16k(tone(1, 44_100), 44_100).length).toBe(16_000);
    expect(() => downsampleTo16k(tone(1, 8_000), 8_000)).toThrow();
  });
});

describe('insertTranscript', () => {
  it('fills an empty box', () => {
    expect(insertTranscript('', 0, 0, ' hello world ')).toMatchObject({ value: 'hello world', caret: 11 });
  });
  it('appends with one space at the end of existing text', () => {
    expect(insertTranscript('compare', 7, 7, 'LoRA and QLoRA')).toMatchObject({ value: 'compare LoRA and QLoRA', caret: 22 });
  });
  it('replaces a selection and spaces both sides', () => {
    expect(insertTranscript('compare X with Y', 8, 9, 'LoRA')).toMatchObject({ value: 'compare LoRA with Y', caret: 12 });
    expect(insertTranscript('aXb', 1, 2, 'mid')).toMatchObject({ value: 'a mid b', caret: 5 });
  });
  it('ignores an empty transcript', () => {
    expect(insertTranscript('keep', 2, 2, '  ')).toMatchObject({ value: 'keep', caret: 2 });
  });
  it('says which range to replace and with what, for an undoable edit (D-22)', () => {
    expect(insertTranscript('compare', 7, 7, 'LoRA')).toMatchObject({ start: 7, end: 7, inserted: ' LoRA' });
    expect(insertTranscript('aXb', 1, 2, 'mid')).toMatchObject({ start: 1, end: 2, inserted: ' mid ' });
    expect(insertTranscript('keep', 2, 2, ' ')).toMatchObject({ start: 2, end: 2, inserted: '' });
  });
});

describe('replaceInBox (D-22)', () => {
  function box(value: string, extra: Partial<HTMLInputElement> = {}) {
    return {
      value,
      disabled: false,
      readOnly: false,
      focus: vi.fn(),
      setSelectionRange: vi.fn(),
      ...extra,
    } as unknown as HTMLInputElement;
  }

  it('inserts or deletes through the browser edit history', () => {
    const doc = { execCommand: vi.fn().mockReturnValue(true) };
    const el = box('compare');
    expect(replaceInBox(el, 7, 7, ' LoRA', doc)).toBe(true);
    expect(el.setSelectionRange).toHaveBeenCalledWith(7, 7);
    expect(doc.execCommand).toHaveBeenCalledWith('insertText', false, ' LoRA');
    expect(replaceInBox(el, 0, 7, '', doc)).toBe(true);
    expect(doc.execCommand).toHaveBeenLastCalledWith('delete', false);
  });

  it('reports failure so the caller sets the value itself', () => {
    expect(replaceInBox(box('x'), 0, 1, '', { execCommand: vi.fn().mockReturnValue(false) })).toBe(false);
    expect(replaceInBox(box('x'), 0, 1, 'y', { execCommand: vi.fn(() => { throw new Error('no'); }) })).toBe(false);
    expect(replaceInBox(box('x', { disabled: true }), 0, 1, '', { execCommand: vi.fn() })).toBe(false);
  });
});

describe('SilenceDetector', () => {
  it('stops 2 s after speech ends, not before', () => {
    const d = new SilenceDetector();
    expect(d.push(0.1, 1)).toBe(false);
    expect(d.push(0.001, 1.5)).toBe(false);
    expect(d.push(0.001, 0.5)).toBe(true);
  });
  it('stops when nobody speaks for the timeout', () => {
    const d = new SilenceDetector();
    expect(d.push(0.001, NO_SPEECH_TIMEOUT_S - 1)).toBe(false);
    expect(d.push(0.001, 1)).toBe(true);
    expect(d.speechDetected).toBe(false);
  });
});

// ── Route ─────────────────────────────────────────────────────────────────────
const session = vi.hoisted(() => ({ user: null as null | { id: string; email: string; role: 'owner' | 'member' } }));
const limits = vi.hoisted(() => ({ result: { ok: true } as { ok: true } | { ok: false; retryAfterSeconds: number }, calls: [] as unknown[][] }));
const recorded = vi.hoisted(() => [] as unknown[][]);
const access = vi.hoisted(() => ({ level: 'owner' as 'off' | 'owner' | 'all' }));
const aiPause = vi.hoisted(() => ({ paused: false })); // D-26
// Owner's choice on /admin (decision D-17) is unit-tested via its real logic in tests/isolation.test.ts;
// here it is the same rule over a test value.
vi.mock('@/lib/feature-access', () => ({
  featureAllowed: async (_f: string, u: { role: string } | null) =>
    !!u && process.env.VOICE_INPUT_ENABLED === 'true' && (access.level === 'all' || (access.level === 'owner' && u.role === 'owner')),
}));
const speech = vi.hoisted(() => ({ impl: async () => ({ text: 'secret words spoken', billedSeconds: 5 }) as { text: string; billedSeconds: number } }));

vi.mock('@/lib/user-id', () => ({
  sessionUser: async () => session.user,
  isOwner: (u: { role: string } | null) => u?.role === 'owner',
}));
vi.mock('@/lib/usage', () => ({
  aiPauseCheck: async () => (aiPause.paused ? Response.json({ error: 'ai_paused', reason: 'owner' }, { status: 503 }) : null),
  checkWindowLimit: async (...args: unknown[]) => {
    limits.calls.push(args);
    return limits.result;
  },
  recordUsage: async (...args: unknown[]) => {
    recorded.push(args);
  },
}));
vi.mock('@/lib/speech', async (orig) => ({
  ...(await orig<typeof import('@/lib/speech')>()),
  transcribe: (...a: unknown[]) => (speech.impl as (...x: unknown[]) => Promise<unknown>)(...a),
}));

const OWNER = { id: 'owner-1', email: 'o@example.com', role: 'owner' as const };
const MEMBER = { id: 'member-1', email: 'm@example.com', role: 'member' as const };

async function post(body: BodyInit, type = 'audio/wav') {
  const { POST } = await import('@/app/api/voice/transcribe/route');
  return POST(new Request('http://localhost:3001/api/voice/transcribe', { method: 'POST', headers: { 'Content-Type': type }, body }));
}

describe('POST /api/voice/transcribe', () => {
  const env = { ...process.env };
  let logs: string[];
  beforeEach(() => {
    process.env.VOICE_INPUT_ENABLED = 'true';
    access.level = 'owner';
    session.user = OWNER;
    limits.result = { ok: true };
    limits.calls = [];
    aiPause.paused = false;
    recorded.length = 0;
    speech.impl = async () => ({ text: 'secret words spoken', billedSeconds: 5 });
    logs = [];
    for (const level of ['log', 'info', 'warn', 'error'] as const) {
      vi.spyOn(console, level).mockImplementation((...a: unknown[]) => void logs.push(a.map(String).join(' ')));
    }
  });
  afterEach(() => {
    process.env = { ...env };
    vi.restoreAllMocks();
  });

  it('401 when signed out', async () => {
    session.user = null;
    expect((await post(encodeWav(tone(1)))).status).toBe(401);
  });

  it('404 when the kill switch is off, when the owner set Off, and for members while it is Owner only', async () => {
    process.env.VOICE_INPUT_ENABLED = 'false';
    expect((await post(encodeWav(tone(1)))).status).toBe(404);
    process.env.VOICE_INPUT_ENABLED = 'true';
    session.user = MEMBER;
    expect((await post(encodeWav(tone(1)))).status).toBe(404);
    access.level = 'all';
    expect((await post(encodeWav(tone(1)))).status).toBe(200);
    session.user = OWNER;
    access.level = 'off';
    expect((await post(encodeWav(tone(1)))).status).toBe(404);
  });

  it('rejects other content types, bad audio, over 2 MB and over 60 s, before any limit or Google call', async () => {
    expect((await post(encodeWav(tone(1)), 'audio/webm')).status).toBe(415);
    expect((await post(new Uint8Array(100))).status).toBe(400);
    expect((await post(new Uint8Array(2 * 1024 * 1024 + 1))).status).toBe(413);
    expect((await post(encodeWav(tone(62)))).status).toBe(413);
    expect(limits.calls).toHaveLength(0);
  });

  it('429 with Retry-After when a limit is hit, and Google is not called', async () => {
    limits.result = { ok: false, retryAfterSeconds: 42 };
    let called = false;
    speech.impl = async () => ((called = true), { text: 'x', billedSeconds: 1 });
    const res = await post(encodeWav(tone(1)));
    expect(res.status).toBe(429);
    expect(res.headers.get('Retry-After')).toBe('42');
    expect(called).toBe(false);
  });

  it('503 when AI spend is paused (D-26): Google is not called and nothing is recorded', async () => {
    aiPause.paused = true;
    let called = false;
    speech.impl = async () => ((called = true), { text: 'x', billedSeconds: 1 });
    const res = await post(encodeWav(tone(1)));
    expect(res.status).toBe(503);
    expect(await res.json()).toMatchObject({ error: 'ai_paused' });
    expect(called).toBe(false);
    expect(recorded).toHaveLength(0);
    expect(limits.calls).toHaveLength(0); // refused before using a rate-limit slot
  });

  it('checks both windows (20 per 10 min, 200 per day), returns the text and records the cost', async () => {
    const res = await post(encodeWav(tone(3)));
    expect(res.status).toBe(200);
    expect(res.headers.get('Cache-Control')).toBe('no-store');
    expect(await res.json()).toEqual({ text: 'secret words spoken', seconds: 5 });
    expect(limits.calls).toEqual([
      ['owner-1', 'voice_10m', 600, 20],
      ['owner-1', 'voice_day', 86_400, 200],
    ]);
    expect(recorded).toHaveLength(1);
    const [userId, , feature, , items] = recorded[0] as [string, string, string, string, { costUsd: number; provider: string }[]];
    expect([userId, feature, items[0].provider]).toEqual(['owner-1', 'voice', 'google-speech']);
    expect(items[0].costUsd).toBeCloseTo((5 / 60) * 0.016, 10);
  });

  it('maps a Speech failure to 502', async () => {
    const { SpeechError } = await import('@/lib/speech');
    speech.impl = async () => {
      throw new SpeechError('Speech recognize failed: 403 PERMISSION_DENIED', 403);
    };
    const res = await post(encodeWav(tone(1)));
    expect(res.status).toBe(502);
    expect(await res.json()).toEqual({ error: 'speech_failed' });
  });

  it('never writes the transcript or audio to the logs', async () => {
    await post(encodeWav(tone(1)));
    expect(logs.length).toBeGreaterThan(0);
    expect(logs.join('\n')).not.toMatch(/secret words/);
    expect(logs.join('\n')).not.toMatch(/RIFF|UklGR/); // raw or base64 WAV
  });
});

describe('phrase hints', () => {
  it('stay within the size Chirp 3 honours (decision D-8)', async () => {
    const { VOICE_PHRASES, VOICE_PHRASES_MAX } = await import('@/lib/voice-phrases');
    expect(VOICE_PHRASES.length).toBeLessThanOrEqual(VOICE_PHRASES_MAX);
    expect(new Set(VOICE_PHRASES).size).toBe(VOICE_PHRASES.length);
  });
});
