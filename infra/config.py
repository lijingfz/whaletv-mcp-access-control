"""Deployment parameters. Read from environment (scripts/deploy.sh loads .env).

Nothing account-specific is hard-coded; account and region come from the CDK
environment (CDK_DEFAULT_ACCOUNT / CDK_DEFAULT_REGION).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _list(name: str) -> list[str]:
    v = os.environ.get(name, "")
    return [x.strip() for x in v.split(",") if x.strip()]


@dataclass(frozen=True)
class Config:
    prefix: str = os.environ.get("PROJECT_PREFIX", "whaletv-mcp")
    identity_mode: str = os.environ.get("IDENTITY_MODE", "cognito-local")  # or identity-center
    cognito_domain_prefix: str = os.environ.get("COGNITO_DOMAIN_PREFIX", "")
    idc_identity_store_id: str = os.environ.get("IDC_IDENTITY_STORE_ID", "")
    idc_saml_metadata_url: str = os.environ.get("IDC_SAML_METADATA_URL", "")
    nat_gateway: bool = _bool("NAT_GATEWAY", True)
    create_demo_users: bool = _bool("CREATE_DEMO_USERS", True)
    extra_quick_redirects: list[str] = field(default_factory=lambda: _list("QUICK_REDIRECT_URLS"))
    extra_kiro_redirects: list[str] = field(default_factory=lambda: _list("KIRO_REDIRECT_URLS"))
    # MCP OAuth resource server identifier and scope: <resource_server>/<scope>
    resource_server: str = os.environ.get("RESOURCE_SERVER_ID", "whaletv-mcp")
    scope_name: str = os.environ.get("RESOURCE_SCOPE", "query")
    # Access-token claim carrying the caller's mcp-* groups (written by the Pre Token Lambda).
    groups_claim: str = os.environ.get("GROUPS_CLAIM", "mcp_groups")
    # Aurora capacity
    aurora_min_acu: float = float(os.environ.get("AURORA_MIN_ACU", "0.5"))
    aurora_max_acu: float = float(os.environ.get("AURORA_MAX_ACU", "2"))

    def __post_init__(self) -> None:
        if self.identity_mode not in ("cognito-local", "identity-center"):
            raise ValueError("IDENTITY_MODE must be cognito-local or identity-center")
        if self.identity_mode == "identity-center" and not self.idc_identity_store_id:
            raise ValueError("IDC_IDENTITY_STORE_ID is required when IDENTITY_MODE=identity-center")

    @property
    def scope(self) -> str:
        return f"{self.resource_server}/{self.scope_name}"

    @property
    def federated(self) -> bool:
        """SAML federation to Identity Center is active only once the metadata URL is known."""
        return self.identity_mode == "identity-center" and bool(self.idc_saml_metadata_url)

    @property
    def runtime_name(self) -> str:
        # AgentCore runtime name pattern: [a-zA-Z][a-zA-Z0-9_]{0,47}
        return self.prefix.replace("-", "_") + "_server"

    @property
    def groups(self) -> list[str]:
        return [r["group"] for r in ROLES["roles"].values()]


def _load_roles() -> dict:
    import yaml
    from pathlib import Path

    p = Path(__file__).resolve().parent.parent / "db" / "roles.yaml"
    return yaml.safe_load(p.read_text(encoding="utf-8"))


ROLES = _load_roles()
