// Voice abuse limits per user (design 17 §5.3); tunable by env without code changes.
// No imports, so lib/usage.ts can show them on /usage without pulling in auth.

function envInt(name: string, fallback: number): number {
  const n = Number(process.env[name]);
  return Number.isInteger(n) && n > 0 ? n : fallback;
}

export const VOICE_LIMIT_PER_10_MIN = envInt('VOICE_LIMIT_PER_10_MIN', 20);
export const VOICE_LIMIT_PER_DAY = envInt('VOICE_LIMIT_PER_DAY', 200);
