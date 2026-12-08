"""Map the inbound bearer token to a user identity.

AgentCore has already validated the JWT (signature, issuer, client, scope,
group claim) before the request reaches us. We verify it again against the
Cognito JWKS because it is cheap and keeps the server safe if it is ever run
behind something less strict. AUTH_MODE=insecure-local disables verification
for MCP Inspector testing on a laptop.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

import jwt
from jwt import PyJWKClient

log = logging.getLogger("mcp.auth")

ISSUER = os.environ.get("COGNITO_ISSUER", "")
AUTH_MODE = os.environ.get("AUTH_MODE", "verify")  # verify | insecure-local
GROUPS_CLAIM = os.environ.get("GROUPS_CLAIM", "mcp_groups")
_jwks: PyJWKClient | None = PyJWKClient(f"{ISSUER}/.well-known/jwks.json", cache_keys=True) if ISSUER else None


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class User:
    sub: str
    username: str
    email: str
    groups: list[str] = field(default_factory=list)
    client_id: str = ""
    scopes: list[str] = field(default_factory=list)


def bearer_from_headers(headers) -> str:
    value = headers.get("authorization") or headers.get("Authorization") or ""
    if not value.lower().startswith("bearer "):
        raise AuthError("Missing bearer token.")
    return value.split(" ", 1)[1].strip()


def user_from_token(token: str) -> User:
    if AUTH_MODE == "insecure-local":
        claims = jwt.decode(token, options={"verify_signature": False})
    else:
        if _jwks is None:
            raise AuthError("Server misconfigured: COGNITO_ISSUER not set.")
        try:
            key = _jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=["RS256"], issuer=ISSUER,
                                options={"verify_aud": False})  # Cognito access tokens carry client_id, not aud
        except jwt.PyJWTError as e:
            raise AuthError(f"Invalid token: {e}") from e
        if claims.get("token_use") not in (None, "access"):
            raise AuthError("Access token required.")

    groups = claims.get(GROUPS_CLAIM) or claims.get("cognito:groups") or []
    if isinstance(groups, str):
        groups = [groups]
    return User(
        sub=claims.get("sub", ""),
        username=claims.get("username") or claims.get("cognito:username") or claims.get("sub", ""),
        email=claims.get("email", ""),
        groups=list(groups),
        client_id=claims.get("client_id", ""),
        scopes=str(claims.get("scope", "")).split(),
    )
