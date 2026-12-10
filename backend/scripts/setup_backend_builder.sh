#!/usr/bin/env bash
# Least-privilege Cloud Build account for the backend image (decision D-30; same pattern as finops-admin D-15).
#   backend/scripts/setup_backend_builder.sh                 dry run: prints what it would do
#   backend/scripts/setup_backend_builder.sh --apply         create the account and its three grants
#   backend/scripts/setup_backend_builder.sh --apply --remove-default-editor
#                                                            also remove roles/editor from the default compute account
#                                                            (only after one build as backend-builder@ succeeded)
# Undo the last step: gcloud projects add-iam-policy-binding $PROJECT_ID \
#   --member=serviceAccount:$PROJECT_NUMBER-compute@developer.gserviceaccount.com --role=roles/editor
set -euo pipefail
source "$(dirname "$0")/cloud-env.sh"
PROJECT=$PROJECT_ID
REPO=backend-images
BUILDER="backend-builder@$PROJECT.iam.gserviceaccount.com"
DEFAULT_SA="$PROJECT_NUMBER-compute@developer.gserviceaccount.com"
BUILD_BUCKET="gs://${PROJECT}_cloudbuild"

APPLY=false; REMOVE_EDITOR=false
for a in "$@"; do
  case "$a" in
    --apply) APPLY=true ;;
    --remove-default-editor) REMOVE_EDITOR=true ;;
    *) echo "unknown flag $a" >&2; exit 2 ;;
  esac
done
run() { if $APPLY; then echo "+ $*"; "$@"; else echo "[dry run] $*"; fi; }

if gcloud iam service-accounts describe "$BUILDER" --project="$PROJECT" >/dev/null 2>&1; then
  echo "exists: $BUILDER"
else
  run gcloud iam service-accounts create backend-builder --project="$PROJECT" \
    --display-name="backend-builder (Cloud Build for the backend image)"
fi
# Push images to the one repository.
run gcloud artifacts repositories add-iam-policy-binding "$REPO" --project="$PROJECT" --location="$REGION" \
  --member="serviceAccount:$BUILDER" --role=roles/artifactregistry.writer --condition=None
# Write build logs (CLOUD_LOGGING_ONLY in cloudbuild.yaml).
run gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:$BUILDER" --role=roles/logging.logWriter --condition=None
# Read the source tarball that `gcloud builds submit` uploads.
run gcloud storage buckets add-iam-policy-binding "$BUILD_BUCKET" \
  --member="serviceAccount:$BUILDER" --role=roles/storage.objectViewer

if $REMOVE_EDITOR; then
  run gcloud projects remove-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:$DEFAULT_SA" --role=roles/editor --condition=None
fi
