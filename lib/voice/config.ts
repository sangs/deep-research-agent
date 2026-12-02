// Who sees voice input (design 17 §8). Server only; the UI hides the mic from this value,
// and the transcribe route checks it again.
//   VOICE_INPUT_ENABLED=true   turns the feature on (kill switch: unset or anything else)
//   VOICE_INPUT_SCOPE=all      every active user (P2); default: the owner only (P1)

import { isOwner, type SessionUser } from '@/lib/user-id';

export function voiceInputEnabledFor(user: SessionUser | null): boolean {
  if (!user || process.env.VOICE_INPUT_ENABLED !== 'true') return false;
  return process.env.VOICE_INPUT_SCOPE === 'all' || isOwner(user);
}

function envInt(name: string, fallback: number): number {
  const n = Number(process.env[name]);
  return Number.isInteger(n) && n > 0 ? n : fallback;
}

/** Abuse limits per user (design 17 §5.3); tunable without a deploy of new code. */
export const VOICE_LIMIT_PER_10_MIN = envInt('VOICE_LIMIT_PER_10_MIN', 20);
export const VOICE_LIMIT_PER_DAY = envInt('VOICE_LIMIT_PER_DAY', 200);
