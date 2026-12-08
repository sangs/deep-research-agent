// POST /api/voice/transcribe — speech → text for the input box (design 17, option B).
// Body: audio/wav, 16 kHz mono 16-bit, ≤ 60 s, ≤ 2 MB. Returns { text, seconds }.
// The transcript is treated exactly like typed text: it only fills the box and is never
// submitted from here. Audio and transcript are never logged or stored; logs carry
// user id, bytes, seconds, latency and status only (§5.3).

import { randomUUID } from 'crypto';
import { sessionUser } from '@/lib/user-id';
import { aiPauseCheck, checkWindowLimit, recordUsage } from '@/lib/usage';
import { SpeechError, SPEECH_MODEL, speechCostUsd, transcribe } from '@/lib/speech';
import { VOICE_LIMIT_PER_10_MIN, VOICE_LIMIT_PER_DAY, voiceInputEnabledFor } from '@/lib/voice/config';
import { parseWav, VOICE_MAX_BYTES, VOICE_MAX_SECONDS } from '@/lib/voice/wav';

export const runtime = 'nodejs';

const NO_STORE = { 'Cache-Control': 'no-store' };

function reply(body: object, status: number, headers: Record<string, string> = {}) {
  return Response.json(body, { status, headers: { ...NO_STORE, ...headers } });
}

function log(fields: Record<string, string | number>) {
  console.info('[api/voice/transcribe]', JSON.stringify(fields));
}

export async function POST(req: Request): Promise<Response> {
  const started = Date.now();
  const user = await sessionUser();
  if (!user) return reply({ error: 'Unauthorized' }, 401);
  // Off, or not this user's rollout phase: behave as if the route doesn't exist.
  if (!(await voiceInputEnabledFor(user))) return reply({ error: 'Not found' }, 404);

  if ((req.headers.get('content-type') ?? '').split(';')[0].trim() !== 'audio/wav') {
    return reply({ error: 'unsupported_media_type' }, 415);
  }
  const declared = Number(req.headers.get('content-length'));
  if (Number.isFinite(declared) && declared > VOICE_MAX_BYTES) return reply({ error: 'too_large' }, 413);
  const audio = new Uint8Array(await req.arrayBuffer());
  if (audio.byteLength > VOICE_MAX_BYTES) return reply({ error: 'too_large' }, 413);
  const wav = parseWav(audio);
  if (!wav) return reply({ error: 'invalid_audio' }, 400);
  if (wav.seconds > VOICE_MAX_SECONDS + 0.5) return reply({ error: 'too_long' }, 413);
  if (wav.seconds < 0.2) return reply({ text: '', seconds: 0 }, 200);

  const paused = await aiPauseCheck('Voice'); // D-26: the AI spend pause covers speech too
  if (paused) {
    log({ user: user.id, status: 503, bucket: 'ai_paused' });
    return paused;
  }

  for (const [bucket, windowSeconds, limit] of [
    ['voice_10m', 600, VOICE_LIMIT_PER_10_MIN],
    ['voice_day', 86_400, VOICE_LIMIT_PER_DAY],
  ] as const) {
    const r = await checkWindowLimit(user.id, bucket, windowSeconds, limit);
    if (!r.ok) {
      log({ user: user.id, status: 429, bucket });
      return reply({ error: 'rate_limited', retryAfterSeconds: r.retryAfterSeconds }, 429, {
        'Retry-After': String(r.retryAfterSeconds),
      });
    }
  }

  try {
    const { text, billedSeconds } = await transcribe(audio);
    const tz = req.headers.get('x-timezone') ?? 'UTC';
    await recordUsage(user.id, tz, 'voice', randomUUID(), [
      { provider: 'google-speech', model: SPEECH_MODEL, costUsd: speechCostUsd(billedSeconds) },
    ]).catch((e) => console.error('[api/voice/transcribe] recording usage failed:', e instanceof Error ? e.message : e));
    log({ user: user.id, status: 200, bytes: audio.byteLength, seconds: billedSeconds, latency_ms: Date.now() - started });
    return reply({ text, seconds: billedSeconds }, 200);
  } catch (e) {
    const upstream = e instanceof SpeechError ? e.status : 0;
    log({ user: user.id, status: 502, upstream, bytes: audio.byteLength, latency_ms: Date.now() - started });
    console.error('[api/voice/transcribe] speech failed:', e instanceof Error ? e.message : 'unknown error');
    return reply({ error: 'speech_failed' }, 502);
  }
}
