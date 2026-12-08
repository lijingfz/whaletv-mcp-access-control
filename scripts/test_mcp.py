#!/usr/bin/env python3
"""End-to-end check of L1 (connection) and L2 (table/column) behaviour.

Local (server started with AUTH_MODE=insecure-local, tokens are forged):
    python scripts/test_mcp.py --mode local --url http://127.0.0.1:8000/mcp

AWS, cognito-local identity mode (real Cognito USER_PASSWORD_AUTH tokens):
    python scripts/test_mcp.py --mode cognito            # reads outputs/deploy-outputs.json

AWS, a single token you obtained yourself (identity-center mode):
    python scripts/test_mcp.py --mode token --token "$ACCESS_TOKEN" --expect-role admin
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

import jwt
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

# On close, the MCP client sends DELETE <url> to end its session. AgentCore assigns a session id
# but our server is stateless and answers 404; the SDK logs that as a warning. Harmless, so hide it.
logging.getLogger("mcp.client.streamable_http").setLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parent.parent
OUTPUTS = ROOT / "outputs" / "deploy-outputs.json"

# username -> (groups, expected role or None)
USERS = {
    "alice": (["mcp-admin"], "admin"),
    "bob": (["mcp-sales-analyst"], "sales_analyst"),
    "carol": (["mcp-support"], "support"),
    "dave": ([], None),
}

# (description, sql, {role: expected_ok})
CASES = [
    ("近 12 个月每月 GMV 和订单量",
     "SELECT DATE_FORMAT(order_date,'%Y-%m') ym, COUNT(*) n, ROUND(SUM(total_amount),2) gmv FROM orders "
     "WHERE status NOT IN ('cancelled','refunded') GROUP BY ym ORDER BY ym DESC LIMIT 12",
     {"admin": True, "sales_analyst": True, "support": False}),
    ("毛利最高的 10 个商品",
     "SELECT p.name, ROUND(SUM(oi.quantity*(oi.unit_price-p.cost_price)),2) margin FROM order_items oi "
     "JOIN products p ON p.product_id=oi.product_id GROUP BY p.name ORDER BY margin DESC LIMIT 10",
     {"admin": True, "sales_analyst": False, "support": False}),
    ("订单 SO20250605000001 的收货人电话和运单号",
     "SELECT a.recipient, a.phone, s.carrier, s.tracking_no FROM orders o JOIN addresses a ON a.address_id=o.address_id "
     "JOIN shipments s ON s.order_id=o.order_id WHERE o.order_no='SO20250605000001'",
     {"admin": True, "sales_analyst": False, "support": True}),
    ("各省 VIP(>=2) 客户数",
     "SELECT province, COUNT(*) vip_customers FROM customers WHERE vip_level>=2 GROUP BY province ORDER BY vip_customers DESC",
     {"admin": True, "sales_analyst": True, "support": False}),
    ("各部门平均薪资",
     "SELECT department, ROUND(AVG(salary)) avg_salary FROM employees GROUP BY department",
     {"admin": True, "sales_analyst": False, "support": False}),
    ("客户 1 的联系方式",
     "SELECT full_name, email, phone FROM customers WHERE customer_id=1",
     {"admin": True, "sales_analyst": False, "support": True}),
    ("SELECT * 自动裁列",
     "SELECT * FROM customers LIMIT 2",
     {"admin": True, "sales_analyst": True, "support": True}),
    ("写操作被拒",
     "DELETE FROM orders WHERE order_id=1",
     {"admin": False, "sales_analyst": False, "support": False}),
]


def forge_token(username: str, groups: list[str], client_id: str = "local-client", scope: str = "whaletv-mcp/query") -> str:
    now = int(time.time())
    claims = {"sub": f"local-{username}", "username": username, "email": f"{username}@example.com",
              "cognito:groups": groups, "mcp_groups": groups, "client_id": client_id, "scope": f"openid {scope}",
              "token_use": "access", "iat": now, "exp": now + 3600, "iss": "local"}
    if not groups:
        del claims["cognito:groups"]
        del claims["mcp_groups"]
    return jwt.encode(claims, "local-secret", algorithm="HS256")


def cognito_token(username: str, password: str, client_id: str, region: str) -> str:
    import boto3
    c = boto3.client("cognito-idp", region_name=region)
    r = c.initiate_auth(ClientId=client_id, AuthFlow="USER_PASSWORD_AUTH",
                        AuthParameters={"USERNAME": username, "PASSWORD": password})
    return r["AuthenticationResult"]["AccessToken"]


def _saved_password() -> str | None:
    """Password written by postdeploy.py (outputs/demo-credentials.json)."""
    p = ROOT / "outputs" / "demo-credentials.json"
    if p.exists():
        try:
            return json.loads(p.read_text()).get("password")
        except (OSError, ValueError):
            return None
    return None


def _payload(result) -> dict:
    for c in result.content:
        if getattr(c, "type", "") == "text":
            try:
                return json.loads(c.text)
            except json.JSONDecodeError:
                return {"ok": False, "raw": c.text}
    if getattr(result, "structuredContent", None):
        return result.structuredContent
    return {"ok": False, "raw": str(result)}


async def run_user(url: str, token: str, label: str, expect_role: str | None) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    print(f"\n=== {label} (expected role: {expect_role or 'NONE -> rejected'}) ===")
    try:
        async with streamablehttp_client(url, headers=headers, timeout=60) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = await s.list_tools()
                names = sorted(t.name for t in tools.tools)
                print(f"tools/list -> {names}")
                if expect_role is None:
                    # AgentCore should have rejected before we got here (401/403). Locally the server
                    # still answers but every tool returns unauthorized.
                    who = _payload(await s.call_tool("whoami", {}))
                    if who.get("ok"):
                        failures.append("user without mcp-* group got a role")
                    print(f"whoami -> {who.get('error')}: {who.get('message')}")
                    return failures

                who = _payload(await s.call_tool("whoami", {}))
                role = who.get("role", {}).get("name")
                print(f"whoami -> role={role} tables={sorted(who.get('visible_tables', {}))}")
                if role != expect_role:
                    failures.append(f"role {role} != {expect_role}")

                lt = _payload(await s.call_tool("list_tables", {}))
                print(f"list_tables -> {len(lt.get('tables', []))} tables")

                dt = _payload(await s.call_tool("describe_table", {"table": "customers"}))
                cols = [c["name"] for c in dt.get("columns", [])]
                print(f"describe_table(customers) -> {cols if dt.get('ok') else dt.get('message')}")

                for desc, sql, expect in CASES:
                    want = expect[expect_role]
                    res = _payload(await s.call_tool("run_query", {"sql": sql}))
                    got = bool(res.get("ok"))
                    mark = "PASS" if got == want else "FAIL"
                    detail = f"{res.get('row_count')} rows" if got else f"{res.get('error')}: {str(res.get('message'))[:110]}"
                    print(f"  [{mark}] {desc:28s} expect={'allow' if want else 'deny ':5s} -> {detail}")
                    if got != want:
                        failures.append(f"{label}: {desc}")
                    if desc.startswith("SELECT *") and got:
                        if expect_role != "admin" and ("email" in res["columns"]) == (expect_role == "sales_analyst"):
                            failures.append(f"{label}: SELECT * column set unexpected: {res['columns']}")
    except Exception as e:  # noqa: BLE001
        msg = _flatten_exception(e)
        if expect_role is None and any(code in msg for code in ("401", "403", "Unauthorized", "Forbidden", "Authorization denied")):
            print(f"connection rejected by AgentCore as expected: {msg[:140]}")
        else:
            print(f"ERROR: {msg[:300]}")
            failures.append(f"{label}: {msg[:120]}")
    return failures


def _flatten_exception(e: BaseException) -> str:
    """ExceptionGroup-aware string: anyio TaskGroups wrap the real HTTP error."""
    parts = [str(e)]
    sub = getattr(e, "exceptions", None)
    if sub:
        for s in sub:
            parts.append(_flatten_exception(s))
    cause = e.__cause__ or e.__context__
    if cause is not None and cause is not e:
        parts.append(_flatten_exception(cause))
    return " | ".join(p for p in parts if p)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["local", "cognito", "token"], default="local")
    ap.add_argument("--url", default=None)
    ap.add_argument("--token", default=None)
    ap.add_argument("--expect-role", default=None)
    ap.add_argument("--password", default=os.environ.get("DEMO_USER_PASSWORD") or _saved_password())
    ap.add_argument("--users", default=",".join(USERS))
    args = ap.parse_args()

    outputs = json.loads(OUTPUTS.read_text()) if OUTPUTS.exists() else {}
    url = args.url or outputs.get("McpUrl") or "http://127.0.0.1:8000/mcp"
    print(f"MCP URL: {url}")

    failures: list[str] = []
    if args.mode == "token":
        failures += await run_user(url, args.token, "token", args.expect_role)
    else:
        for u in args.users.split(","):
            groups, role = USERS[u]
            if args.mode == "local":
                token = forge_token(u, groups)
            else:
                if not args.password:
                    sys.exit("no demo password: set DEMO_USER_PASSWORD, pass --password, or run scripts/postdeploy.py first")
                token = cognito_token(u, args.password, outputs["KiroClientId"], outputs["Region"])
            failures += await run_user(url, token, u, role)

    print("\n" + ("ALL CHECKS PASSED" if not failures else "FAILURES:\n  " + "\n  ".join(failures)))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
