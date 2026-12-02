-- Design 18: Newsletter hybrid subject search (word + typo + meaning). ADDITIVE ONLY: no existing table
-- changes, so the running code is unaffected until the backend switch NEWSLETTER_HYBRID_ENABLED is on.
-- Extensions go in Supabase's `extensions` schema (decision D-6); the migration role may create them on
-- Supabase (checked 2026-12-02). The local test DB pre-installs `vector` as superuser (D-14).
-- fuzzystrmatch replaces the planned pg_trgm (D-10). No superuser-only statements.
CREATE SCHEMA IF NOT EXISTS extensions;--> statement-breakpoint
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;--> statement-breakpoint
CREATE EXTENSION IF NOT EXISTS fuzzystrmatch WITH SCHEMA extensions;--> statement-breakpoint
GRANT USAGE ON SCHEMA extensions TO app_user, app_worker;--> statement-breakpoint
CREATE TABLE "newsletter_email_index" (
	"mailbox_id" text NOT NULL,
	"message_id" text NOT NULL,
	"sender" text NOT NULL,
	"subject" text NOT NULL,
	"snippet" text NOT NULL,
	"email_date" bigint,
	"subject_tsv" "tsvector" GENERATED ALWAYS AS (to_tsvector('english'::regconfig, subject)) STORED,
	"subject_vec" extensions.vector(768) NOT NULL,
	"summary_vec" extensions.vector(768),
	"embed_model" text NOT NULL,
	"embed_version" integer NOT NULL,
	"created_at" bigint NOT NULL,
	"updated_at" bigint NOT NULL,
	CONSTRAINT "newsletter_email_index_mailbox_id_message_id_pk" PRIMARY KEY("mailbox_id","message_id")
);
--> statement-breakpoint
CREATE TABLE "user_preferences" (
	"user_id" text PRIMARY KEY NOT NULL,
	"newsletter_hybrid" boolean DEFAULT true NOT NULL,
	"updated_at" bigint NOT NULL
);
--> statement-breakpoint
ALTER TABLE "newsletter_email_index" ADD CONSTRAINT "newsletter_email_index_mailbox_id_mailboxes_id_fk" FOREIGN KEY ("mailbox_id") REFERENCES "public"."mailboxes"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "user_preferences" ADD CONSTRAINT "user_preferences_user_id_users_id_fk" FOREIGN KEY ("user_id") REFERENCES "public"."users"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "newsletter_email_index_created_idx" ON "newsletter_email_index" USING btree ("created_at");--> statement-breakpoint
CREATE INDEX "newsletter_email_index_subject_tsv_idx" ON "newsletter_email_index" USING gin ("subject_tsv");--> statement-breakpoint

-- ── Row security (Phase B rules, CLAUDE.md) ──────────────────────────────────
ALTER TABLE newsletter_email_index ENABLE ROW LEVEL SECURITY;--> statement-breakpoint
ALTER TABLE newsletter_email_index FORCE ROW LEVEL SECURITY;--> statement-breakpoint
ALTER TABLE user_preferences       ENABLE ROW LEVEL SECURITY;--> statement-breakpoint
ALTER TABLE user_preferences       FORCE ROW LEVEL SECURITY;--> statement-breakpoint

-- app_user: index rows of their own mailbox only (same rule as newsletter_emails_app_user, 0012).
GRANT SELECT, INSERT, UPDATE, DELETE ON newsletter_email_index TO app_user;--> statement-breakpoint
CREATE POLICY newsletter_email_index_app_user ON newsletter_email_index FOR ALL TO app_user
  USING (mailbox_id IN (SELECT id FROM mailboxes WHERE user_id = NULLIF(current_setting('app.user_id', true), '')))
  WITH CHECK (mailbox_id IN (SELECT id FROM mailboxes WHERE user_id = NULLIF(current_setting('app.user_id', true), '')));--> statement-breakpoint

-- app_worker (retention only): purge old rows. The background job writes summary vectors as the
-- mailbox's user (like newsletter_emails), so the worker never inserts or updates index rows.
GRANT SELECT, DELETE ON newsletter_email_index TO app_worker;--> statement-breakpoint
CREATE POLICY newsletter_email_index_app_worker ON newsletter_email_index FOR ALL TO app_worker USING (true) WITH CHECK (true);--> statement-breakpoint

-- app_user: their own preferences. No DELETE: the row goes with the account (cascade).
GRANT SELECT, INSERT, UPDATE ON user_preferences TO app_user;--> statement-breakpoint
CREATE POLICY user_preferences_app_user ON user_preferences FOR ALL TO app_user
  USING (user_id = NULLIF(current_setting('app.user_id', true), ''))
  WITH CHECK (user_id = NULLIF(current_setting('app.user_id', true), ''));
