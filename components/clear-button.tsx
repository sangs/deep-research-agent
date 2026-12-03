'use client';

// × inside a search box, and Esc in the box, clear it (decision D-22). Clearing goes through the
// browser's edit history, so Cmd/Ctrl+Z brings the text back. Renders nothing when the box is
// empty or disabled; Esc still works whenever the box has text.

import { type RefObject, useEffect } from 'react';
import { X } from 'lucide-react';
import { replaceInBox, type TextBox } from '@/lib/text-edit';

interface ClearButtonProps {
  target: RefObject<TextBox | null>;
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  className?: string;
}

function clearBox(target: RefObject<TextBox | null>, onChange: (value: string) => void) {
  const el = target.current;
  if (!el || !replaceInBox(el, 0, el.value.length, '')) onChange('');
  el?.focus();
}

export function ClearButton({ target, value, onChange, disabled = false, className = '' }: ClearButtonProps) {
  useEffect(() => {
    const el: HTMLElement | null = target.current;
    if (!el) return;
    const onKey = (e: KeyboardEvent) => {
      const box = target.current;
      // Voice input handles Esc first while recording (capture phase) and stops it there.
      if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing || !box?.value || box.disabled) return;
      e.preventDefault();
      clearBox(target, onChange);
    };
    el.addEventListener('keydown', onKey);
    return () => el.removeEventListener('keydown', onKey);
  }, [target, onChange]);

  if (!value || disabled) return null;
  return (
    <button
      type="button"
      onMouseDown={(e) => e.preventDefault()} // keep focus (and the caret) in the box
      onClick={() => clearBox(target, onChange)}
      aria-label="Clear"
      title="Clear (Esc) · undo with ⌘Z / Ctrl+Z"
      className={`inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring ${className}`}
    >
      <X className="h-3.5 w-3.5" />
    </button>
  );
}
