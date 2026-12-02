// 16 kHz mono 16-bit PCM WAV: the one audio format voice input sends (design 17 §5.2).
// The browser encodes with encodeWav; the transcribe route checks the header with
// parseWav before anything is sent to Google. Pure functions, no DOM or Node APIs.

export const VOICE_SAMPLE_RATE = 16_000;
export const VOICE_MAX_SECONDS = 60;
/** 60 s × 16 kHz × 2 bytes + header ≈ 1.92 MB; 2 MB leaves room and stays far under Vercel's 4.5 MB body limit. */
export const VOICE_MAX_BYTES = 2 * 1024 * 1024;

const HEADER_BYTES = 44;

/** Average-downsample `input` (any rate ≥ 16 kHz) to 16 kHz. */
export function downsampleTo16k(input: Float32Array, inputRate: number): Float32Array {
  if (inputRate === VOICE_SAMPLE_RATE) return input;
  if (inputRate < VOICE_SAMPLE_RATE) throw new Error(`Input sample rate ${inputRate} is below 16 kHz`);
  const ratio = inputRate / VOICE_SAMPLE_RATE;
  const out = new Float32Array(Math.floor(input.length / ratio));
  for (let i = 0; i < out.length; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(Math.floor((i + 1) * ratio), input.length);
    let sum = 0;
    for (let j = start; j < end; j++) sum += input[j];
    out[i] = end > start ? sum / (end - start) : 0;
  }
  return out;
}

/** 16 kHz mono float samples (-1..1) → WAV bytes (PCM 16-bit little-endian). */
export function encodeWav(samples: Float32Array): ArrayBuffer {
  const dataBytes = samples.length * 2;
  const buf = new ArrayBuffer(HEADER_BYTES + dataBytes);
  const v = new DataView(buf);
  const ascii = (offset: number, s: string) => [...s].forEach((c, i) => v.setUint8(offset + i, c.charCodeAt(0)));
  ascii(0, 'RIFF');
  v.setUint32(4, 36 + dataBytes, true);
  ascii(8, 'WAVE');
  ascii(12, 'fmt ');
  v.setUint32(16, 16, true); // fmt chunk size
  v.setUint16(20, 1, true); // PCM
  v.setUint16(22, 1, true); // mono
  v.setUint32(24, VOICE_SAMPLE_RATE, true);
  v.setUint32(28, VOICE_SAMPLE_RATE * 2, true); // byte rate
  v.setUint16(32, 2, true); // block align
  v.setUint16(34, 16, true); // bits per sample
  ascii(36, 'data');
  v.setUint32(40, dataBytes, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(HEADER_BYTES + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buf;
}

export interface WavInfo {
  seconds: number;
  dataBytes: number;
}

/** Validates a WAV produced by encodeWav. Returns null for anything else
 *  (other formats, rates, channel counts, or a header that doesn't match the body). */
export function parseWav(bytes: Uint8Array): WavInfo | null {
  if (bytes.byteLength < HEADER_BYTES) return null;
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const tag = (offset: number) => String.fromCharCode(...bytes.subarray(offset, offset + 4));
  if (tag(0) !== 'RIFF' || tag(8) !== 'WAVE' || tag(12) !== 'fmt ' || tag(36) !== 'data') return null;
  if (v.getUint16(20, true) !== 1 || v.getUint16(22, true) !== 1) return null; // PCM, mono
  if (v.getUint32(24, true) !== VOICE_SAMPLE_RATE || v.getUint16(34, true) !== 16) return null;
  const dataBytes = v.getUint32(40, true);
  if (dataBytes !== bytes.byteLength - HEADER_BYTES || dataBytes % 2 !== 0) return null;
  return { dataBytes, seconds: dataBytes / 2 / VOICE_SAMPLE_RATE };
}
