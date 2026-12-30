#!/usr/bin/env bash
# Lets one MOSAIC installation read one Google Cloud billing export table, and nothing else.
#
# Run it in Cloud Shell. It only shows what it would do until you add --apply. MOSAIC signs in with
# its own Microsoft Entra identity, so no Google key is made. See docs/billing-access-setup.md.
#
#   TENANT_ID=<Entra tenant ID> \
#   APP_ID_URI=api://<application ID> \
#   MOSAIC_OBJECT_ID=<object ID of the API's managed identity> \
#   TABLE=<project>.<dataset>.<table> \
#   bash setup.sh [--apply]
# -E, so that a step that fails inside a function is explained too.
set -Eeuo pipefail

POOL="${POOL:-mosaic-billing}"
PROVIDER="azure"
ACCOUNT_NAME="${ACCOUNT_NAME:-mosaic-billing-reader}"
APPLY=no

fail() { echo "setup.sh: $*" >&2; exit 2; }
trap 'echo "setup.sh: that step failed. What was made before it stays. Google can need a minute to know a new account, so run this again: it keeps what is there." >&2' ERR

for argument in "$@"; do
  case "$argument" in
    --apply) APPLY=yes ;;
    *) fail "unknown option $argument. The only one is --apply." ;;
  esac
done

guid='^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$'
[[ "${TENANT_ID:-}" =~ $guid ]] || fail "set TENANT_ID to your Entra tenant ID, in lowercase."
[[ "${MOSAIC_OBJECT_ID:-}" =~ $guid ]] \
  || fail "set MOSAIC_OBJECT_ID to the object ID of the managed identity of MOSAIC's API, in lowercase."
[[ "${APP_ID_URI:-}" =~ ^api://[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] \
  || fail "set APP_ID_URI to the value of MOSAIC_BILLING_FEDERATION_AUDIENCE, such as api://<application ID>."
lowered="$(printf '%s' "$APP_ID_URI" | tr '[:upper:]' '[:lower:]')"
[[ "$lowered" != api://azureadtokenexchange* ]] \
  || fail "APP_ID_URI is Entra's own token-exchange audience, which MOSAIC refuses. Use an app registration's."
[[ "${TABLE:-}" =~ ^([a-z][a-z0-9-]{4,28}[a-z0-9])\.([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)$ ]] \
  || fail "set TABLE to one table, as <project>.<dataset>.<table>."
PROJECT_ID="${BASH_REMATCH[1]}"
DATASET="${BASH_REMATCH[2]}"
TABLE_NAME="${BASH_REMATCH[3]}"
[[ "$POOL" =~ ^[a-z][a-z0-9-]{3,31}$ ]] || fail "POOL has to be 4 to 32 lowercase letters, digits or hyphens."
[[ "$ACCOUNT_NAME" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]] \
  || fail "ACCOUNT_NAME has to be 6 to 30 lowercase letters, digits or hyphens."
ACCOUNT="${ACCOUNT_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

# Shows a command, and runs it only with --apply.
run() {
  printf '  '; printf '%q ' "$@"; printf '\n'
  if [[ "$APPLY" == yes ]]; then "$@"; fi
}

# Whether something is there already. Without --apply nothing is asked, so everything looks new.
present() { [[ "$APPLY" == yes ]] && "$@" >/dev/null 2>&1; }

cat <<PLAN
What this lets MOSAIC's API do:
  - read the one table ${TABLE}
  - run queries in the project ${PROJECT_ID}, which the project pays for
It can't read your other tables, change anything, or see the billing account. Only the identity
${MOSAIC_OBJECT_ID} of the tenant ${TENANT_ID} can sign in.

PLAN

if [[ "$APPLY" == yes ]]; then
  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
  [[ "$PROJECT_NUMBER" =~ ^[0-9]+$ ]] || fail "Google didn't give a number for the project $PROJECT_ID."
  echo "Doing it:"
else
  PROJECT_NUMBER="PROJECT_NUMBER"
  echo "Nothing is changed. With --apply it would run:"
fi
POOL_NAME="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}"

run gcloud services enable bigquery.googleapis.com iam.googleapis.com \
  cloudresourcemanager.googleapis.com iamcredentials.googleapis.com sts.googleapis.com \
  --project="$PROJECT_ID"

if ! present gcloud iam workload-identity-pools describe "$POOL" \
  --project="$PROJECT_ID" --location=global; then
  run gcloud iam workload-identity-pools create "$POOL" \
    --project="$PROJECT_ID" --location=global --display-name="MOSAIC billing"
fi

if present gcloud iam workload-identity-pools providers describe "$PROVIDER" \
  --project="$PROJECT_ID" --location=global --workload-identity-pool="$POOL"; then
  echo "  The provider ${PROVIDER} in the pool ${POOL} is there already, and stays as it is. If it's for"
  echo "  another tenant, audience or MOSAIC installation, run this again with another POOL."
else
  run gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" \
    --project="$PROJECT_ID" --location=global --workload-identity-pool="$POOL" \
    --issuer-uri="https://sts.windows.net/${TENANT_ID}" \
    --allowed-audiences="$APP_ID_URI" \
    --attribute-mapping="google.subject=assertion.sub" \
    --attribute-condition="assertion.sub == '${MOSAIC_OBJECT_ID}'"
fi

if ! present gcloud iam service-accounts describe "$ACCOUNT" --project="$PROJECT_ID"; then
  run gcloud iam service-accounts create "$ACCOUNT_NAME" \
    --project="$PROJECT_ID" --display-name="MOSAIC billing reader"
fi

# Who may act as the account: MOSAIC's identity, and nobody else in the tenant.
run gcloud iam service-accounts add-iam-policy-binding "$ACCOUNT" \
  --project="$PROJECT_ID" --role=roles/iam.workloadIdentityUser --condition=None --format=none \
  --member="principal://iam.googleapis.com/${POOL_NAME}/subject/${MOSAIC_OBJECT_ID}"

# What the account may do: run queries in the project, and read the one table.
run gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --role=roles/bigquery.jobUser --condition=None --format=none \
  --member="serviceAccount:${ACCOUNT}"
run bq add-iam-policy-binding --project_id="$PROJECT_ID" --table=true \
  --member="serviceAccount:${ACCOUNT}" --role=roles/bigquery.dataViewer \
  "${PROJECT_ID}:${DATASET}.${TABLE_NAME}"

if [[ "$APPLY" != yes ]]; then
  echo
  echo "Then it shows what to enter in MOSAIC."
  exit 0
fi
cat <<VALUES

Enter these in MOSAIC:
  BigQuery Project ID         ${PROJECT_ID}
  BigQuery Dataset ID         ${DATASET}
  BigQuery Table ID           ${TABLE_NAME}
  Workload Identity Audience  //iam.googleapis.com/${POOL_NAME}/providers/${PROVIDER}
  Service Account Email       ${ACCOUNT}
VALUES
