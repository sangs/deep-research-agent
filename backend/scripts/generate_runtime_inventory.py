"""
Runtime inventory: what makes up gmail-digest (deep-research-agent) right now, read live from Google Cloud.
Same pattern as cortex-drive `scripts/generate_runtime_inventory.py` (owner request 2026-12-10).

    PROJECT_ID=gmail-digest-488118 REGION=us-central1 uv run python scripts/generate_runtime_inventory.py
        -> writes documents/architecture/runtime-inventory.md (docs repo; commit it there)
    ... --check          exit 1 if the live project differs from the committed file (for a deploy-time check)
    ... --use-defaults   without PROJECT_ID / REGION set: use DEFAULTS below (values and source are printed)

PROJECT_ID and REGION must be set, or --use-defaults given; there is no silent fallback. Run from backend/.

Read-only: describe/list calls only. Never reads secret values (Secret Manager: names and reader counts only) and
never prints notification channel addresses. Services outside Google Cloud (Vercel, Supabase, OpenRouter, Exa,
Google OAuth, finops-admin) are not discoverable from this project; they are listed in section 2 by hand.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(os.path.dirname(BACKEND), "documents", "architecture", "runtime-inventory.md")
DEFAULTS = {"PROJECT_ID": "gmail-digest-488118", "REGION": "us-central1"}
USE_DEFAULTS_FLAG = "--use-defaults"
IMAGE_KEEP_TAGS = ("live", "rollback")  # decision D-34
PROJECT = REGION = ""  # set by resolve_settings() before any gcloud call


def resolve_settings(use_defaults: bool) -> dict:
    values, missing = {}, []
    for name, default in DEFAULTS.items():
        if os.environ.get(name):
            values[name], src = os.environ[name], "environment"
        elif use_defaults:
            values[name], src = default, f"built-in default ({USE_DEFAULTS_FLAG})"
        else:
            missing.append(name)
            continue
        print(f"using {name}={values[name]}  [{src}]", file=sys.stderr)
    if missing:
        raise SystemExit(f"{', '.join(missing)} not set: export them, or pass {USE_DEFAULTS_FLAG}")
    return values


def gc(*args, project=True):
    cmd = ["gcloud", *args, "--format=json"] + ([f"--project={PROJECT}"] if project else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"gcloud {' '.join(args[:3])} failed: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout or "[]")


def ann(obj, key, default="—"):
    return ((obj.get("metadata") or {}).get("annotations") or {}).get(key, default)


def short_sa(email):
    return email.split("@")[0] if email else "default compute"


def invokers(name):
    pol = gc("run", "services", "get-iam-policy", name, f"--region={REGION}")
    members = [m for b in (pol.get("bindings") or []) if b.get("role") == "roles/run.invoker" for m in b.get("members", [])]
    return ", ".join(sorted("**public (allUsers)**" if m == "allUsers" else short_sa(m.split(":", 1)[-1])
                            for m in members)) or "project IAM only"


def image_tags():
    """digest -> AR tags (live / rollback / commit), so services and jobs show which release they run."""
    imgs = gc("artifacts", "docker", "images", "list", f"{REGION}-docker.pkg.dev/{PROJECT}/backend-images/backend",
              "--include-tags", project=False)
    return {i["version"]: i.get("tags") or [] for i in imgs}


def release_of(image_ref, digest, tags_by_digest):
    tags = tags_by_digest.get(digest or (image_ref.split("@")[-1] if "@" in image_ref else ""), [])
    tags = tags if isinstance(tags, list) else str(tags).split(",")
    keep = [t for t in tags if t in IMAGE_KEEP_TAGS]
    commit = [t for t in tags if t not in IMAGE_KEEP_TAGS]
    return f"{', '.join(commit) or image_ref.split('/')[-1][:40]}" + (f" (**{', '.join(keep)}**)" if keep else "")


def services(tags_by_digest):
    rows = []
    for s in sorted(gc("run", "services", "list", f"--region={REGION}"), key=lambda x: x["metadata"]["name"]):
        t = s["spec"]["template"]
        c = t["spec"]["containers"][0]
        lim = (c.get("resources") or {}).get("limits") or {}
        traffic = ", ".join(f"{x.get('revisionName', 'latest')} {x.get('percent', 0)}%"
                            for x in s["status"].get("traffic", []) if x.get("percent"))
        rows.append(f"| `{s['metadata']['name']}` | {traffic} | {ann(t, 'autoscaling.knative.dev/minScale', '0')} / "
                    f"{ann(t, 'autoscaling.knative.dev/maxScale')} | {lim.get('cpu', '—')} / {lim.get('memory', '—')} | "
                    f"{ann(t, 'run.googleapis.com/execution-environment', 'default')} | {ann(s, 'run.googleapis.com/ingress')} | "
                    f"`{short_sa(t['spec'].get('serviceAccountName'))}` | {invokers(s['metadata']['name'])} |")
    revs = []
    for r in sorted(gc("run", "revisions", "list", f"--region={REGION}"), key=lambda x: x["metadata"]["name"], reverse=True):
        st = r.get("status") or {}
        revs.append(f"| `{r['metadata']['name']}` | {release_of(r['spec']['containers'][0]['image'], (st.get('imageDigest') or '').split('@')[-1], tags_by_digest)} |")
    return ["| Service | Serving | Min / max instances | CPU / memory | Environment | Ingress | Runs as | May call it (run.invoker) |",
            "|---|---|---|---|---|---|---|---|", *rows,
            "", "The backend is private: ingress `all`, callable only by the invoker accounts listed (plus project Owners).",
            "", "Revisions kept (D-34: live, rollback, candidates under test; others are deleted by `promote_backend.sh`):",
            "", "| Revision | Image (Artifact Registry tags) |", "|---|---|", *revs]


def jobs(tags_by_digest):
    rows = []
    for j in sorted(gc("run", "jobs", "list", f"--region={REGION}"), key=lambda x: x["metadata"]["name"]):
        tmpl = j["spec"]["template"]["spec"]
        ts = tmpl["template"]["spec"]
        c = ts["containers"][0]
        lim = (c.get("resources") or {}).get("limits") or {}
        rows.append(f"| `{j['metadata']['name']}` | {release_of(c['image'], '', tags_by_digest)} | "
                    f"{lim.get('cpu', '—')} / {lim.get('memory', '—')} | {ts.get('timeoutSeconds', '—')} s / "
                    f"{ts.get('maxRetries', '—')} | `{short_sa(ts.get('serviceAccountName'))}` |")
    return ["| Job | Image | CPU / memory | Timeout / retries | Runs as |", "|---|---|---|---|---|", *rows]


def schedules():
    rows = []
    for s in sorted(gc("scheduler", "jobs", "list", f"--location={REGION}"), key=lambda x: x["name"]):
        target = (s.get("httpTarget") or {}).get("uri", "")
        tgt = "job `" + target.split("/jobs/")[-1].replace(":run", "") + "`" if "/jobs/" in target else target
        rows.append(f"| `{s['name'].split('/')[-1]}` | `{s.get('schedule')}` {s.get('timeZone', '')} | {s.get('state')} | {tgt} |")
    return ["| Scheduler entry | Schedule | State | Runs |", "|---|---|---|---|", *rows]


def registries():
    rows = []
    for listed in gc("artifacts", "repositories", "list", f"--location={REGION}"):
        # `list` omits the cleanup policy fields; `describe` has them.
        r = gc("artifacts", "repositories", "describe", listed["name"].split("/")[-1], f"--location={REGION}")
        size = int(listed.get("sizeBytes", 0) or 0) / 1e9  # only `list` has the size
        policy = "dry run" if r.get("cleanupPolicyDryRun") else ("yes" if r.get("cleanupPolicies") else "**no**")
        rows.append(f"| `{r['name'].split('/')[-1]}` | {r.get('format')} | {size:.2f} GB | {policy} |")
    return ["| Repository | Format | Size | Cleanup policy (D-34) |", "|---|---|---|---|", *rows]


def secrets():
    rows = []
    for s in sorted(gc("secrets", "list"), key=lambda x: x["name"]):
        name = s["name"].split("/")[-1]
        pol = gc("secrets", "get-iam-policy", name)
        readers = sorted(short_sa(m.split(":", 1)[-1]) for b in (pol.get("bindings") or [])
                         if b.get("role") == "roles/secretmanager.secretAccessor" for m in b.get("members", []))
        enabled = sum(1 for v in gc("secrets", "versions", "list", name) if v.get("state") == "ENABLED")
        rows.append(f"| `{name}` | {enabled} | {', '.join(readers) or '—'} |")
    return ["Names only, never values.", "", "| Secret | Enabled versions | Readers |", "|---|---|---|", *rows]


def kms():
    rows = []
    for ring in gc("kms", "keyrings", "list", f"--location={REGION}"):
        rname = ring["name"].split("/")[-1]
        for k in gc("kms", "keys", "list", f"--keyring={rname}", f"--location={REGION}"):
            rows.append(f"| `{rname}/{k['name'].split('/')[-1]}` | {k.get('purpose')} | {k.get('rotationPeriod', 'none')} |")
    return ["| Key ring / key | Purpose | Rotation |", "|---|---|---|", *rows]


def service_accounts():
    rows = [f"| `{short_sa(a['email'])}` | {a.get('displayName', '')} | {'disabled' if a.get('disabled') else 'enabled'} |"
            for a in sorted(gc("iam", "service-accounts", "list"), key=lambda x: x["email"])]
    return ["| Service account | Display name | State |", "|---|---|---|", *rows]


def alerts():
    tok = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True).stdout.strip()
    import urllib.request

    def get(kind):
        req = urllib.request.Request(f"https://monitoring.googleapis.com/v3/projects/{PROJECT}/{kind}",
                                     headers={"Authorization": f"Bearer {tok}", "x-goog-user-project": PROJECT})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read() or b"{}").get(kind, [])

    rows = [f"| {p['displayName']} | {p.get('severity', '—')} | {'on' if p.get('enabled') else 'off'} |"
            for p in sorted(get("alertPolicies"), key=lambda x: x["displayName"])]
    chans = [f"{c['displayName']} ({c['type']})" for c in get("notificationChannels")]  # never the address
    return ["Created by `backend/scripts/alerts.sh` (D-28).", "", "| Alert policy | Severity | State |", "|---|---|---|", *rows,
            "", f"Notification channels: {', '.join(chans) or 'none'}."]


def render():
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    tags_by_digest = image_tags()
    return "\n".join([
        "# Runtime inventory — what makes up gmail-digest (deep-research-agent)",
        "",
        f"**Generated** {now} from the live project `{PROJECT}` ({REGION}) by `backend/scripts/generate_runtime_inventory.py`. "
        "Do not edit by hand: re-run the script after every deploy or infrastructure change, and commit.",
        "",
        "## 1. Google Cloud",
        "", "### Cloud Run services", "", *services(tags_by_digest),
        "", "### Cloud Run jobs", "", *jobs(tags_by_digest),
        "", "### Cloud Scheduler", "", *schedules(),
        "", "### Artifact Registry", "", *registries(),
        "", "### Secret Manager", "", *secrets(),
        "", "### Cloud KMS", "", *kms(),
        "", "Gmail refresh tokens are sealed per mailbox with this key (design 15); the key never leaves KMS.",
        "", "### Service accounts", "", *service_accounts(),
        "", "### Monitoring alerts", "", *alerts(),
        "",
        "## 2. Outside this Google Cloud project",
        "",
        "Not discoverable from this project; kept by hand:",
        "- **Vercel**: the Next.js app (production `deep-research-agent-eight.vercel.app`); calls the backend through "
        "Workload Identity Federation as `vercel-invoker`, reads auth secrets as `vercel-auth-reader`.",
        "- **Supabase Postgres**: all app data; the app and backend log in as `app_login` (row-level security).",
        "- **OpenRouter** (LLM), **Exa** (web search): API keys in Secret Manager; OpenRouter key has a $20/month limit (D-26).",
        "- **Google OAuth / Gmail API**: user sign-in and per-user Gmail connections.",
        "- **finops-admin** (project `finops-admin-130758`): cost reports; the job pushes spend to "
        "`finops_landing.gmail_digest`, `/finops` reads its views.",
        "",
        "## 3. Related",
        "",
        "- Deploy, release and rollback steps: `gcp_cloud_run_deployment.md`",
        "- Decisions: `decision-log.md` (D-26 AI pause, D-28 alerts, D-30 build account, D-33 cold start, D-34 retention)",
        "- What can be paused: `architecture/features/19-spend-pause-what-can-and-cannot-be-paused-2026-12-09.md`",
        "",
    ])


def body(text):
    return "\n".join(l for l in text.splitlines() if not l.startswith("**Generated**"))


if __name__ == "__main__":
    _s = resolve_settings(USE_DEFAULTS_FLAG in sys.argv)
    PROJECT, REGION = _s["PROJECT_ID"], _s["REGION"]
    text = render()
    if "--check" in sys.argv:
        old = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else ""
        same = body(old) == body(text)
        print("runtime inventory: up to date" if same else "runtime inventory: DIFFERS from the live project; re-run and commit")
        sys.exit(0 if same else 1)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"wrote {OUT}")
