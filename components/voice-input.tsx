'use client';

// Push-to-talk mic button for any text box (design 17, option B). Records 16 kHz mono WAV in
// the browser, sends it to /api/voice/transcribe and puts the text into `target` at the cursor
// (replacing a selection), exactly as if typed. Never submits.
// Keyboard: Alt+V in the box starts/stops (decision D-16: only the focused box's mic reacts,
// since hidden tabs stay mounted), Esc cancels (nothing sent), Enter while recording stops and
// transcribes (it doesn't submit the form). The text goes in through the browser's edit history,
// so Cmd/Ctrl+Z undoes a dictation (decision D-22).

import { type RefObject, useCallback, useEffect, useRef, useState } from 'react';
import { useAccount } from '@/context/account-context';
import { insertTranscript } from '@/lib/voice/insert';
import { replaceInBox, type TextBox } from '@/lib/text-edit';
import { Mic, Loader2, Square } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { getBrowserTimezone } from '@/lib/date-utils';
import { downsampleTo16k, encodeWav, VOICE_MAX_SECONDS } from '@/lib/voice/wav';
import { rms, SilenceDetector } from '@/lib/voice/silence';

type Phase = 'idle' | 'recording' | 'transcribing';

interface Recording {
  stream: MediaStream;
  ctx: AudioContext;
  node: AudioWorkletNode;
  chunks: Float32Array[];
  samples: number;
  detector: SilenceDetector;
}

const MESSAGES = {
  blocked: "Allow microphone in your browser's site settings",
  unsupported: 'Open in Safari or Chrome to use voice',
  noSpeech: "Didn't catch that — try again",
  limit: 'Voice limit reached — type instead',
  paused: 'AI spend is paused — type instead',
  failed: "Voice didn't work — try again or type",
};

interface VoiceInputProps {
  /** The box the text goes into. */
  target: RefObject<TextBox | null>;
  /** The box's current value and setter (controlled input). */
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
  /** Position classes for the wrapper, e.g. `absolute right-1 bottom-1` (default `relative`). */
  className?: string;
}

/** Mic for a text box, or nothing when voice input isn't enabled for this user. */
export function VoiceInput(props: VoiceInputProps) {
  const { voiceInput } = useAccount();
  return voiceInput ? <VoiceButton {...props} /> : null;
}

function VoiceButton({ target, value, onChange, disabled, className = 'relative' }: VoiceInputProps) {
  const onTranscript = useCallback(
    (text: string) => {
      const el = target.current;
      const next = insertTranscript(value, el?.selectionStart ?? null, el?.selectionEnd ?? null, text);
      // Through the browser's edit history, so Cmd/Ctrl+Z undoes the dictation (D-22).
      if (!el || !replaceInBox(el, next.start, next.end, next.inserted)) onChange(next.value);
      requestAnimationFrame(() => {
        el?.focus();
        el?.setSelectionRange(next.caret, next.caret);
      });
    },
    [target, value, onChange],
  );
  const [phase, setPhase] = useState<Phase>('idle');
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [elapsed, setElapsed] = useState(0);
  const [level, setLevel] = useState(0);
  const rec = useRef<Recording | null>(null);
  const lastMeter = useRef(0);

  const release = useCallback(() => {
    const r = rec.current;
    rec.current = null;
    if (!r) return;
    r.node.port.onmessage = null;
    r.node.disconnect();
    r.stream.getTracks().forEach((t) => t.stop());
    void r.ctx.close().catch(() => {});
  }, []);

  useEffect(() => release, [release]);

  const send = useCallback(
    async (r: Recording) => {
      setPhase('transcribing');
      setStatus('Transcribing…');
      try {
        if (!r.detector.speechDetected) throw new Error('noSpeech');
        const all = new Float32Array(r.samples);
        let offset = 0;
        for (const c of r.chunks) {
          all.set(c, offset);
          offset += c.length;
        }
        const wav = encodeWav(downsampleTo16k(all, r.ctx.sampleRate));
        const res = await fetch('/api/voice/transcribe', {
          method: 'POST',
          headers: { 'Content-Type': 'audio/wav', 'X-Timezone': getBrowserTimezone() },
          body: wav,
        });
        if (res.status === 429) throw new Error('limit');
        if (res.status === 503) throw new Error('paused'); // D-26 AI spend pause
        if (!res.ok) throw new Error('failed');
        const { text } = (await res.json()) as { text: string };
        if (!text.trim()) throw new Error('noSpeech');
        onTranscript(text);
        setStatus('Inserted');
        setError('');
      } catch (e) {
        const key = (e instanceof Error ? e.message : 'failed') as keyof typeof MESSAGES;
        setError(MESSAGES[key] ?? MESSAGES.failed);
        setStatus('');
      } finally {
        setPhase('idle');
      }
    },
    [onTranscript],
  );

  const stop = useCallback(
    (cancel: boolean) => {
      const r = rec.current;
      if (!r) return;
      release();
      if (cancel) {
        setPhase('idle');
        setStatus('Cancelled');
        return;
      }
      void send(r);
    },
    [release, send],
  );

  const start = useCallback(async () => {
    setError('');
    if (!navigator.mediaDevices?.getUserMedia || typeof AudioWorkletNode === 'undefined') {
      setError(MESSAGES.unsupported);
      return;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
    } catch (e) {
      setError(e instanceof DOMException && e.name === 'NotAllowedError' ? MESSAGES.blocked : MESSAGES.unsupported);
      return;
    }
    // Native device rate: Firefox can't connect a mic to a context at a different rate.
    const ctx = new AudioContext();
    try {
      await ctx.audioWorklet.addModule('/voice-recorder-worklet.js');
    } catch {
      stream.getTracks().forEach((t) => t.stop());
      void ctx.close();
      setError(MESSAGES.unsupported);
      return;
    }
    const node = new AudioWorkletNode(ctx, 'voice-recorder');
    const r: Recording = { stream, ctx, node, chunks: [], samples: 0, detector: new SilenceDetector() };
    rec.current = r;
    node.port.onmessage = (ev: MessageEvent<Float32Array>) => {
      if (rec.current !== r) return;
      const chunk = ev.data;
      r.chunks.push(chunk);
      r.samples += chunk.length;
      const seconds = r.samples / ctx.sampleRate;
      const lvl = rms(chunk);
      const now = performance.now();
      if (now - lastMeter.current > 100) {
        lastMeter.current = now;
        setLevel(Math.min(1, lvl * 8));
        setElapsed(Math.floor(seconds));
      }
      if (r.detector.push(lvl, chunk.length / ctx.sampleRate) || seconds >= VOICE_MAX_SECONDS) stop(false);
    };
    ctx.createMediaStreamSource(stream).connect(node);
    setElapsed(0);
    setPhase('recording');
    setStatus('Listening…');
  }, [stop]);

  const toggle = useCallback(() => {
    if (phase === 'recording') stop(false);
    else if (phase === 'idle' && !disabled) void start();
  }, [phase, disabled, start, stop]);

  // Keyboard shortcuts. Capture phase, so Enter while recording never reaches the form.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey && e.code === 'KeyV' && (phase === 'recording' || document.activeElement === target.current)) {
        e.preventDefault(); // macOS Option+V would otherwise type "√"
        toggle();
      } else if (phase === 'recording' && (e.key === 'Escape' || e.key === 'Enter')) {
        e.preventDefault();
        e.stopPropagation();
        stop(e.key === 'Escape');
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [phase, toggle, stop, target]);

  // Input disabled (a run started) while recording: cancel, as the box can't take text.
  useEffect(() => {
    if (disabled && phase === 'recording') stop(true);
  }, [disabled, phase, stop]);

  const recording = phase === 'recording';
  return (
    // className sets the position (default `relative`); the error line hangs below it either way.
    <div className={`flex items-center gap-2 ${className}`}>
      {recording && (
        <span className="flex items-center gap-1.5 text-xs tabular-nums text-muted-foreground" aria-hidden>
          <span className="h-2 w-2 rounded-full bg-destructive animate-pulse" />
          0:{String(elapsed).padStart(2, '0')}
          <span className="h-1.5 w-10 overflow-hidden rounded-full bg-muted">
            <span className="block h-full bg-primary transition-[width]" style={{ width: `${Math.round(level * 100)}%` }} />
          </span>
        </span>
      )}
      <Button
        type="button"
        variant="ghost"
        size="icon"
        onClick={toggle}
        disabled={(disabled && !recording) || phase === 'transcribing'}
        aria-label={recording ? 'Stop voice input' : 'Start voice input'}
        aria-pressed={recording}
        title={recording ? 'Stop (Enter) · Cancel (Esc)' : 'Speak instead of typing (Alt+V in the box)'}
        className={`h-10 w-10 rounded-lg ${recording ? 'text-destructive' : 'text-muted-foreground hover:text-foreground'}`}
      >
        {phase === 'transcribing' ? (
          <Loader2 className="h-4 w-4 animate-spin" />
        ) : recording ? (
          <Square className="h-3.5 w-3.5" />
        ) : (
          <Mic className="h-4 w-4" />
        )}
      </Button>
      <span className="sr-only" aria-live="polite">
        {error || status}
      </span>
      {error && (
        <span role="alert" className="absolute right-0 top-full mt-2 whitespace-nowrap text-xs text-destructive">
          {error}
        </span>
      )}
    </div>
  );
}
