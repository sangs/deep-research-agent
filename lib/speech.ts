// Cloud Speech-to-Text v2 sync `recognize` with Chirp 3 (design 17, option B). Server only.
// Calls Google as GCP_VOICE_SA_EMAIL (voice-stt@, roles/speech.client only) through
// Workload Identity Federation; locally with the developer's gcloud login.
// The audio and transcript are never logged or stored here.

import { serviceAccountAccessToken, usingLocalGcloud } from './gcp-wif';
import { VOICE_PHRASES, VOICE_PHRASE_BOOST } from './voice-phrases';

/** Google pricing page, checked 2026-11-25: $0.016/min (V2 standard, covers Chirp). Billed per whole second (P0). */
export const SPEECH_USD_PER_MINUTE = 0.016;
export const SPEECH_MODEL = 'chirp_3';
const LOCATION = 'us';
const TIMEOUT_MS = 15_000;

export class SpeechError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export interface Transcription {
  text: string;
  billedSeconds: number;
}

function project(): string {
  const p = process.env.GCP_PROJECT_NUMBER;
  if (!p) throw new SpeechError('GCP_PROJECT_NUMBER is not set', 500);
  return p;
}

/** "5s" / "4.5s" → seconds. */
function parseDuration(d: unknown): number {
  const n = typeof d === 'string' ? Number.parseFloat(d) : NaN;
  return Number.isFinite(n) ? n : 0;
}

export async function transcribe(wav: Uint8Array): Promise<Transcription> {
  const sa = process.env.GCP_VOICE_SA_EMAIL;
  const token = await serviceAccountAccessToken(sa);
  const headers: Record<string, string> = { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' };
  if (usingLocalGcloud(sa)) headers['x-goog-user-project'] = project();

  const res = await fetch(
    `https://${LOCATION}-speech.googleapis.com/v2/projects/${project()}/locations/${LOCATION}/recognizers/_:recognize`,
    {
      method: 'POST',
      headers,
      signal: AbortSignal.timeout(TIMEOUT_MS),
      body: JSON.stringify({
        config: {
          autoDecodingConfig: {},
          model: SPEECH_MODEL,
          languageCodes: ['en-US'],
          features: { enableAutomaticPunctuation: true },
          adaptation: {
            phraseSets: [{ inlinePhraseSet: { phrases: VOICE_PHRASES.map((value) => ({ value, boost: VOICE_PHRASE_BOOST })) } }],
          },
        },
        content: Buffer.from(wav).toString('base64'),
      }),
    },
  );
  if (!res.ok) {
    // Google's error body names the problem, never the audio; keep only its status line.
    const body = await res.json().catch(() => null);
    throw new SpeechError(`Speech recognize failed: ${res.status} ${body?.error?.status ?? ''}`.trim(), res.status);
  }
  const data = await res.json();
  const text = (data.results ?? [])
    .map((r: { alternatives?: { transcript?: string }[] }) => r.alternatives?.[0]?.transcript ?? '')
    .join(' ')
    .replace(/\s+/g, ' ')
    .trim();
  return { text, billedSeconds: parseDuration(data.metadata?.totalBilledDuration) };
}

export function speechCostUsd(billedSeconds: number): number {
  return (billedSeconds / 60) * SPEECH_USD_PER_MINUTE;
}
