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
#   bash setup.sh [--check | --apply]
#
# The pool, its provider and the service account are for this one table and this one identity. If the
# names are taken by anything else, --apply grants nothing and says what it found. --check only looks,
# and changes nothing.
# -E, so that a step that fails inside a function is explained too.
set -Eeuo pipefail

POOL="${POOL:-mosaic-billing}"
PROVIDER="azure"
ACCOUNT_NAME="${ACCOUNT_NAME:-mosaic-billing-reader}"
MODE=plan
# gcloud can offer to turn on an API and wait for an answer. This takes its default, which is no.
export CLOUDSDK_CORE_DISABLE_PROMPTS=1

fail() { echo "setup.sh: $*" >&2; exit 2; }
trap 'echo "setup.sh: that step failed. What was made before it stays. Google can need a minute to know a new account, so run this again: it goes on from what it made." >&2' ERR

(( $# <= 1 )) || fail "use --check or --apply, not both."
for argument in "$@"; do
  case "$argument" in
    --apply) MODE=apply ;;
    --check) MODE=check ;;
    *) fail "unknown option $argument. There are two: --check and --apply." ;;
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
ISSUER="https://sts.windows.net/${TENANT_ID}"
CONDITION="assertion.sub == '${MOSAIC_OBJECT_ID}'"
# Written on the pool and the account, so that a later run knows what they're for. Google can't list
# the tables an account can read.
MADE_FOR="Made by MOSAIC's setup.sh, only for ${TABLE}"
(( ${#MADE_FOR} <= 256 )) || fail "TABLE is too long. Google keeps 256 characters of what the script notes."

# Shows a command, and runs it only with --apply.
run() {
  printf '  '; printf '%q ' "$@"; printf '\n'
  if [[ "$MODE" == apply ]]; then "$@"; fi
}

# Keeps what Google answers under a name, for compare.
ask() { "${@:2}" --project="$PROJECT_ID" --format=json > "$ANSWERS/$1.json"; }

# Says which of the pool, the provider and the account are there. If one isn't exactly what this
# script makes, or something else can use it, it says so instead and fails.
compare() {
  python3 - "$ANSWERS" "$POOL" "$PROVIDER" "$ACCOUNT" "$PROJECT_ID" "$MADE_FOR" "$ISSUER" \
    "$APP_ID_URI" "$CONDITION" "$PRINCIPAL" <<'PYTHON'
import json
import os
import sys

(
    folder, pool_name, provider_name, account_email, project, made_for, issuer, audience,
    condition, principal,
) = sys.argv[1:]
there, wrong = [], []


def answer(name):
    path = os.path.join(folder, name + ".json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def last(resource):
    return resource["name"].rsplit("/", 1)[-1]


def usable(what, resource, undelete):
    if resource.get("state") == "DELETED":
        wrong.append(f"{what} is deleted, and Google keeps its name for about 30 days. "
                     f"To bring it back: {undelete}")
        return False
    if resource.get("state") != "ACTIVE" or resource.get("disabled"):
        wrong.append(f"{what} is turned off.")
        return False
    return True


def same(what, found, wanted):
    if found != wanted:
        wrong.append(f"{what} is {found or 'empty'}, and not {wanted}")


where = f"--project={project} --location=global"
for pool in answer("pools") or []:
    if last(pool) != pool_name:
        continue
    there.append("pool")
    if usable(f"The pool {pool_name}", pool,
              f"gcloud iam workload-identity-pools undelete {pool_name} {where}"):
        same(f"The description of the pool {pool_name}", pool.get("description"), made_for)

for provider in answer("providers") or []:
    name = last(provider)
    if name != provider_name:
        wrong.append(f"The pool {pool_name} has another provider, {name}. Whoever it lets in could "
                     "be taken for MOSAIC.")
        continue
    there.append("provider")
    if not usable(f"The provider {name}", provider,
                  f"gcloud iam workload-identity-pools providers undelete {name} "
                  f"--workload-identity-pool={pool_name} {where}"):
        continue
    oidc = provider.get("oidc", {})
    # Entra writes its issuer with a slash at the end, and either can be entered.
    same("The provider's issuer", oidc.get("issuerUri", "").rstrip("/"), issuer)
    same("The provider's audience", ", ".join(oidc.get("allowedAudiences", [])), audience)
    same("The provider's condition", provider.get("attributeCondition"), condition)
    same("The provider's mapping", provider.get("attributeMapping"),
         {"google.subject": "assertion.sub"})

for account in answer("accounts") or []:
    if account["email"] != account_email:
        continue
    there.append("account")
    if account.get("disabled"):
        wrong.append(f"The account {account_email} is turned off.")
    same(f"The description of the account {account_email}", account.get("description"), made_for)


def grants(policy):
    for binding in (policy or {}).get("bindings", []):
        for member in binding.get("members", []):
            limited = " with a condition" if binding.get("condition") else ""
            yield member, binding["role"] + limited


for member, role in grants(answer("account-policy")):
    if (member, role) != (principal, "roles/iam.workloadIdentityUser"):
        wrong.append(f"{member} has {role} on the account.")
for member, role in grants(answer("project-policy")):
    if member.lower() == f"serviceAccount:{account_email}".lower() and role != "roles/bigquery.jobUser":
        wrong.append(f"The account has {role} on the project.")
if keys := answer("keys"):
    wrong.append(f"The account has {len(keys)} key(s) that someone can sign in with.")

for line in wrong:
    print("  - " + line, file=sys.stderr)
print(*there)
sys.exit(3 if wrong else 0)
PYTHON
}

# Stops before anything is granted, unless what's there is this script's own and nobody else's.
only_ours() {
  THERE=" $(compare) " || fail "that isn't what this script makes for this table and identity, so it granted
nothing. Use names that are free, with POOL=<name> and ACCOUNT_NAME=<name>. Or, if this is an earlier setup
of yours, undo it first. docs/billing-access-setup.md says how."
}

there() { [[ "$THERE" == *" $1 "* ]]; }

cat <<PLAN
What this lets MOSAIC's API do:
  - read the one table ${TABLE}
  - run queries in the project ${PROJECT_ID}, which the project pays for
It can't read your other tables, change anything, or see the billing account. Only the identity
${MOSAIC_OBJECT_ID} of the tenant ${TENANT_ID} can sign in.

PLAN

THERE=""
PROJECT_NUMBER="PROJECT_NUMBER"
if [[ "$MODE" == plan ]]; then
  echo "Nothing is changed, and Google isn't asked anything. With --apply it stops if the names are taken by"
  echo "something else, and otherwise runs whichever of these are still needed:"
else
  command -v python3 >/dev/null || fail "this needs python3, which Cloud Shell has."
  PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
  [[ "$PROJECT_NUMBER" =~ ^[0-9]+$ ]] || fail "Google didn't give a number for the project $PROJECT_ID."
fi
POOL_NAME="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL}"
PRINCIPAL="principal://iam.googleapis.com/${POOL_NAME}/subject/${MOSAIC_OBJECT_ID}"

if [[ "$MODE" != check ]]; then
  run gcloud services enable bigquery.googleapis.com iam.googleapis.com \
    cloudresourcemanager.googleapis.com iamcredentials.googleapis.com sts.googleapis.com \
    --project="$PROJECT_ID"
fi

if [[ "$MODE" != plan ]]; then
  echo "Looking at what's there:"
  ANSWERS="$(mktemp -d)"
  trap 'rm -rf "$ANSWERS"' EXIT
  ask pools gcloud iam workload-identity-pools list --location=global --show-deleted
  ask accounts gcloud iam service-accounts list
  only_ours
  if there pool; then
    ask providers gcloud iam workload-identity-pools providers list \
      --location=global --workload-identity-pool="$POOL" --show-deleted
  fi
  if there account; then
    ask account-policy gcloud iam service-accounts get-iam-policy "$ACCOUNT"
    ask keys gcloud iam service-accounts keys list --iam-account="$ACCOUNT" --managed-by=user
    gcloud projects get-iam-policy "$PROJECT_ID" --format=json > "$ANSWERS/project-policy.json"
  fi
  only_ours
  for name in pool provider account; do
    if there "$name"; then echo "  The $name is this script's own, with nothing added."
    else echo "  The $name isn't there."; fi
  done
fi
if [[ "$MODE" == check ]]; then
  echo "Nothing was changed. This can't see what the account was given on another table or in another"
  echo "project, or who may use every account in the project."
  exit 0
fi

if ! there pool; then
  run gcloud iam workload-identity-pools create "$POOL" \
    --project="$PROJECT_ID" --location=global --display-name="MOSAIC billing" \
    --description="$MADE_FOR"
fi

if ! there provider; then
  run gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" \
    --project="$PROJECT_ID" --location=global --workload-identity-pool="$POOL" \
    --issuer-uri="$ISSUER" \
    --allowed-audiences="$APP_ID_URI" \
    --attribute-mapping="google.subject=assertion.sub" \
    --attribute-condition="$CONDITION"
fi

if ! there account; then
  run gcloud iam service-accounts create "$ACCOUNT_NAME" \
    --project="$PROJECT_ID" --display-name="MOSAIC billing reader" --description="$MADE_FOR"
fi

# Who may act as the account: MOSAIC's identity. Google knows it by the pool and the subject, whichever
# provider let it in, so the pool has to have this one provider only.
run gcloud iam service-accounts add-iam-policy-binding "$ACCOUNT" \
  --project="$PROJECT_ID" --role=roles/iam.workloadIdentityUser --condition=None --format=none \
  --member="$PRINCIPAL"

# What the account may do: run queries in the project, and read the one table.
run gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --role=roles/bigquery.jobUser --condition=None --format=none \
  --member="serviceAccount:${ACCOUNT}"
run bq add-iam-policy-binding --project_id="$PROJECT_ID" --table=true \
  --member="serviceAccount:${ACCOUNT}" --role=roles/bigquery.dataViewer \
  "${PROJECT_ID}:${DATASET}.${TABLE_NAME}"

if [[ "$MODE" == plan ]]; then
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
