#!/usr/bin/env bash
# One-click teardown. Removes every AWS resource the deploy created.
#   scripts/destroy.sh                   destroy stacks (+ Identity Center mcp-* groups in identity-center mode)
#   scripts/destroy.sh --keep-idc-groups keep the Identity Center groups
. "$(dirname "$0")/common.sh"
load_env
aws_identity
ensure_venv

KEEP_GROUPS=false
for a in "$@"; do case "$a" in --keep-idc-groups) KEEP_GROUPS=true ;; esac; done

if [ -f outputs/deploy-outputs.json ]; then
  log "revoking Quick connector shares / demo group memberships (best effort)"
  python scripts/postdeploy.py pre-destroy || warn "pre-destroy cleanup had errors (continuing)"
fi

log "cdk destroy --all"
(cd infra && cdk destroy --all --force)

if [ "$IDENTITY_MODE" = "identity-center" ] && ! $KEEP_GROUPS; then
  log "deleting Identity Center mcp-* groups"
  python scripts/postdeploy.py delete-idc-groups || warn "could not delete Identity Center groups"
fi

rm -f outputs/cdk-outputs.json outputs/deploy-outputs.json outputs/kiro-mcp.json \
      outputs/quick-connector.md outputs/idc-saml-app.md outputs/NEXT-STEPS.md
log "destroyed. Manual leftovers (if created): Identity Center SAML application, Kiro registry URL setting, Quick connector."
