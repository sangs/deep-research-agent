// Who sees voice input (design 17 §8). Server only; the UI hides the mic from this value,
// and the transcribe route checks it again.
//   VOICE_INPUT_ENABLED=true   turns the feature on (kill switch: unset or anything else)
//   VOICE_INPUT_SCOPE=all      every active user (P2); default: the owner only (P1)

import { isOwner, type SessionUser } from '@/lib/user-id';

export function voiceInputEnabledFor(user: SessionUser | null): boolean {
  if (!user || process.env.VOICE_INPUT_ENABLED !== 'true') return false;
  return process.env.VOICE_INPUT_SCOPE === 'all' || isOwner(user);
}

export { VOICE_LIMIT_PER_10_MIN, VOICE_LIMIT_PER_DAY } from './limits';
