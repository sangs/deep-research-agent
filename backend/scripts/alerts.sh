#!/usr/bin/env bash
# App-health alerts for gmail-digest (decision D-28; finops-admin D-12: alert only when action is needed now).
#   backend/scripts/alerts.sh                      dry run: prints the channel and the two policies, changes nothing
#   backend/scripts/alerts.sh --apply              create them, or update the ones with the same name
#   --email=<address>                              where alerts go (default: your gcloud account)
# Creates one email notification channel and two Cloud Monitoring alert policies:
#   1. Scheduled summarizing failing: 2 failed runs of job newsletter-ingest within 65 min (it runs every 30 min).
#      Pauses never count: a paused run ends normally (succeeded); a paused scheduler makes no runs.
#   2. Gmail connection lost: the backend's structured event "mailbox_reauth_required" (services/mailboxes.py).
# Undo: delete the policies and the channel in Monitoring > Alerting (or DELETE their names via the API).
set -euo pipefail
source "$(dirname "$0")/cloud-env.sh"
PROJECT=$PROJECT_ID
APPLY=false
EMAIL="$(gcloud config get-value account 2>/dev/null)"
for a in "$@"; do
  case "$a" in
    --apply) APPLY=true ;;
    --email=*) EMAIL="${a#--email=}" ;;
    *) echo "unknown flag $a" >&2; exit 2 ;;
  esac
done
[[ "$EMAIL" == *@* ]] || { echo "no email address: pass --email=<address>" >&2; exit 2; }

TOKEN="$(gcloud auth print-access-token)" APPLY="$APPLY" EMAIL="$EMAIL" PROJECT="$PROJECT" python3 - <<'PY'
import json, os, sys, urllib.parse, urllib.request

PROJECT, EMAIL, APPLY = os.environ['PROJECT'], os.environ['EMAIL'], os.environ['APPLY'] == 'true'
API = f'https://monitoring.googleapis.com/v3/projects/{PROJECT}'
HEAD = {'Authorization': f"Bearer {os.environ['TOKEN']}", 'Content-Type': 'application/json',
        'x-goog-user-project': PROJECT}
CHANNEL_NAME = 'gmail-digest owner (email)'
SINGULAR = {'notificationChannels': 'notification channel', 'alertPolicies': 'alert policy'}
LABELS = {'app': 'gmail-digest', 'managed_by': 'backend-scripts-alerts-sh'}


def call(method, url, body=None):
    req = urllib.request.Request(url, method=method, headers=HEAD,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        sys.exit(f'{method} {url} -> {e.code}: {e.read().decode()[:500]}')


def find(kind, display_name):
    q = urllib.parse.urlencode({'filter': f'display_name = "{display_name}"'})
    items = call('GET', f'{API}/{kind}?{q}').get(kind, [])
    return items[0] if items else None


def upsert(kind, body, mask):
    existing = find(kind, body['displayName'])
    verb = 'update' if existing else 'create'
    if not APPLY:
        print(f'[dry run] {verb} {SINGULAR[kind]}: {body["displayName"]}')
        print(json.dumps(body, indent=2))
        return existing['name'] if existing else f'projects/{PROJECT}/{kind}/<new>'
    if existing:
        out = call('PATCH', f"https://monitoring.googleapis.com/v3/{existing['name']}?updateMask={mask}", body)
    else:
        out = call('POST', f'{API}/{kind}', body)
    print(f"{verb}d {SINGULAR[kind]}: {out['name']}  ({body['displayName']})")
    return out['name']


channel = upsert('notificationChannels', {
    'type': 'email', 'displayName': CHANNEL_NAME, 'labels': {'email_address': EMAIL},
    'userLabels': LABELS, 'enabled': True,
}, 'labels,user_labels,enabled')

job_failing = {
    'displayName': 'gmail-digest: scheduled summarizing failing',
    'userLabels': LABELS,
    'combiner': 'OR',
    'conditions': [{
        'displayName': 'newsletter-ingest: 2 failed runs within 65 minutes',
        'conditionThreshold': {
            'filter': ('resource.type = "cloud_run_job" AND resource.labels.job_name = "newsletter-ingest" '
                       'AND metric.type = "run.googleapis.com/job/completed_execution_count" '
                       'AND metric.labels.result = "failed"'),
            'aggregations': [{'alignmentPeriod': '3900s', 'perSeriesAligner': 'ALIGN_SUM',
                              'crossSeriesReducer': 'REDUCE_SUM'}],
            'comparison': 'COMPARISON_GT', 'thresholdValue': 1, 'duration': '0s',
            'trigger': {'count': 1},
            # No runs (scheduler paused) means no data: a threshold condition never fires on no data (the default;
            # evaluationMissingData can't be set with duration 0s).
        },
    }],
    'alertStrategy': {'autoClose': '3600s'},
    'documentation': {'mimeType': 'text/markdown', 'content': (
        'The job that summarizes newsletters every 30 minutes failed twice in a row, so new newsletter mail is not '
        'being summarized. Pausing never causes this alert (paused runs succeed).\n\n'
        '**What to do:** Cloud Run > Jobs > newsletter-ingest > the failed executions > Logs; '
        'or `gcloud logging read \'resource.type="cloud_run_job" AND resource.labels.job_name="newsletter-ingest" '
        f'AND severity>=ERROR\' --project {PROJECT} --freshness=2h`. '
        'If a release caused it, roll the job back: `gcloud run jobs update newsletter-ingest --image <previous>`. '
        'Runbook: documents/gcp_cloud_run_deployment.md, Alerts.')},
    'notificationChannels': [channel],
    'severity': 'ERROR',
    'enabled': True,
}

gmail_lost = {
    'displayName': 'gmail-digest: Gmail connection lost',
    'userLabels': LABELS,
    'combiner': 'OR',
    'conditions': [{
        'displayName': 'a mailbox needs reconnecting (reauth_required)',
        'conditionMatchedLog': {
            'filter': ('resource.type = ("cloud_run_revision" OR "cloud_run_job") '
                       'AND jsonPayload.event = "mailbox_reauth_required"'),
            'labelExtractors': {'mailbox_id': 'EXTRACT(jsonPayload.mailbox_id)'},
        },
    }],
    'alertStrategy': {'notificationRateLimit': {'period': '21600s'}, 'autoClose': '86400s'},
    'documentation': {'mimeType': 'text/markdown', 'content': (
        "Google stopped accepting a user's stored Gmail access (they revoked it, changed their password, or it "
        "expired). That mailbox's newsletters are not summarized until it is reconnected.\n\n"
        '**What to do:** the mailbox owner opens /account in the app and reconnects Gmail. If it is a member, tell '
        'them. The mailbox id is in this alert\'s labels; /usage shows how many mailboxes are waiting to '
        'reconnect. Do not run the legacy refresh_gmail_token.sh (retired, D-32).')},
    'notificationChannels': [channel],
    'severity': 'WARNING',
    'enabled': True,
}

mask = 'display_name,user_labels,combiner,conditions,alert_strategy,documentation,notification_channels,severity,enabled'
upsert('alertPolicies', job_failing, mask)
upsert('alertPolicies', gmail_lost, mask)
if not APPLY:
    print('\nDry run only. Run with --apply to create or update these.')
PY
