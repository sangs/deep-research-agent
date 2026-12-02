'use client';
import { createContext, useContext } from 'react';

// The signed-in user's role and Gmail state, provided by app/layout.tsx from the
// server session. UI hint only: every API checks server-side.
export type GmailState = {
  /** The owner, or a member the owner turned Gmail on for (design 15, D2). */
  allowed: boolean;
  /** 'none' = never connected or disconnected. */
  status: 'none' | 'active' | 'reauth_required';
  email: string | null;
};
/** Newsletter hybrid search (design 18): offered to this user, and their saved toggle. */
export type NewsletterHybridState = { available: boolean; on: boolean };
type Account = {
  isOwner: boolean;
  gmail: GmailState;
  /** Mic button shown (design 17; server flag + rollout scope). */
  voiceInput: boolean;
  newsletterHybrid: NewsletterHybridState;
};

const NO_GMAIL: GmailState = { allowed: false, status: 'none', email: null };
const NO_HYBRID: NewsletterHybridState = { available: false, on: false };
const AccountContext = createContext<Account>({ isOwner: false, gmail: NO_GMAIL, voiceInput: false, newsletterHybrid: NO_HYBRID });

export function AccountProvider({
  isOwner,
  gmail = NO_GMAIL,
  voiceInput = false,
  newsletterHybrid = NO_HYBRID,
  children,
}: {
  isOwner: boolean;
  gmail?: GmailState;
  voiceInput?: boolean;
  newsletterHybrid?: NewsletterHybridState;
  children: React.ReactNode;
}) {
  return <AccountContext.Provider value={{ isOwner, gmail, voiceInput, newsletterHybrid }}>{children}</AccountContext.Provider>;
}

export const useAccount = () => useContext(AccountContext);
