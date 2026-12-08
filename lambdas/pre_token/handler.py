"""Cognito Pre Token Generation (V2_0) trigger.

Writes the caller's MCP groups into a custom access-token claim, `mcp_groups`,
which AgentCore's JWT authorizer (L1) and the MCP server (L2) both read.

Why a custom claim instead of cognito:groups: for users federated from IAM
Identity Center, Cognito did not apply `groupOverrideDetails` to the access
token (verified: the Lambda returned ['mcp-admin'], the issued token had no
cognito:groups), while `claimsToAddOrOverride` in the same response was applied.
A custom claim is therefore the reliable path for both user types.

Group sources:
  - federated users: Identity Store lookup by email (SAML carries no groups)
  - native users:    the Cognito user-pool groups in the request

Also adds the MCP resource-server scope for native users whose tokens come from
USER_PASSWORD_AUTH / SRP (only aws.cognito.signin.user.admin by default).
"""
from __future__ import annotations

import logging
import os
import time

import boto3

log = logging.getLogger()
log.setLevel(logging.INFO)

IDENTITY_STORE_ID = os.environ.get("IDENTITY_STORE_ID", "")
GROUP_PREFIX = os.environ.get("GROUP_PREFIX", "mcp-")
GROUPS_CLAIM = os.environ.get("GROUPS_CLAIM", "mcp_groups")
MCP_SCOPE = os.environ.get("MCP_SCOPE", "")

CACHE_TTL = int(os.environ.get("GROUP_CACHE_TTL", "60"))  # seconds; bounds how long a group change can lag

_ids = boto3.client("identitystore") if IDENTITY_STORE_ID else None
_cache: dict[str, tuple[float, list[str]]] = {}


def _idc_groups_for_email(email: str) -> list[str]:
    if _ids is None:
        return []
    hit = _cache.get(email)
    if hit and time.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]
    try:
        user_id = _ids.get_user_id(
            IdentityStoreId=IDENTITY_STORE_ID,
            AlternateIdentifier={"UniqueAttribute": {"AttributePath": "emails.value", "AttributeValue": email}},
        )["UserId"]
    except _ids.exceptions.ResourceNotFoundException:
        log.warning("no Identity Center user with email %s", email)
        _cache[email] = (time.monotonic(), [])
        return []

    names: list[str] = []
    for page in _ids.get_paginator("list_group_memberships_for_member").paginate(
            IdentityStoreId=IDENTITY_STORE_ID, MemberId={"UserId": user_id}):
        for m in page["GroupMemberships"]:
            names.append(_ids.describe_group(IdentityStoreId=IDENTITY_STORE_ID, GroupId=m["GroupId"])["DisplayName"])
    groups = sorted(n for n in names if n.startswith(GROUP_PREFIX))
    _cache[email] = (time.monotonic(), groups)
    return groups


def handler(event: dict, _ctx) -> dict:
    req = event["request"]
    attrs = req.get("userAttributes", {})
    username = event.get("userName", "")
    is_federated = "identities" in attrs  # Cognito sets this only for federated users
    scopes = req.get("scopes") or []
    email = attrs.get("email", "")
    group_cfg = req.get("groupConfiguration") or {}

    if is_federated:
        groups = _idc_groups_for_email(email) if email else []
    else:
        groups = sorted(g for g in group_cfg.get("groupsToOverride", []) if g.startswith(GROUP_PREFIX))

    claims: dict = {GROUPS_CLAIM: groups}
    if email:
        claims["email"] = email
    access: dict = {"claimsToAddOrOverride": claims}
    if MCP_SCOPE and MCP_SCOPE not in scopes:
        access["scopesToAdd"] = [MCP_SCOPE]

    details: dict = {
        "accessTokenGeneration": access,
        "idTokenGeneration": {"claimsToAddOrOverride": {GROUPS_CLAIM: groups}},
    }
    if is_federated:
        # Best effort: also try to populate cognito:groups (full object, as in the docs example).
        details["groupOverrideDetails"] = {
            "groupsToOverride": groups,
            "iamRolesToOverride": group_cfg.get("iamRolesToOverride") or [],
            "preferredRole": group_cfg.get("preferredRole"),
        }

    log.info("%s user %s (%s) -> %s=%s, scopes+%s", "federated" if is_federated else "native",
             username, email, GROUPS_CLAIM, groups, access.get("scopesToAdd"))
    event["response"] = {"claimsAndScopeOverrideDetails": details}
    return event
