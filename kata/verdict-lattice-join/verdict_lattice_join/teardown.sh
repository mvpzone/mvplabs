#!/usr/bin/env bash
# Remove every resource labelled adk-kata=verdict-lattice-join (and its image in $KATA_REPO),
# then list by that label and exit non-zero if anything remains. Idempotent.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f ../env.sh ]; then
  echo "missing ../env.sh — nothing to tear down" >&2
  exit 0
fi
# shellcheck source=/dev/null
source ../env.sh

for var in PROJECT_ID REGION KATA_REPO; do
  if [ -z "${!var:-}" ]; then
    echo "missing required variable $var in ../env.sh" >&2
    exit 2
  fi
done

SERVICE="kata-verdict-lattice-join"
LABEL_FILTER="metadata.labels.adk-kata=verdict-lattice-join"
REPO_NAME="${KATA_REPO##*/}"

# 1) Delete every Cloud Run service carrying adk-kata=verdict-lattice-join (prefix-guarded).
services=$(gcloud run services list \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --filter="${LABEL_FILTER}" \
  --format="value(metadata.name)")

for svc in ${services}; do
  case "${svc}" in
    kata-verdict-lattice-join*)
      echo "deleting Cloud Run service ${svc}"
      gcloud run services delete "${svc}" \
        --project="${PROJECT_ID}" \
        --region="${REGION}" \
        --quiet
      ;;
    *)
      echo "refusing to delete service without kata-verdict-lattice-join prefix: ${svc}" >&2
      exit 1
      ;;
  esac
done

# 2) Delete images for kata-verdict-lattice-join inside $KATA_REPO.
gcloud artifacts packages delete "${SERVICE}" \
  --project="${PROJECT_ID}" \
  --location="${REGION}" \
  --repository="${REPO_NAME}" \
  --quiet 2>/dev/null || true

# 3) Verify nothing labelled adk-kata=verdict-lattice-join (and no image) remains.
left_services=$(gcloud run services list \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --filter="${LABEL_FILTER}" \
  --format="value(metadata.name)")

left_images=$(gcloud artifacts docker images list "${KATA_REPO}/${SERVICE}" \
  --project="${PROJECT_ID}" \
  --format="value(package)" 2>/dev/null || true)

echo "remaining services (adk-kata=verdict-lattice-join): ${left_services:-<none>}"
echo "remaining images (${KATA_REPO}/${SERVICE}): ${left_images:-<none>}"

if [ -n "${left_services}" ] || [ -n "${left_images}" ]; then
  echo "teardown incomplete — resources still remain for adk-kata=verdict-lattice-join" >&2
  exit 1
fi

echo "ok — teardown verified clean for adk-kata=verdict-lattice-join"
