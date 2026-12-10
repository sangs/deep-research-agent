#!/usr/bin/env bash
# Promote a tested backend candidate and keep only live + rollback (+ candidates) (decision D-34; cortex-drive pattern).
#
#   backend/scripts/promote_backend.sh <candidate-tag>     e.g. promote_backend.sh d33 (deployed with --no-traffic --tag d33)
#   backend/scripts/promote_backend.sh --tag-only --rollback-revision=<rev>
#                                                          first-time setup: tag what serves now `live`, <rev>'s image
#                                                          `rollback`, then prune
#   add --dry-run to print what it would do
#
# 1. Records the revision serving now: it becomes the rollback.
# 2. Sends 100% traffic to the candidate, removes the candidate URL tag.
# 3. Points the job newsletter-ingest at the same image (by digest), so service and job always run `live`.
# 4. Tags the serving image `live` and the previous one `rollback` in Artifact Registry (tags move; one each).
# 5. Deletes revisions whose image is no longer kept (they could never start again), keeping the serving revision,
#    the rollback revision and any revision that still has a URL tag (a candidate under test).
# Rollback: printed at the end (traffic + job image).
set -euo pipefail
PROJECT=gmail-digest-488118
REGION=us-central1
IMAGE="$REGION-docker.pkg.dev/$PROJECT/backend-images/backend"
SVC=backend
JOB=newsletter-ingest

TAG=""; DRY=false; RB_ARG=""
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=true ;;
    --tag-only) TAG=--tag-only ;;
    --rollback-revision=*) RB_ARG="${a#*=}" ;;
    -*) echo "unknown flag $a" >&2; exit 2 ;;
    *) TAG="$a" ;;
  esac
done
[ -n "$TAG" ] || { echo "usage: $0 <candidate-tag> | --tag-only [--dry-run]" >&2; exit 2; }
run() { if $DRY; then echo "[dry run] $*"; else "$@"; fi; }
g() { gcloud "$@" --region "$REGION" --project "$PROJECT"; }

serving() { g run services describe "$SVC" --format=json | python3 -c '
import json,sys; t=[x for x in json.load(sys.stdin)["status"]["traffic"] if x.get("percent")]
if len(t)!=1: sys.exit("[PROMOTE] traffic is split across revisions; fix it first")
print(t[0]["revisionName"])'; }
digest() { g run revisions describe "$1" --format='value(status.imageDigest)' | sed 's/.*@//'; }
tag_image() { run gcloud artifacts docker tags add "$IMAGE@$1" "$IMAGE:$2" --quiet >/dev/null; echo "[PROMOTE] backend:$2 -> ${1:0:19}"; }

PREV=$(serving)
if [ "$TAG" != "--tag-only" ]; then
  run g run services update-traffic "$SVC" --to-tags="$TAG=100" --quiet >/dev/null
  run g run services update-traffic "$SVC" --remove-tags="$TAG" --quiet >/dev/null
fi
NOW=$($DRY && [ "$TAG" != "--tag-only" ] && g run services describe "$SVC" --format=json | python3 -c "
import json,sys; print(next(x['revisionName'] for x in json.load(sys.stdin)['status']['traffic'] if x.get('tag')=='$TAG'))" || serving)
LIVE=$(digest "$NOW")
echo "[PROMOTE] $SVC serving $NOW (was $PREV)"
if [ "$(g run jobs describe "$JOB" --format='value(spec.template.spec.template.spec.containers[0].image)')" != "$IMAGE@$LIVE" ]; then
  run g run jobs update "$JOB" --image "$IMAGE@$LIVE" --quiet >/dev/null
  echo "[PROMOTE] job $JOB -> ${LIVE:0:19}"
fi
tag_image "$LIVE" live
if [ "$PREV" != "$NOW" ] || [ -n "$RB_ARG" ]; then
  RB_REV=${RB_ARG:-$PREV}; ROLLBACK_DIGEST=$(digest "$RB_REV"); tag_image "$ROLLBACK_DIGEST" rollback
else  # nothing changed: keep the image already tagged rollback
  RB_REV=""; ROLLBACK_DIGEST=$(gcloud artifacts docker images list "$IMAGE" --include-tags --filter='tags:rollback' --format='value(version)' 2>/dev/null || true)
fi

# Prune: keep revisions on the live or rollback image, the serving one, and any with a URL tag (candidates).
TAGGED=$(g run services describe "$SVC" --format=json | python3 -c '
import json,sys; print(" ".join(x["revisionName"] for x in json.load(sys.stdin)["status"]["traffic"] if x.get("tag") or x.get("percent")))')
g run revisions list --service "$SVC" --format='value(metadata.name,status.imageDigest)' | while read -r REV REF; do
  D=${REF##*@}
  if [ "$REV" = "$NOW" ] || [ "$REV" = "$RB_REV" ] || [ "$D" = "$LIVE" ] || { [ -n "$ROLLBACK_DIGEST" ] && [ "$D" = "$ROLLBACK_DIGEST" ]; } \
     || [[ " $TAGGED " == *" $REV "* ]]; then
    echo "[PROMOTE] keep revision $REV"
  else
    run g run revisions delete "$REV" --quiet >/dev/null 2>&1 && echo "[PROMOTE] deleted revision $REV ($([ "$DRY" = true ] && echo dry run || echo done))"
  fi
done

if [ -n "$RB_REV" ]; then
  echo "[PROMOTE] rollback: gcloud run services update-traffic $SVC --region $REGION --project $PROJECT --to-revisions=$RB_REV=100"
  echo "[PROMOTE]           gcloud run jobs update $JOB --region $REGION --project $PROJECT --image $IMAGE@$ROLLBACK_DIGEST"
fi
