#!/usr/bin/env bash
# Artifact Registry retention for backend-images (decision D-34; same pattern as cortex-drive, owner 2026-12-10).
# Policy (scripts/config/image-retention-policy.json): KEEP images tagged `live` (what the service and the job run) and
# `rollback` (the one previous version), KEEP the 1 newest image (a candidate under test, or `live` when there is none),
# DELETE any other image older than 1 day. Keep rules win over delete. promote_backend.sh moves live/rollback.
#
#   backend/scripts/apply_image_retention.sh            dry run: shows what would be kept/deleted; sets the policy
#                                                       in Artifact Registry's own dry-run mode (deletes nothing)
#   backend/scripts/apply_image_retention.sh --apply    enforce (Artifact Registry deletes about once a day)
set -euo pipefail
source "$(dirname "$0")/cloud-env.sh"
PROJECT=$PROJECT_ID
REPO=backend-images
POLICY="$(dirname "$0")/config/image-retention-policy.json"
MODE=--dry-run; [ "${1:-}" = "--apply" ] && MODE=--no-dry-run
[ $# -le 1 ] && { [ $# -eq 0 ] || [ "$1" = "--apply" ]; } || { echo "usage: $0 [--apply]" >&2; exit 2; }

# Fail loudly: never enforce while nothing is tagged live (the serving image would be deleted after a day).
LIVE=$(gcloud artifacts docker images list "$REGION-docker.pkg.dev/$PROJECT/$REPO/backend" --include-tags \
         --filter='tags:live' --format='value(version)' 2>/dev/null)
[ -n "$LIVE" ] || { echo "[IMAGE-RETENTION] no image is tagged 'live': run promote_backend.sh --tag-only first" >&2; exit 1; }

# Preview with the same rules, so the result can be reviewed now (Artifact Registry's dry run reports only in audit logs).
gcloud artifacts docker images list "$REGION-docker.pkg.dev/$PROJECT/$REPO/backend" --include-tags \
    --format='json(version,tags,createTime,metadata.imageSizeBytes)' 2>/dev/null | python3 -c '
import json, sys, datetime as dt
imgs = sorted(json.load(sys.stdin), key=lambda i: i["createTime"], reverse=True)
now = dt.datetime.now(dt.timezone.utc)
keep_mb = del_mb = 0
for n, i in enumerate(imgs):
    tags = i.get("tags") or []
    tags = tags if isinstance(tags, list) else [t for t in str(tags).split(",") if t]
    age = now - dt.datetime.fromisoformat(i["createTime"].replace("Z", "+00:00"))
    mb = int((i.get("metadata") or {}).get("imageSizeBytes") or 0) / 1e6
    if any(t.startswith(("live", "rollback")) for t in tags): why = "keep (" + ",".join(t for t in tags if t.startswith(("live","rollback"))) + ")"
    elif n == 0: why = "keep (newest: candidate)"
    elif age.total_seconds() < 86400: why = "keep (under 1 day old)"
    else: why = "delete"
    if why == "delete": del_mb += mb
    else: keep_mb += mb
    ver, day, tagtxt = i["version"][7:19], i["createTime"][:10], ",".join(tags)
    print(f"[IMAGE-RETENTION] {why:28} {ver}  {tagtxt:24} {day}")
print(f"[IMAGE-RETENTION] keep {keep_mb:.0f} MB, delete {del_mb:.0f} MB")
'

gcloud artifacts repositories set-cleanup-policies "$REPO" --location "$REGION" --project "$PROJECT" \
    --policy "$POLICY" $MODE --quiet >/dev/null
echo "[IMAGE-RETENTION] cleanup policy set on $REPO ($([ "$MODE" = --dry-run ] && echo 'DRY RUN: nothing deleted' || echo 'ENFORCED: deletions run about once a day'))"
