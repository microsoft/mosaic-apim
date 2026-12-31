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
# changes nothing, and shows the commands that undo the setup it looked at.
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
BQ_TABLE="${PROJECT_ID}:${DATASET}.${TABLE_NAME}"
ISSUER="https://sts.windows.net/${TENANT_ID}"
CONDITION="assertion.sub == '${MOSAIC_OBJECT_ID}'"
# Written on the pool and the account, so that a later run knows what they're for. Google can't list
# the tables an account can read.
MADE_FOR="Made by MOSAIC's setup.sh, only for ${TABLE}"
(( ${#MADE_FOR} <= 256 )) || fail "TABLE is too long. Google keeps 256 characters of what the script notes."

show() { printf '  '; printf '%q ' "$@"; printf '\n'; }

# Shows a command, and runs it only with --apply.
run() {
  show "$@"
  if [[ "$MODE" == apply ]]; then "$@"; fi
}

# Keeps what Google answers under a name, for compare. bq writes its errors where its answers go.
ask() {
  "${@:2}" > "$ANSWERS/$1.json" < /dev/null || { cat "$ANSWERS/$1.json" >&2; return 1; }
}

# Says what's there of what this script makes: the pool, the provider, the account and the three grants.
# If one isn't exactly as the script makes it, has something added, or can be used by something else, it
# says that too, and fails.
compare() {
  python3 - "$ANSWERS" "$POOL" "$PROVIDER" "$ACCOUNT" "$PROJECT_ID" "$MADE_FOR" "$ISSUER" \
    "$APP_ID_URI" "$CONDITION" "$PRINCIPAL" <<'PYTHON'
import json
import os
import re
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
        text = file.read()
    # bq can greet someone who's new to it before it answers.
    start = re.search(r"^[\[{]", text, re.MULTILINE)
    try:
        return json.JSONDecoder().raw_decode(text, start.start() if start else 0)[0]
    except ValueError:
        wrong.append(f"Google's answer about the {name} can't be read, so it can't be checked.")
        return None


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
    if usable(f"The pool {pool_name}", pool,
              f"gcloud iam workload-identity-pools undelete {pool_name} {where}"):
        there.append("pool")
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
    if oidc.get("jwksJson"):
        wrong.append("The provider has signing keys that someone uploaded. Google then trusts those and not "
                     "Entra's, so whoever has them could sign in as MOSAIC.")
    for name in sorted(set(oidc) - {"issuerUri", "allowedAudiences", "jwksJson"}):
        if oidc[name]:
            wrong.append(f"The provider has {name}, which this script doesn't set.")

for_this_table = False
for account in answer("accounts") or []:
    if account["email"] != account_email:
        continue
    there.append("account")
    if account.get("disabled"):
        wrong.append(f"The account {account_email} is turned off.")
    for_this_table = account.get("description") == made_for
    same(f"The description of the account {account_email}", account.get("description"), made_for)


def grants(policy):
    for binding in (policy or {}).get("bindings", []):
        for member in binding.get("members", []):
            limited = " with a condition" if binding.get("condition") else ""
            yield member, binding["role"] + limited


reader = f"serviceAccount:{account_email}"
pool_path = principal.partition(":")[2].partition("/subject/")[0]


def check(member, role, on):
    # The identities of a pool can be given roles of their own, without the account.
    if member.lower() == reader.lower():
        wrong.append(f"The account has {role} on {on}.")
    elif member.partition(":")[2].startswith(pool_path + "/"):
        wrong.append(f"{member} has {role} on {on}, without the account.")


for member, role in grants(answer("account-policy")):
    if (member, role) == (principal, "roles/iam.workloadIdentityUser"):
        # With another table's note, this is another setup of the same MOSAIC, and not the one to stop.
        if for_this_table:
            there.append("sign-in")
    else:
        wrong.append(f"{member} has {role} on the account.")
for name, made, on in (
    ("project-policy", "roles/bigquery.jobUser", "the project"),
    ("table-policy", "roles/bigquery.dataViewer", "the table"),
):
    for member, role in grants(answer(name)):
        if (member.lower(), role) == (reader.lower(), made):
            there.append(name)
        else:
            check(member, role, on)
for entry in (answer("dataset") or {}).get("access", []):
    member = entry.get("iamMember") or f"serviceAccount:{entry.get('userByEmail')}"
    check(member, entry.get("role"), "the table's whole dataset")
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
  THERE=" $(compare) " && return
  if [[ "$MODE" == check ]]; then
    if there sign-in; then
      echo "To stop MOSAIC and leave everything else as it is, run:" >&2
      stop_mosaic >&2
    fi
    fail "that isn't only what this script makes for this table and identity. Don't delete it before you know
what else uses it."
  fi
  fail "that isn't what this script makes for this table and identity, so it granted
nothing. Use names that are free, with POOL=<name> and ACCOUNT_NAME=<name>. Or, if this is an earlier setup
of yours, undo it first. docs/billing-access-setup.md says how."
}

stop_mosaic() {
  show gcloud iam service-accounts remove-iam-policy-binding "$ACCOUNT" --project="$PROJECT_ID" \
    --role=roles/iam.workloadIdentityUser --condition=None --member="$PRINCIPAL"
}

# Shows how to undo what's there, with the names that were just checked. It runs none of it.
show_undo() {
  echo
  echo "To undo this setup, run these in this order. The first stops MOSAIC. Run the others only if nobody else"
  echo "uses the account or the pool:"
  if there sign-in; then stop_mosaic; fi
  if there table-policy; then
    show bq remove-iam-policy-binding --project_id="$PROJECT_ID" --table=true \
      --member="serviceAccount:${ACCOUNT}" --role=roles/bigquery.dataViewer "$BQ_TABLE"
  fi
  if there project-policy; then
    show gcloud projects remove-iam-policy-binding "$PROJECT_ID" --role=roles/bigquery.jobUser \
      --condition=None --member="serviceAccount:${ACCOUNT}"
  fi
  if there account; then show gcloud iam service-accounts delete "$ACCOUNT" --project="$PROJECT_ID"; fi
  if there pool; then
    show gcloud iam workload-identity-pools delete "$POOL" --project="$PROJECT_ID" --location=global
  fi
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
  ask pools gcloud iam workload-identity-pools list --format=json \
    --project="$PROJECT_ID" --location=global --show-deleted
  ask accounts gcloud iam service-accounts list --format=json --project="$PROJECT_ID"
  # Only finds out what else there is to ask about. What's wrong is said once, at the end.
  THERE=" $(compare 2> /dev/null) " || true
  if there pool; then
    ask providers gcloud iam workload-identity-pools providers list --format=json \
      --project="$PROJECT_ID" --location=global --workload-identity-pool="$POOL" --show-deleted
  fi
  if there account; then
    ask account-policy gcloud iam service-accounts get-iam-policy "$ACCOUNT" --format=json \
      --project="$PROJECT_ID"
    ask keys gcloud iam service-accounts keys list --format=json \
      --project="$PROJECT_ID" --iam-account="$ACCOUNT" --managed-by=user
  fi
  if there pool || there account; then
    ask project-policy gcloud projects get-iam-policy "$PROJECT_ID" --format=json
    ask table-policy bq get-iam-policy --project_id="$PROJECT_ID" --table=true "$BQ_TABLE"
    ask dataset bq show --project_id="$PROJECT_ID" --format=prettyjson "${PROJECT_ID}:${DATASET}"
  fi
  only_ours
  for name in pool provider account; do
    if there "$name"; then echo "  The $name is this script's own, with nothing added."
    else echo "  The $name isn't there."; fi
  done
fi
if [[ "$MODE" == check ]]; then
  echo "Nothing was changed. This can't see what the account or the pool was given on anything else, such as"
  echo "another table or project, or gets through a group, a folder or the organization. Nor can it see who may"
  echo "use every account in the project."
  if there pool || there account; then show_undo; fi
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
  "$BQ_TABLE"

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
