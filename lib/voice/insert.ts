// Where a transcript lands in the input box (design 17 §5.2): replaces the selection or
// goes in at the cursor, with single spaces against existing text. Never submits.

export function insertTranscript(
  value: string,
  selectionStart: number | null,
  selectionEnd: number | null,
  transcript: string,
): { value: string; caret: number } {
  const text = transcript.trim();
  if (!text) return { value, caret: selectionEnd ?? value.length };
  const start = selectionStart ?? value.length;
  const end = selectionEnd ?? start;
  const before = value.slice(0, start);
  const after = value.slice(end);
  const lead = before && !/\s$/.test(before) ? ' ' : '';
  const trail = after && !/^\s/.test(after) ? ' ' : '';
  const inserted = lead + text + trail;
  return { value: before + inserted + after, caret: before.length + lead.length + text.length };
}
