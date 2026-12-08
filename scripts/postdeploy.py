#!/usr/bin/env python3
"""Post-deploy wiring that CloudFormation cannot do, plus helper subcommands.

    postdeploy.py                       (default) collect outputs, set demo passwords / Identity Center
                                        groups, write outputs/*.md and outputs/kiro-mcp.json
    postdeploy.py share-quick <id>      share a Quick MCP connector (viewer) with the mcp-* groups
    postdeploy.py idc-groups            (re)apply Identity Center groups + IDC_DEMO_ASSIGNMENTS + SAML app assignment
    postdeploy.py remove-demo-users     remove demo users from the mcp-* Identity Center groups (stop licences)
    postdeploy.py delete-idc-groups     delete the mcp-* Identity Center groups
    postdeploy.py pre-destroy           revoke Quick shares recorded in outputs/, remove demo memberships
"""
from __future__ import annotations

import json
import os
import secrets
import string
import sys
from pathlib import Path

import boto3
import yaml
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "outputs"
OUT.mkdir(exist_ok=True)
CDK_OUTPUTS = OUT / "cdk-outputs.json"
DEPLOY_OUTPUTS = OUT / "deploy-outputs.json"
CREDS = OUT / "demo-credentials.json"
STATE = OUT / "state.json"

ROLES = yaml.safe_load((ROOT / "db" / "roles.yaml").read_text(encoding="utf-8"))
GROUPS = [r["group"] for r in ROLES["roles"].values()]
GROUP_DESC = {r["group"]: r["description"] for r in ROLES["roles"].values()}
REGION = os.environ.get("AWS_REGION", "us-east-1")
PREFIX = os.environ.get("PROJECT_PREFIX", "whaletv-mcp")
MODE = os.environ.get("IDENTITY_MODE", "cognito-local")
DEMO_USERS = {"alice": "admin", "bob": "sales_analyst", "carol": "support", "dave": None}
QUICK_VIEWER_ACTIONS = ["quicksight:DescribeActionConnector", "quicksight:ListActionConnectors"]

session = boto3.Session(region_name=REGION)
ACCOUNT = session.client("sts").get_caller_identity()["Account"]


# ------------------------------------------------------------------ state helpers

def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(st: dict) -> None:
    STATE.write_text(json.dumps(st, indent=2, ensure_ascii=False))


def outputs() -> dict:
    if DEPLOY_OUTPUTS.exists():
        return json.loads(DEPLOY_OUTPUTS.read_text())
    if not CDK_OUTPUTS.exists():
        sys.exit("outputs/cdk-outputs.json not found. Run scripts/deploy.sh first.")
    raw = json.loads(CDK_OUTPUTS.read_text())
    flat: dict[str, str] = {}
    for stack, kv in raw.items():
        for k, v in kv.items():
            # CDK may suffix exported output keys; keep the plain name.
            key = k.split("Export")[0] if "Export" in k else k
            flat[key] = v
    flat.update(Region=REGION, Account=ACCOUNT, Prefix=PREFIX, IdentityMode=MODE)
    DEPLOY_OUTPUTS.write_text(json.dumps(flat, indent=2, ensure_ascii=False))
    return flat


# ------------------------------------------------------------------ cognito-local

def ensure_demo_passwords(out: dict) -> str:
    pw = os.environ.get("DEMO_USER_PASSWORD") or (json.loads(CREDS.read_text())["password"] if CREDS.exists() else "")
    if not pw:
        alphabet = string.ascii_letters + string.digits
        pw = "Wt" + "".join(secrets.choice(alphabet) for _ in range(14)) + "9!"
    idp = session.client("cognito-idp")
    for user in DEMO_USERS:
        idp.admin_set_user_password(UserPoolId=out["UserPoolId"], Username=user, Password=pw, Permanent=True)
    CREDS.write_text(json.dumps({"password": pw, "users": DEMO_USERS}, indent=2))
    CREDS.chmod(0o600)
    print(f"demo users {', '.join(DEMO_USERS)} ready; password in {CREDS.relative_to(ROOT)}")
    return pw


def quick_client_secret(out: dict) -> str:
    idp = session.client("cognito-idp")
    r = idp.describe_user_pool_client(UserPoolId=out["UserPoolId"], ClientId=out["QuickClientId"])
    return r["UserPoolClient"].get("ClientSecret", "")


# ------------------------------------------------------------------ identity center

def idc_clients():
    return session.client("identitystore"), session.client("sso-admin")


def ensure_idc_groups(store_id: str) -> dict[str, str]:
    ids, _ = idc_clients()
    existing = {g["DisplayName"]: g["GroupId"] for p in ids.get_paginator("list_groups").paginate(IdentityStoreId=store_id)
                for g in p["Groups"]}
    result = {}
    for g in GROUPS:
        if g in existing:
            result[g] = existing[g]
        else:
            r = ids.create_group(IdentityStoreId=store_id, DisplayName=g, Description=GROUP_DESC[g])
            result[g] = r["GroupId"]
            print(f"created Identity Center group {g}")
    return result


def apply_idc_assignments(store_id: str, group_ids: dict[str, str]) -> list[dict]:
    ids, _ = idc_clients()
    spec = os.environ.get("IDC_DEMO_ASSIGNMENTS", "")
    applied = []
    for item in [x.strip() for x in spec.split(",") if x.strip()]:
        username, group = item.split("=", 1)
        if group not in group_ids:
            print(f"skip {item}: unknown group"); continue
        try:
            uid = ids.get_user_id(IdentityStoreId=store_id,
                                  AlternateIdentifier={"UniqueAttribute": {"AttributePath": "userName", "AttributeValue": username}})["UserId"]
        except ClientError:
            print(f"skip {item}: user not found"); continue
        try:
            r = ids.create_group_membership(IdentityStoreId=store_id, GroupId=group_ids[group], MemberId={"UserId": uid})
            applied.append({"user": username, "group": group, "membership_id": r["MembershipId"]})
            print(f"added {username} -> {group}")
        except ids.exceptions.ConflictException:
            print(f"{username} already in {group}")
    return applied


def assign_groups_to_saml_app(group_ids: dict[str, str]) -> None:
    app_arn = os.environ.get("IDC_SAML_APP_ARN", "")
    if not app_arn:
        return
    _, sso = idc_clients()
    for g, gid in group_ids.items():
        try:
            sso.create_application_assignment(ApplicationArn=app_arn, PrincipalId=gid, PrincipalType="GROUP")
            print(f"assigned group {g} to SAML application")
        except sso.exceptions.ConflictException:
            pass


def remove_demo_memberships(store_id: str) -> None:
    ids, _ = idc_clients()
    st = load_state()
    for m in st.get("idc_memberships", []):
        try:
            ids.delete_group_membership(IdentityStoreId=store_id, MembershipId=m["membership_id"])
            print(f"removed {m['user']} from {m['group']}")
        except ClientError as e:
            print(f"could not remove {m}: {e}")
    st["idc_memberships"] = []
    save_state(st)


def delete_idc_groups(store_id: str) -> None:
    ids, _ = idc_clients()
    for p in ids.get_paginator("list_groups").paginate(IdentityStoreId=store_id):
        for g in p["Groups"]:
            if g["DisplayName"] in GROUPS:
                ids.delete_group(IdentityStoreId=store_id, GroupId=g["GroupId"])
                print(f"deleted Identity Center group {g['DisplayName']}")


# ------------------------------------------------------------------ quick

def quick_group_arn(group: str) -> str:
    return f"arn:aws:quicksight:{REGION}:{ACCOUNT}:group/default/{group}"


def share_quick(connector_id: str) -> None:
    qs = session.client("quicksight")
    grants = [{"Principal": quick_group_arn(g), "Actions": QUICK_VIEWER_ACTIONS} for g in GROUPS]
    r = qs.update_action_connector_permissions(AwsAccountId=ACCOUNT, ActionConnectorId=connector_id, GrantPermissions=grants)
    st = load_state()
    st.setdefault("quick_connectors", [])
    if connector_id not in st["quick_connectors"]:
        st["quick_connectors"].append(connector_id)
    save_state(st)
    print(f"shared connector {connector_id} with {', '.join(GROUPS)}")
    for p in r["Permissions"]:
        print(f"  {p['Principal'].split(':')[-1]:40s} {len(p['Actions'])} actions")


def revoke_quick_shares() -> None:
    qs = session.client("quicksight")
    st = load_state()
    for cid in st.get("quick_connectors", []):
        try:
            qs.update_action_connector_permissions(
                AwsAccountId=ACCOUNT, ActionConnectorId=cid,
                RevokePermissions=[{"Principal": quick_group_arn(g), "Actions": QUICK_VIEWER_ACTIONS} for g in GROUPS])
            print(f"revoked shares on connector {cid}")
        except ClientError as e:
            print(f"could not revoke on {cid}: {e}")
    st["quick_connectors"] = []
    save_state(st)


# ------------------------------------------------------------------ documents

def write_docs(out: dict, quick_secret: str, demo_pw: str | None) -> None:
    scope = out["Scope"]
    kiro_direct = {
        "mcpServers": {
            out["RegistryServerName"]: {
                "url": out["McpUrl"],
                "oauth": {"clientId": out["KiroClientId"], "redirectUri": "http://localhost:7778/oauth/callback"},
                "oauthScopes": ["openid", "email", "profile", scope],
            }
        }
    }
    # Registry-managed entry. URL comes from the registry (read-only); the oauth block is a
    # registry override so sign-in works even if Kiro ignores the oauth field in the registry JSON.
    kiro_registry = {
        "mcpServers": {
            out["RegistryServerName"]: {
                "type": "registry",
                "oauth": {"clientId": out["KiroClientId"], "redirectUri": "http://localhost:7778/oauth/callback"},
                "oauthScopes": ["openid", "email", "profile", scope],
            }
        }
    }
    (OUT / "kiro-mcp.json").write_text(json.dumps(kiro_direct, indent=2, ensure_ascii=False))
    (OUT / "kiro-mcp-registry.json").write_text(json.dumps(kiro_registry, indent=2, ensure_ascii=False))

    (OUT / "quick-connector.md").write_text(f"""# AWS Quick MCP 连接器参数

Quick 控制台 → Customize → Connectors → Create → Cloud connector → Model Context Protocol (MCP)

| 字段 | 值 |
|---|---|
| Name | WhaleTV 电商数据库 |
| MCP server endpoint | `{out['McpUrl']}` |
| Connection type | Public network |
| Auth server connection type | Public network |
| 认证方式 | **User authentication (OAuth)** （不要选 Service authentication） |
| Client ID | `{out['QuickClientId']}` |
| Client Secret | `{quick_secret}` |
| Authorization URL | `{out['AuthorizeUrl']}` |
| Token URL | `{out['TokenUrl']}` |
| Redirect URL | `https://{REGION}.quicksight.aws.amazon.com/sn/oauthcallback` （已预先加入 Cognito 回调白名单） |

创建并发布后，把连接器 ID（URL 或详情页中的 UUID）共享给三个角色组：

    make share-quick CONNECTOR_ID=<action-connector-id>

此文件包含 client secret，已被 .gitignore 排除。
""", encoding="utf-8")

    if MODE == "identity-center":
        (OUT / "idc-saml-app.md").write_text(f"""# IAM Identity Center：创建指向 Cognito 的 SAML 应用（手工一次）

Identity Center 控制台 → Applications → Add application → **I have an application I want to set up** → SAML 2.0 → Next

| 字段 | 值 |
|---|---|
| Display name | {PREFIX}-cognito |
| Application ACS URL | `{out['SamlAcsUrl']}` |
| Application SAML audience | `{out['SamlAudience']}` |

提交后：

1. 在应用详情页 **Actions → Edit attribute mapping**，确认有一行：`Subject` → `${{user:subject}}`，格式 `persistent`（注意是 `subject`，不是 `subjectId`），并添加 `email` → `${{user:email}}`，格式 `unspecified`。保存。
2. 复制应用 ARN：应用详情页顶部 **Application ARN**，形如 `arn:aws:sso::{ACCOUNT}:application/ssoins-.../apl-...`。
3. 写入 `.env`（元数据 URL 可留空，`make deploy` 会根据应用 ARN 自动推导并校验）：

       IDC_SAML_APP_ARN=<application arn>
       IDC_SAML_METADATA_URL=
       IDC_DEMO_ASSIGNMENTS=lijing=mcp-admin,jing=mcp-sales-analyst,lijingfz=mcp-support

   如需手工填写元数据 URL：在应用详情页 **Actions → Edit configuration**（创建向导里是 *Configure application* 这一步），
   找到 **IAM Identity Center metadata** 区块，**IAM Identity Center SAML metadata file** 旁的 *Download* 链接右键"复制链接地址"，
   即 `https://portal.sso.{REGION}.amazonaws.com/saml/metadata/<base64>`。
4. 再次 `make deploy`。CDK 会把 SAML IdP 加到 Cognito 并把两个 App Client 切换为只允许 Identity Center 登录；postdeploy 会把 mcp-* 组分配到这个 SAML 应用并加入演示用户。

当前状态：federated = {out.get('Federated')}
""", encoding="utf-8")

    next_steps = [f"# 部署完成：下一步\n", f"- 账户 {ACCOUNT} / {REGION} / 模式 {MODE}",
                  f"- MCP URL: `{out['McpUrl']}`", f"- Kiro 注册表 URL: `{out['RegistryUrl']}`", ""]
    if demo_pw:
        next_steps += ["## 0. 验证 L1/L2（无需 Kiro/Quick，用 Cognito 本地测试用户）", "",
                       "    make test-aws", ""]
    if MODE == "cognito-local":
        next_steps += ["## 1. Kiro 接入", "",
                       "把 `outputs/kiro-mcp.json` 合并进 `~/.kiro/settings/mcp.json`，连接时浏览器登录 alice / bob / carol / dave。", ""]
    else:
        fed = out.get("Federated") == "true"
        if not fed:
            next_steps += ["## 1. 创建 Identity Center SAML 应用（必须，见 outputs/idc-saml-app.md），然后再次 `make deploy`", ""]
        else:
            next_steps += ["## 1. Kiro 接入", "",
                           "把 `outputs/kiro-mcp.json` 合并进 `~/.kiro/settings/mcp.json`；浏览器会跳到 Identity Center 登录。", ""]
    next_steps += ["## Kiro 企业注册表（L0）", "",
                   f"Kiro 控制台 → Settings → Shared settings → MCP Registry URL = `{out['RegistryUrl']}`", "",
                   "## Quick 连接器（L0 + 接入）", "",
                   "按 `outputs/quick-connector.md` 创建连接器，然后 `make share-quick CONNECTOR_ID=<id>`。", ""]
    (OUT / "NEXT-STEPS.md").write_text("\n".join(next_steps), encoding="utf-8")
    print(f"wrote {', '.join(p.name for p in OUT.glob('*.md'))}, kiro-mcp.json")


# ------------------------------------------------------------------ main

def default_run() -> None:
    out = outputs()
    demo_pw = ensure_demo_passwords(out) if os.environ.get("CREATE_DEMO_USERS", "true").lower() != "false" else None
    if MODE == "identity-center":
        store_id = os.environ["IDC_IDENTITY_STORE_ID"]
        group_ids = ensure_idc_groups(store_id)
        applied = apply_idc_assignments(store_id, group_ids)
        if applied:
            st = load_state(); st.setdefault("idc_memberships", []).extend(applied); save_state(st)
        assign_groups_to_saml_app(group_ids)
    write_docs(out, quick_client_secret(out), demo_pw)
    print("\n" + (OUT / "NEXT-STEPS.md").read_text(encoding="utf-8"))


def main(argv: list[str]) -> None:
    cmd = argv[0] if argv else "default"
    if cmd == "default":
        default_run()
    elif cmd == "share-quick":
        share_quick(argv[1])
    elif cmd == "idc-groups":
        store_id = os.environ["IDC_IDENTITY_STORE_ID"]
        gids = ensure_idc_groups(store_id)
        applied = apply_idc_assignments(store_id, gids)
        if applied:
            st = load_state(); st.setdefault("idc_memberships", []).extend(applied); save_state(st)
        assign_groups_to_saml_app(gids)
    elif cmd == "remove-demo-users":
        remove_demo_memberships(os.environ["IDC_IDENTITY_STORE_ID"])
    elif cmd == "delete-idc-groups":
        delete_idc_groups(os.environ["IDC_IDENTITY_STORE_ID"])
    elif cmd == "pre-destroy":
        revoke_quick_shares()
        if MODE == "identity-center" and os.environ.get("IDC_IDENTITY_STORE_ID"):
            remove_demo_memberships(os.environ["IDC_IDENTITY_STORE_ID"])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
