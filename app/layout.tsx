import type { Metadata } from "next";
import { DM_Serif_Display, Plus_Jakarta_Sans, Geist_Mono } from "next/font/google";
import { NavLinks } from "@/components/nav-links";
import { ThemeToggle } from "@/components/theme-toggle";
import { CircleUser, LogOut, Users, ReceiptText } from "lucide-react";
import Link from "next/link";
import { signOut } from "@/auth";
import { isOwner, sessionUser } from "@/lib/user-id";
import { voiceInputEnabledFor } from "@/lib/voice/config";
import { getNewsletterHybrid, newsletterHybridAvailableFor } from "@/lib/newsletter-hybrid";
import { gmailAccess } from "@/lib/mailboxes";
import type { GmailState } from "@/context/account-context";
import { AccountProvider } from "@/context/account-context";
import { BudgetGateProvider } from "@/components/budget-gate";
import { UsageBanner, UsageMeter } from "@/components/usage-meter";
import { Toaster } from "@/components/ui/sonner";
import { SectionProvider } from "@/context/section-context";
import "./globals.css";

const dmSerifDisplay = DM_Serif_Display({
  variable: "--font-dm-serif",
  subsets: ["latin"],
  weight: "400",
});

const plusJakartaSans = Plus_Jakarta_Sans({
  variable: "--font-jakarta",
  subsets: ["latin"],
  weight: ["300", "400", "500", "600", "700"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: "Research Suite — AI Intelligence Platform",
  description: "AI-powered deep research agent and news intelligence hub",
};

export default async function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  // Signed-out, pending and suspended visitors only reach public pages and
  // /access; they get no app navigation.
  const user = await sessionUser();
  const signedIn = !!user;
  const owner = isOwner(user);
  let gmail: GmailState = { allowed: false, status: 'none', email: null };
  if (user) {
    try {
      const g = await gmailAccess(user.id);
      const m = g.mailbox;
      gmail = {
        allowed: g.allowed,
        status: m?.status === 'active' || m?.status === 'reauth_required' ? m.status : 'none',
        email: m && m.status !== 'disconnected' ? m.email : null,
      };
    } catch (e) {
      console.error('[layout] Gmail state unavailable:', e); // the app still renders; Newsletter stays hidden
    }
  }
  const [voiceInput, hybridAvailable] = await Promise.all([
    voiceInputEnabledFor(user).catch(() => false), // settings unreadable: feature hidden
    newsletterHybridAvailableFor(user).catch(() => false),
  ]);
  const newsletterHybrid = { available: hybridAvailable, on: false };
  if (user && newsletterHybrid.available) {
    newsletterHybrid.on = await getNewsletterHybrid(user.id).catch((e) => {
      console.error('[layout] preferences unavailable:', e);
      return false; // word match only until the preference can be read
    });
  }
  return (
    <html lang="en" className="dark" suppressHydrationWarning>
      <head>
        <script
          dangerouslySetInnerHTML={{
            __html: `(function(){var t=localStorage.getItem('theme');if(t==='light'){document.documentElement.classList.remove('dark');}else{document.documentElement.classList.add('dark');}})();`,
          }}
        />
      </head>
      <body
        className={`${dmSerifDisplay.variable} ${plusJakartaSans.variable} ${geistMono.variable} antialiased min-h-screen`}
      >
        <AccountProvider isOwner={owner} gmail={gmail} voiceInput={voiceInput} newsletterHybrid={newsletterHybrid}>
        <SectionProvider>
          <BudgetGateProvider>
          <nav className="sticky top-0 z-50 border-b border-border/60 bg-background/80 backdrop-blur-md px-5 py-3 flex items-center justify-between">
            <div className="flex items-center gap-3">
              <div
                className="h-8 w-8 rounded-lg bg-primary flex items-center justify-center flex-shrink-0"
                style={{ boxShadow: "0 0 14px oklch(0.80 0.165 58 / 0.45)" }}
              >
                <span className="text-primary-foreground text-[10px] font-bold tracking-widest">AI</span>
              </div>
              <span className="font-semibold text-base sm:text-lg tracking-tight">Intelligence Platform</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="hidden sm:inline text-[10px] font-medium uppercase tracking-wider text-muted-foreground">Research Suite</span>
              {signedIn && <UsageMeter />}
              {signedIn && <NavLinks />}
              {owner && (
                <Link
                  href="/admin"
                  title="Users (owner)"
                  aria-label="Users (owner)"
                  className="h-8 w-8 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground transition-colors"
                >
                  <Users className="h-4 w-4" />
                </Link>
              )}
              {owner && (
                <Link
                  href="/finops"
                  title="Costs (owner)"
                  aria-label="Costs (owner)"
                  className="h-8 w-8 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground transition-colors"
                >
                  <ReceiptText className="h-4 w-4" />
                </Link>
              )}
              {signedIn && (
                <Link
                  href="/account"
                  title="Account"
                  aria-label="Account"
                  className="h-8 w-8 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground transition-colors"
                >
                  <CircleUser className="h-4 w-4" />
                </Link>
              )}
              <ThemeToggle />
              {signedIn && (
              <form
                action={async () => {
                  "use server";
                  await signOut({ redirectTo: "/" });
                }}
              >
                <button
                  type="submit"
                  title="Sign out"
                  aria-label="Sign out"
                  className="h-8 w-8 inline-flex items-center justify-center rounded-full text-muted-foreground hover:text-foreground transition-colors"
                >
                  <LogOut className="h-4 w-4" />
                </button>
              </form>
              )}
            </div>
          </nav>
          {signedIn && <UsageBanner />}
          {children}
          <Toaster position="bottom-right" />
          </BudgetGateProvider>
        </SectionProvider>
        </AccountProvider>
      </body>
    </html>
  );
}
