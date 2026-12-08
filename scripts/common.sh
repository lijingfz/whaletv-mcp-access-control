# Shared shell helpers. Source from scripts/*.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

log()  { printf '\033[1;34m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
warn() { printf '\033[1;33m[warn]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

load_env() {
  if [ -f .env ]; then
    set -a; . ./.env; set +a
  else
    warn ".env not found, using defaults from .env.example (cognito-local mode)"
    set -a; . ./.env.example; set +a
  fi
  export AWS_REGION="${AWS_REGION:-us-east-1}"
  export AWS_DEFAULT_REGION="$AWS_REGION"
  export CDK_DEFAULT_REGION="$AWS_REGION"
  export PROJECT_PREFIX="${PROJECT_PREFIX:-whaletv-mcp}"
  export IDENTITY_MODE="${IDENTITY_MODE:-cognito-local}"
}

ensure_venv() {
  if [ ! -x .venv/bin/python ]; then
    log "creating Python virtualenv"
    if command -v uv >/dev/null; then uv venv .venv -q; else python3 -m venv .venv; fi
  fi
  # shellcheck disable=SC1091
  . .venv/bin/activate
  if ! python -c "import aws_cdk, faker, yaml, mcp, jwt, boto3" 2>/dev/null; then
    log "installing Python dependencies"
    if command -v uv >/dev/null; then
      uv pip install -q -r infra/requirements.txt -r mcp_server/requirements.txt faker pytest
    else
      pip install -q -r infra/requirements.txt -r mcp_server/requirements.txt faker pytest
    fi
  fi
}

aws_identity() {
  export CDK_DEFAULT_ACCOUNT
  CDK_DEFAULT_ACCOUNT="$(aws sts get-caller-identity --query Account --output text)" \
    || die "AWS credentials not available"
  log "account $CDK_DEFAULT_ACCOUNT, region $AWS_REGION, identity mode $IDENTITY_MODE"
}
