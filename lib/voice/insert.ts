// Where a transcript lands in the input box (design 17 §5.2): replaces the selection or
// goes in at the cursor, with single spaces against existing text. Never submits.

export function insertTranscript(
  value: string,
  selectionStart: number | null,
  selectionEnd: number | null,
  transcript: string,
): { value: string; caret: number; start: number; end: number; inserted: string } {
  const text = transcript.trim();
  if (!text) {
    const at = selectionEnd ?? value.length;
    return { value, caret: at, start: at, end: at, inserted: '' };
  }
  const start = selectionStart ?? value.length;
  const end = selectionEnd ?? start;
  const before = value.slice(0, start);
  const after = value.slice(end);
  const lead = before && !/\s$/.test(before) ? ' ' : '';
  const trail = after && !/^\s/.test(after) ? ' ' : '';
  const inserted = lead + text + trail;
  return { value: before + inserted + after, caret: before.length + lead.length + text.length, start, end, inserted };
}
