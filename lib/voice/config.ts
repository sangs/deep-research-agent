// Who sees voice input. Server only; the UI hides the mic from this value, and the
// transcribe route checks it again. The owner chooses Off / Owner only / Everyone on /admin;
// VOICE_INPUT_ENABLED=true is the server kill switch (decision D-17, lib/feature-access.ts).

import { featureAllowed } from '@/lib/feature-access';
import type { SessionUser } from '@/lib/user-id';

export function voiceInputEnabledFor(user: SessionUser | null): Promise<boolean> {
  return featureAllowed('voice_input', user);
}

export { VOICE_LIMIT_PER_10_MIN, VOICE_LIMIT_PER_DAY } from './limits';
