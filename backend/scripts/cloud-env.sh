# Google Cloud settings for gmail-digest: the ONE place they are defined (decision D-35; cortex-drive pattern).
# Every script in backend/scripts and scripts/ sources this file. To use in a shell:
#   source backend/scripts/cloud-env.sh
# Fails loudly if the shell already has a DIFFERENT PROJECT_ID/REGION exported (e.g. after sourcing cortex-drive's
# cloud-env.sh), so a command can never run against the wrong project by accident.

_GD_PROJECT_ID=gmail-digest-488118
_GD_PROJECT_NUMBER=101419070755
_GD_REGION=us-central1

# Written for bash and zsh (the scripts run bash; an interactive shell may be zsh).
_gd_check() {  # <name> <current value> <gmail-digest value>
  if [ -n "$2" ] && [ "$2" != "$3" ]; then
    echo "[cloud-env] $1 is already set to '$2' in this shell, but gmail-digest uses '$3'." >&2
    echo "[cloud-env] Unset it (unset $1) or open a new shell, then retry." >&2
    return 1
  fi
}
_gd_check PROJECT_ID "${PROJECT_ID:-}" "$_GD_PROJECT_ID" && _gd_check REGION "${REGION:-}" "$_GD_REGION" \
  || { unset -f _gd_check; return 1 2>/dev/null || exit 1; }
unset -f _gd_check

export PROJECT_ID="$_GD_PROJECT_ID" PROJECT_NUMBER="$_GD_PROJECT_NUMBER" REGION="$_GD_REGION"
export BACKEND_IMAGE="$REGION-docker.pkg.dev/$PROJECT_ID/backend-images/backend"
unset _GD_PROJECT_ID _GD_PROJECT_NUMBER _GD_REGION
