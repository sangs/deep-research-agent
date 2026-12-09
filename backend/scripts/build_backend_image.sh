#!/usr/bin/env bash
# Build and push the backend image as backend-builder@ (decision D-30).
# Usage: backend/scripts/build_backend_image.sh <tag>     e.g. the short commit, git rev-parse --short HEAD
set -euo pipefail
TAG="${1:?usage: build_backend_image.sh <tag>}"
PROJECT=gmail-digest-488118
IMAGE="us-central1-docker.pkg.dev/$PROJECT/backend-images/backend:$TAG"
BACKEND="$(cd "$(dirname "$0")/.." && pwd)"
gcloud builds submit "$BACKEND" --project="$PROJECT" --config="$BACKEND/cloudbuild.yaml" \
  --substitutions="_IMAGE=$IMAGE" \
  --service-account="projects/$PROJECT/serviceAccounts/backend-builder@$PROJECT.iam.gserviceaccount.com"
echo "Built $IMAGE"
