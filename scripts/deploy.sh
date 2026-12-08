#!/usr/bin/env bash
# One-click deploy: preflight -> data -> cdk deploy --all -> post-deploy wiring -> outputs/.
#   scripts/deploy.sh            full deploy
#   scripts/deploy.sh --regen    regenerate seed data first (forces a data reload)
. "$(dirname "$0")/common.sh"
load_env

REGEN=false
for a in "$@"; do case "$a" in --regen) REGEN=true ;; esac; done

# ---------------------------------------------------------------- preflight
for t in aws docker cdk python3; do command -v "$t" >/dev/null || die "$t is required"; done
docker info >/dev/null 2>&1 || die "docker daemon not reachable"
aws_identity
ensure_venv

if [ "$IDENTITY_MODE" = "identity-center" ]; then
  if [ -z "${IDC_IDENTITY_STORE_ID:-}" ] || [ -z "${IDC_INSTANCE_ARN:-}" ]; then
    log "auto-detecting IAM Identity Center instance"
    read -r IDC_INSTANCE_ARN IDC_IDENTITY_STORE_ID < <(aws sso-admin list-instances \
      --query 'Instances[0].[InstanceArn,IdentityStoreId]' --output text)
    [ "$IDC_INSTANCE_ARN" != "None" ] || die "no Identity Center instance visible in $AWS_REGION; set IDC_* in .env or use IDENTITY_MODE=cognito-local"
    export IDC_INSTANCE_ARN IDC_IDENTITY_STORE_ID
  fi
  log "Identity Center: $IDC_INSTANCE_ARN (store $IDC_IDENTITY_STORE_ID)"

  # The SAML metadata URL is derived from the application ARN:
  #   https://portal.sso.<region>.amazonaws.com/saml/metadata/base64("<account>_ins-<app-id>")
  if [ -n "${IDC_SAML_APP_ARN:-}" ] && [ -z "${IDC_SAML_METADATA_URL:-}" ]; then
    app_id="${IDC_SAML_APP_ARN##*/apl-}"
    IDC_SAML_METADATA_URL="https://portal.sso.${AWS_REGION}.amazonaws.com/saml/metadata/$(printf '%s' "${CDK_DEFAULT_ACCOUNT}_ins-${app_id}" | base64 -w0)"
    if curl -sf "$IDC_SAML_METADATA_URL" | grep -q EntityDescriptor; then
      export IDC_SAML_METADATA_URL
      log "derived SAML metadata URL from IDC_SAML_APP_ARN: $IDC_SAML_METADATA_URL"
    else
      die "could not fetch SAML metadata at $IDC_SAML_METADATA_URL; copy the URL from the Identity Center console into IDC_SAML_METADATA_URL"
    fi
  fi
fi

# arm64 image build on an x86_64 Linux host needs QEMU binfmt once.
if [ "$(uname -s)" = "Linux" ] && [ "$(uname -m)" = "x86_64" ] && [ ! -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
  log "installing QEMU binfmt for arm64 image builds"
  docker run --privileged --rm tonistiigi/binfmt --install arm64 >/dev/null
fi

# ---------------------------------------------------------------- data + policy
if $REGEN || [ ! -f db/seed/manifest.json ]; then
  log "generating seed data"; python db/generate_data.py
fi
python db/render.py
cp policy/data-policy.json mcp_server/data-policy.json
python -m pytest mcp_server/tests -q >/dev/null || die "sql_guard unit tests failed"

# ---------------------------------------------------------------- cdk
if ! aws cloudformation describe-stacks --stack-name CDKToolkit >/dev/null 2>&1; then
  log "bootstrapping CDK in $CDK_DEFAULT_ACCOUNT/$AWS_REGION"
  (cd infra && cdk bootstrap "aws://$CDK_DEFAULT_ACCOUNT/$AWS_REGION")
fi

mkdir -p outputs
log "cdk deploy --all (first run takes ~20-25 min: Aurora + arm64 image build)"
(cd infra && cdk deploy --all --require-approval never --outputs-file ../outputs/cdk-outputs.json)

# ---------------------------------------------------------------- post-deploy
log "post-deploy wiring"
python scripts/postdeploy.py

log "done. See outputs/NEXT-STEPS.md"
