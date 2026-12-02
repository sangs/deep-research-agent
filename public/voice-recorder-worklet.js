// AudioWorklet for voice input (components/voice-input.tsx, design 17 §5.2).
// Copies mono mic samples at the device's native rate to the main thread, which
// downsamples to 16 kHz and encodes WAV. Runs on the audio thread; no network access.
class VoiceRecorderProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel && channel.length) this.port.postMessage(channel.slice(0));
    return true;
  }
}
registerProcessor('voice-recorder', VoiceRecorderProcessor);
