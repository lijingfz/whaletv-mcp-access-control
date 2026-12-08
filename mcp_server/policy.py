"""L2 policy: role -> {table: [columns]}.

Loaded from SSM (POLICY_PARAM) with a short TTL so edits in the console take
effect within a minute; falls back to the policy file baked into the image.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("mcp.policy")

POLICY_PARAM = os.environ.get("POLICY_PARAM")
POLICY_FILE = Path(os.environ.get("POLICY_FILE", Path(__file__).with_name("data-policy.json")))
TTL_SECONDS = int(os.environ.get("POLICY_TTL", "60"))


@dataclass(frozen=True)
class RolePolicy:
    name: str
    description: str
    group: str
    db_user: str
    secret_name_suffix: str
    tables: dict[str, list[str]]  # visible table -> visible columns (explicit, never "*")

    def visible(self, table: str) -> bool:
        return table in self.tables

    def columns(self, table: str) -> list[str]:
        return self.tables.get(table, [])


class Policy:
    def __init__(self, doc: dict) -> None:
        self.version = doc.get("version", 1)
        self.database: str = doc["database"]
        self.role_priority: list[str] = doc["role_priority"]
        self.all_tables: dict[str, list[str]] = doc.get("all_tables", {})
        self.roles: dict[str, RolePolicy] = {
            name: RolePolicy(name=name, description=r.get("description", ""), group=r["group"], db_user=r["db_user"],
                             secret_name_suffix=r["secret_name_suffix"], tables=r["tables"])
            for name, r in doc["roles"].items()
        }
        self.group_to_role = {r.group: name for name, r in self.roles.items()}

    def role_for_groups(self, groups: list[str]) -> RolePolicy | None:
        """Highest-priority role whose group the user belongs to."""
        hits = {self.group_to_role[g] for g in groups if g in self.group_to_role}
        for name in self.role_priority:
            if name in hits:
                return self.roles[name]
        return None


class PolicyLoader:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._policy: Policy | None = None
        self._loaded_at = 0.0
        self._ssm = None
        if POLICY_PARAM:
            import boto3
            self._ssm = boto3.client("ssm")

    def get(self) -> Policy:
        now = time.monotonic()
        with self._lock:
            if self._policy is None or now - self._loaded_at > TTL_SECONDS:
                self._policy = self._load()
                self._loaded_at = now
            return self._policy

    def _load(self) -> Policy:
        if self._ssm is not None:
            try:
                raw = self._ssm.get_parameter(Name=POLICY_PARAM)["Parameter"]["Value"]
                log.info("policy loaded from SSM %s", POLICY_PARAM)
                return Policy(json.loads(raw))
            except Exception as e:  # noqa: BLE001
                if self._policy is not None:
                    log.warning("SSM policy reload failed, keeping previous: %s", e)
                    return self._policy
                log.warning("SSM policy load failed, falling back to file: %s", e)
        log.info("policy loaded from %s", POLICY_FILE)
        return Policy(json.loads(POLICY_FILE.read_text(encoding="utf-8")))


loader = PolicyLoader()
