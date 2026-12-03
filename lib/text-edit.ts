// Edits to a text box that go through the browser's own edit history (decision D-22), so
// Cmd/Ctrl+Z undoes them like typing: a voice dictation, or clearing the box.
//
// React sets controlled values directly, which the browser can't undo; `insertText` / `delete`
// instead edit the box as if typed and fire a normal `input` event, which updates React state.
// `execCommand` is a legacy API that every current browser still supports. When it refuses
// (returns false or throws), the caller sets the value itself, as before (not undoable).

export type TextBox = HTMLInputElement | HTMLTextAreaElement;

/** Replace characters [start, end) of `el` with `text`. True when the browser did it. */
export function replaceInBox(el: TextBox, start: number, end: number, text: string, doc: Pick<Document, 'execCommand'> = document): boolean {
  if (el.disabled || el.readOnly) return false;
  try {
    el.focus();
    el.setSelectionRange(start, end);
    if (text) return doc.execCommand('insertText', false, text);
    return start === end || doc.execCommand('delete', false);
  } catch {
    return false;
  }
}
