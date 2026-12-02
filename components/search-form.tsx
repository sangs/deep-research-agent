import { FormEvent, useRef, useEffect, useCallback } from 'react';
import { Input } from '@/components/ui/input';
import { Button } from '@/components/ui/button';
import { Search, Sparkles, Square } from 'lucide-react';
import { VoiceInput } from '@/components/voice-input';
import { useAccount } from '@/context/account-context';
import { insertTranscript } from '@/lib/voice/insert';

interface SearchFormProps {
  query: string;
  onQueryChange: (value: string) => void;
  onSubmit: (e: FormEvent<HTMLFormElement>) => void;
  isLoading: boolean;
  onStop?: () => void;
  label?: string;
  focusInput?: boolean;
}

export function SearchForm({ query, onQueryChange, onSubmit, isLoading, onStop, label, focusInput }: SearchFormProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const { voiceInput } = useAccount();

  // Voice fills the box exactly as if typed (design 17 D1, D8): never submits.
  const onTranscript = useCallback(
    (text: string) => {
      const el = inputRef.current;
      const next = insertTranscript(query, el?.selectionStart ?? null, el?.selectionEnd ?? null, text);
      onQueryChange(next.value);
      requestAnimationFrame(() => {
        el?.focus();
        el?.setSelectionRange(next.caret, next.caret);
      });
    },
    [query, onQueryChange],
  );

  useEffect(() => {
    if (focusInput) inputRef.current?.focus();
  }, [focusInput]);

  return (
    <div className="space-y-2">
      {label && (
        <p className="text-sm font-medium text-foreground">{label}</p>
      )}
      <form onSubmit={onSubmit} className="relative group">
        <Search className="absolute left-4 top-1/2 -translate-y-1/2 h-5 w-5 text-muted-foreground group-focus-within:text-primary transition-colors pointer-events-none" />
        <Input
          ref={inputRef}
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          placeholder="What would you like to research?"
          className={`pl-12 ${voiceInput ? 'pr-48' : 'pr-36'} h-14 text-base rounded-xl bg-card border-border/80 focus-visible:border-primary/60 focus-visible:ring-2 focus-visible:ring-primary/20 transition-all placeholder:text-muted-foreground`}
          disabled={isLoading}
        />
        <div className="absolute right-2 top-1/2 -translate-y-1/2 flex items-center gap-1">
        {voiceInput && <VoiceInput disabled={isLoading} onTranscript={onTranscript} />}
        {isLoading ? (
          <Button
            type="button"
            onClick={onStop}
            className="h-10 px-5 rounded-lg gap-2 bg-destructive hover:bg-destructive/90 text-white"
          >
            <Square className="h-3.5 w-3.5" />
            Stop
          </Button>
        ) : (
          <Button
            type="submit"
            disabled={!query.trim()}
            className="h-10 px-5 rounded-lg gap-2"
          >
            <Sparkles className="h-3.5 w-3.5" />
            Research
          </Button>
        )}
        </div>
      </form>
    </div>
  );
}
