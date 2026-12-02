// Auto-stop for voice input (design 17 §5.1): stop ~2 s after the speaker goes quiet,
// or after 8 s if nobody speaks at all. Pure; fed one audio chunk at a time.

export function rms(samples: Float32Array): number {
  let sum = 0;
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
  return samples.length ? Math.sqrt(sum / samples.length) : 0;
}

export const SPEECH_RMS = 0.02;
export const SILENCE_AFTER_SPEECH_S = 2;
export const NO_SPEECH_TIMEOUT_S = 8;

export class SilenceDetector {
  private heardSpeech = false;
  private quietSeconds = 0;
  private totalSeconds = 0;

  /** Feed a chunk of `seconds` length with level `level` (RMS). Returns true when recording should stop. */
  push(level: number, seconds: number): boolean {
    this.totalSeconds += seconds;
    if (level >= SPEECH_RMS) {
      this.heardSpeech = true;
      this.quietSeconds = 0;
      return false;
    }
    this.quietSeconds += seconds;
    return this.heardSpeech ? this.quietSeconds >= SILENCE_AFTER_SPEECH_S : this.totalSeconds >= NO_SPEECH_TIMEOUT_S;
  }

  get speechDetected(): boolean {
    return this.heardSpeech;
  }
}
