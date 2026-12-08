# WhaleTV MCP 权限控制 Demo

把 `MCP-access-control-design.md` 落地：一个访问 Aurora MySQL 的 MCP Server，部署在 Amazon Bedrock AgentCore Runtime 上，
不同用户接入同一个端点，看到不同的表和列；可从 Kiro 和 AWS Quick 接入；一键部署、一键删除、可部署到任意 AWS 账户。

| 层 | 控制什么 | 实现 |
|---|---|---|
| L0 可见性 | 谁能在 Kiro / Quick 里看到并安装这个 MCP | Kiro 企业 MCP 注册表（S3 + CloudFront 托管）+ Quick 连接器按组共享 |
| L1 连接 | 谁能连上 MCP | AgentCore Runtime JWT Authorizer：Cognito 签发、允许的客户端、scope、`mcp_groups` 含 `mcp-*` |
| L2 数据 | 连上后能查哪些表、哪些列 | MCP Server 用 sqlglot 解析 SQL 对照角色策略；每个角色独立 MySQL 用户 + 列级 GRANT 兜底 |

三个数据角色：`admin`（全部）、`sales_analyst`（无 PII / 成本 / 员工）、`support`（有客户联系方式和物流，无金额明细 / 支付）。
详见 `db/DATABASE-DESIGN.md`。

给客户讲解用的完整原理与流程：**`docs/SOLUTION-WALKTHROUGH.md`**。
可直接打开演示的单文件网页（含动画，离线可用）：**`docs/solution-showcase.html`**，由 `python docs/showcase/build.py` 生成。

## 快速开始

前置：AWS 凭证（管理员权限）、Docker、Node 18+（`npm i -g aws-cdk`）、Python 3.12+、`uv`（可选）。

```bash
cp .env.example .env            # 默认 IDENTITY_MODE=cognito-local，任意账户可部署
make deploy                     # 约 25 分钟：VPC、Aurora + 数据、Cognito、ECR 镜像、AgentCore Runtime、注册表
cat outputs/NEXT-STEPS.md       # 下一步与所有待填参数
make test-aws                   # 用 Cognito 测试用户 alice/bob/carol/dave 验证 L1/L2
make destroy                    # 删除全部资源
```

### 两种身份模式

| `IDENTITY_MODE` | 用户来自 | 手工步骤 | 适用 |
|---|---|---|---|
| `cognito-local` | Cognito 本地用户 alice / bob / carol / dave | 仅 Quick 连接器创建 | 任何账户 |
| `identity-center` | IAM Identity Center（SAML 联邦到 Cognito） | Identity Center SAML 应用、Kiro 注册表 URL、Quick 连接器 | 拥有 Identity Center、Kiro、Quick 订阅的账户 |

identity-center 模式分两次部署：第一次产出 `outputs/idc-saml-app.md` 里的 ACS URL / Audience，在 Identity Center 控制台创建 SAML 应用后把元数据 URL 和应用 ARN 填回 `.env`，第二次部署启用联邦并分配组。

## 客户端接入

**Kiro**：把 `outputs/kiro-mcp.json` 合并进 `~/.kiro/settings/mcp.json`。首次连接弹出浏览器登录 Cognito（identity-center 模式下跳到 Identity Center）。
管理员在 Kiro 控制台 Settings → Shared settings → MCP Registry URL 填入 `outputs/deploy-outputs.json` 的 `RegistryUrl`，用户即可从 MCP 面板直接安装。

**AWS Quick**：按 `outputs/quick-connector.md` 在 Customize → Connectors 创建 MCP 连接器（认证选 User authentication），然后
`make share-quick CONNECTOR_ID=<id>` 把连接器共享给三个角色组。

## 目录

```
infra/          CDK（network / database / identity / mcp / registry 五个栈）
db/             roles.yaml（权限唯一来源）、schema.sql、generate_data.py、DATABASE-DESIGN.md
lambdas/        db_init（建表、灌数据、GRANT）、pre_token（Cognito 触发器：Identity Center / Cognito 组 → `mcp_groups` claim，补 scope）
mcp_server/     FastMCP 服务：whoami / list_tables / describe_table / run_query，sql_guard 单元测试
policy/         data-policy.json（由 roles.yaml 生成，部署时写入 SSM，可在线改）
scripts/        deploy.sh / destroy.sh / postdeploy.py / test_mcp.py / local_db.sh
docs/           演示脚本、手工步骤
outputs/        部署输出（含密钥，已 gitignore）
```

## 本地开发

```bash
make local-db        # Docker MySQL 8.4 + 同一套 schema / 数据 / GRANT
make local-server    # MCP Server，AUTH_MODE=insecure-local
make local-test      # 伪造各角色 token 跑端到端用例
make test            # sql_guard 单元测试
```

## 成本

us-east-1 持续运行约 $80–90 / 月（Aurora 0.5 ACU 约 $43，NAT 约 $32，其余不足 $10）。不演示时 `make destroy`，重建 25 分钟。
`NAT_GATEWAY=false` 可用 VPC 端点替代 NAT。
