// Phrase hints sent with every voice request (decision D-8, design 17 §10).
// Only words Chirp 3 actually mishears go here; it already gets common names right
// (Anthropic, OpenAI, DeepMind, LangChain, Claude, Gemini) without help.
//
// Keep the list SHORT (≤ 12) and most-misheard first. Tested 2026-12-02 on the P0 clips:
// with a 74-name list "pgvector" was ignored unless it was among the first ~7, and a
// higher boost (15, 20) didn't help; lists of ≤ 12 fixed "pgvector", "LoRA" and "Llama"
// every time. Add a word only when users report it being misheard, and re-run the clip
// check when the list changes.

export const VOICE_PHRASE_BOOST = 10;
export const VOICE_PHRASES_MAX = 12;

export const VOICE_PHRASES: readonly string[] = [
  'pgvector', 'LoRA', 'QLoRA', 'Llama', 'LlamaIndex', 'vLLM', 'DSPy', 'n8n', 'SWE-bench', 'GRPO', 'Qwen', 'MCP',
];
