# 数据库 MCP 权限控制设计方案（AWS AgentCore）

> 状态：设计框架 v0.3，用于 Demo 系统。所有组件均使用 AWS 服务。
> v0.2 新增第 13 节：L0 可见性与分发控制（统一 MCP 管理平台）。
> v0.3 根据账户盘点修正：SAML 不传组改为 Pre Token Lambda 查 Identity Store；数据模型改为电商 12 表三角色（见 `IMPLEMENTATION-PLAN.md`）。

## 1. 目标与范围

**要保护的对象**：一个访问 Aurora MySQL 的 MCP Server，部署在 Amazon Bedrock AgentCore Runtime 上。

**调用方**：AWS Quick（Quick 作为 MCP Client）、Kiro CLI / Kiro IDE，以及其他标准 MCP Client。

**三层权限要求**

| 层 | 问题 | 判定依据 | 执行点 |
|---|---|---|---|
| L0 可见性 / 分发 | 谁能在目录里看到这个 MCP、能不能一键安装 | 用户所属 IAM Identity Center 组 / Kiro 配置档 | Kiro 企业 MCP 注册表 + Quick 连接器共享（见第 13 节） |
| L1 连接权限 | 谁能连上这个 MCP、调用工具 | 用户是否属于允许的 Cognito 用户组 | AgentCore Runtime 内置 JWT Authorizer（请求到不了容器就被拒） |
| L2 数据权限 | 连上后能查哪些表、哪些列 | 用户所属组 → 角色 → 表/列白名单 | MCP Server 代码（SQL 解析校验）+ MySQL 列级 GRANT（兜底） |

**Demo 角色**

| 角色 | Cognito 组 | 数据范围 |
|---|---|---|
| admin | `mcp-admin` | 所有表、所有列 |
| analyst | `mcp-analyst` | 指定表、指定列（不含 PII） |
| 无权限用户 | 不在以上组 | L1 直接拒绝，无法建立 MCP 连接 |

**不在范围内**：行级权限（可按同样思路加 WHERE 注入，本次不做）、写操作（Demo 只允许 SELECT）。

---

## 2. 总体架构

```
 ┌─────────────┐      ┌─────────────┐
 │  AWS Quick  │      │ Kiro CLI/IDE│      其他 MCP Client
 │ (MCP Client)│      │ (MCP Client)│
 └──────┬──────┘      └──────┬──────┘
        │ ① OAuth 2.0 授权码 + PKCE 登录，拿到用户 access token (JWT)
        ▼                    ▼
 ┌─────────────────────────────────────────────┐
 │  Amazon Cognito User Pool                   │
 │  - 用户 / 组 (mcp-admin, mcp-analyst)        │ ◀── 可选：SAML 联邦到 IAM Identity Center
 │  - App Client: quick(机密) / kiro(公开+PKCE) │
 │  - Resource Server scope: whaletv-mcp/query  │
 └─────────────────────────────────────────────┘
        │ ② Authorization: Bearer <JWT>
        ▼
 ┌─────────────────────────────────────────────┐
 │  AgentCore Runtime  (MCP 协议, /mcp, :8000)  │
 │  Inbound JWT Authorizer  ← L1 在这里执行     │
 │   - discoveryUrl = Cognito OIDC             │
 │   - allowedClients = [quick, kiro]          │
 │   - allowedScopes  = [whaletv-mcp/query]    │
 │   - customClaims: cognito:groups            │
 │        CONTAINS_ANY [mcp-admin, mcp-analyst]│
 └──────────────────┬──────────────────────────┘
                    │ ③ 校验通过，请求转发到容器（带原 JWT）
                    ▼
 ┌─────────────────────────────────────────────┐
 │  MCP Server 容器 (Python / FastMCP)          │
 │  ④ 解析 JWT claims → 角色                    │
 │  ⑤ 加载角色策略 (SSM Parameter Store)        │  ← L2 第一道：应用层
 │  ⑥ sqlglot 解析 SQL，校验表/列白名单          │
 │  ⑦ 按角色取对应 DB 账号 (Secrets Manager)     │
 └──────────────────┬──────────────────────────┘
                    │ ⑧ VPC 私网 3306
                    ▼
 ┌─────────────────────────────────────────────┐
 │  Aurora MySQL (Serverless v2, 私有子网)      │
 │  DB 用户 mcp_admin / mcp_analyst             │  ← L2 第二道：数据库层
 │  列级 GRANT SELECT (col1, col2) ON tbl       │
 └─────────────────────────────────────────────┘

 旁路：CloudWatch Logs / AgentCore Observability 记录 sub, username, role, tool, SQL, allow/deny
```

**设计原则**

1. 身份只认 JWT。不管是 Quick 还是 Kiro，最终到达 MCP 的都是同一个 Cognito 签发的用户 access token，MCP Server 不区分客户端类型。
2. L1 在 AgentCore 托管层做，不写代码。不合规的用户连 `tools/list` 都调不到。
3. L2 双重执行。应用层负责"友好拒绝 + 隐藏不可见的表和列"，数据库层负责"即使应用层被绕过也拿不到数据"。

---

## 3. 身份与 L1 连接权限

### 3.1 身份源

**主身份源：Amazon Cognito User Pool**（必需）

AgentCore 需要一个 OIDC Discovery URL 来验证 JWT，Cognito 直接提供：
`https://cognito-idp.<region>.amazonaws.com/<userPoolId>/.well-known/openid-configuration`

配置要点：

- 关闭自助注册，只允许管理员创建用户。用户池本身就是白名单。
- 组：`mcp-admin`、`mcp-analyst`。Cognito 会把组写入 access token 的 `cognito:groups` claim。
- User Pool Domain（托管登录页）：授权码流程和 `/oauth2/token` 端点都依赖它。
- Resource Server：标识符 `whaletv-mcp`，scope `query`，完整 scope 为 `whaletv-mcp/query`。
- 两个 App Client：

| App Client | 类型 | 用途 | 回调 URL |
|---|---|---|---|
| `kiro-client` | 公开客户端，无 secret，PKCE | Kiro CLI / IDE | `http://localhost:7778/oauth/callback` |
| `quick-client` | 机密客户端，有 secret | AWS Quick MCP Connector | Quick 控制台创建连接器时给出的回调 URL |

两个客户端都只开启 Authorization code grant，scope 勾选 `openid` + `whaletv-mcp/query`。

**可选：IAM Identity Center 作为上游 SSO**（阶段 2）

Quick 本身用 IAM Identity Center 管理用户登录。如果希望用户登录 Quick 后不再二次输密码，可以把 Identity Center 作为 SAML IdP 联邦进 Cognito：

- Identity Center 创建 customer-managed SAML 应用，指向 Cognito 的 SAML ACS。
- ~~Identity Center 把组成员关系作为 SAML 属性传出~~ **v0.3 修正**：Identity Center 的 SAML 属性映射只支持用户属性（email、name、department 等），不能传组。改为 Cognito Pre Token Generation (V2) Lambda 用联邦用户的 email 调用 Identity Store API（`GetUserId` → `ListGroupMembershipsForMember`）取组。
- Lambda 过滤出 `mcp-*` 前缀的组，通过 `groupOverrideDetails.groupsToOverride` 写入 `cognito:groups`，让下游逻辑完全不变。

Demo 第一阶段建议直接用 Cognito 本地用户，联邦作为演示扩展。

> v0.2 更新：引入 L0 后，Kiro 企业 MCP 注册表和 Quick 连接器共享都要求用户通过 IAM Identity Center 登录。因此 Identity Center 从"可选"变为"L0 必需"，Identity Center 组成为三层共用的组定义源，Cognito 通过 SAML 联邦接收这些组。详见 13.3。

### 3.2 L1 执行：AgentCore Inbound JWT Authorizer

> **v0.4 实施修正**：下文示例中的 `cognito:groups` 在实现中改为自定义 claim `mcp_groups`。原因：对从 IAM Identity Center
> 联邦进来的用户，Cognito 没有把 Pre Token Lambda 返回的 `groupOverrideDetails` 写进 access token（Lambda 返回 `['mcp-admin']`，
> 签发的令牌里没有 `cognito:groups`），而同一响应里的 `claimsToAddOrOverride` 生效了。因此 Pre Token Lambda 对所有用户
> （联邦用户取 Identity Store 组，本地用户取 Cognito 组）都写 `mcp_groups`，AgentCore `customClaims` 和 MCP Server 都读这个 claim。

在 AgentCore Runtime 上配置 `customJWTAuthorizer`：

```json
{
  "customJWTAuthorizer": {
    "discoveryUrl": "https://cognito-idp.<region>.amazonaws.com/<userPoolId>/.well-known/openid-configuration",
    "allowedClients": ["<kiro-client-id>", "<quick-client-id>"],
    "allowedScopes": ["whaletv-mcp/query"],
    "customClaims": [
      {
        "inboundTokenClaimName": "cognito:groups",
        "inboundTokenClaimValueType": "STRING_ARRAY",
        "authorizingClaimMatchValue": {
          "claimMatchOperator": "CONTAINS_ANY",
          "claimMatchValue": ["mcp-admin", "mcp-analyst"]
        }
      }
    ]
  }
}
```

效果：

- 签名、过期、issuer 校验：由 AgentCore 完成。
- 客户端白名单：只接受上面两个 App Client 签发的 token。
- scope 校验：token 必须带 `whaletv-mcp/query`，防止拿别的 Cognito 应用的 token 来访问。
- 组校验：用户不在 `mcp-admin` 或 `mcp-analyst` 组 → 401/403，请求不会到容器。这就是"第一层：某些人才能访问"。

AgentCore 还会对外发布 OAuth Protected Resource Metadata（RFC 9728）和 `WWW-Authenticate` 头，Quick 和 Kiro 据此自动发现 Cognito 的授权端点和所需 scope。

---

## 4. L2 数据权限（表 + 列）

### 4.1 策略模型

角色 → 表 → 列的白名单。Demo 用一份 JSON 策略，放在 **SSM Parameter Store**（`/whaletv/mcp/data-policy`），MCP Server 启动时加载并每 60s 刷新一次，演示时可以在控制台改策略即时生效。

```json
{
  "roles": {
    "admin": {
      "groups": ["mcp-admin"],
      "db_secret": "whaletv/mcp/db/admin",
      "tables": "*"
    },
    "analyst": {
      "groups": ["mcp-analyst"],
      "db_secret": "whaletv/mcp/db/analyst",
      "tables": {
        "programs":   "*",
        "watch_logs": ["log_id", "program_id", "watched_at", "duration_sec"]
      }
    }
  },
  "role_priority": ["admin", "analyst"]
}
```

规则：

- 用户同时在多个组时取 `role_priority` 中最靠前的角色。
- `"tables": "*"` 表示全部表全部列；表级 `"*"` 表示该表全部列。
- 未列出的表对该角色不存在（`list_tables` 不返回、查询时报"表不存在或无权限"）。

后续若规则变复杂，可迁移到 Amazon Verified Permissions（Cedar 策略），principal = 组，resource = 表/列。Demo 阶段 JSON 足够。

### 4.2 第一道：MCP Server 应用层校验

请求处理流程（每次 tool call）：

1. 从 HTTP 头读取 `Authorization: Bearer <JWT>`。AgentCore 已验签，服务端解码 claims 即可；为防御纵深可再用 Cognito JWKS 验一次签名（成本很低）。
2. 取 `cognito:groups`、`sub`、`username`，映射为角色。映射失败 → 返回 MCP error "no role assigned"。
3. 根据工具类型执行：
   - `list_tables`：只返回角色可见的表。
   - `describe_table(table)`：表不在白名单 → 拒绝；在白名单 → 只返回允许的列。
   - `run_query(sql)`：
     - 用 `sqlglot` 解析为 AST（dialect=mysql），解析失败 → 拒绝。
     - 只允许单条 `SELECT`；出现 INSERT/UPDATE/DELETE/DDL/多语句/`INTO OUTFILE` → 拒绝。
     - 提取所有引用的表（含子查询、JOIN、CTE）和列，逐一对照白名单。
     - `SELECT *` 对受限角色：改写为允许列的显式列表，或直接拒绝并提示可用列（Demo 建议改写，体验更好）。
     - 自动追加 `LIMIT`（如无则加 `LIMIT 200`），加 `max_execution_time` 防止长查询。
4. 按角色从 Secrets Manager 取对应 DB 账号，执行查询，返回结果。
5. 写审计日志：`{sub, username, role, tool, sql, decision, rows, latency}`。

### 4.3 第二道：MySQL 列级权限兜底

Aurora MySQL 原生支持列级 `GRANT`，为每个角色建一个 DB 用户：

```sql
-- admin：全库只读
CREATE USER 'mcp_admin'@'%' IDENTIFIED BY '<from Secrets Manager>';
GRANT SELECT ON whaletv_demo.* TO 'mcp_admin'@'%';

-- analyst：指定表 + 指定列
CREATE USER 'mcp_analyst'@'%' IDENTIFIED BY '<from Secrets Manager>';
GRANT SELECT ON whaletv_demo.programs TO 'mcp_analyst'@'%';
GRANT SELECT (log_id, program_id, watched_at, duration_sec)
      ON whaletv_demo.watch_logs TO 'mcp_analyst'@'%';
```

效果：

- analyst 的 `SHOW TABLES` 只能看到 `programs`、`watch_logs`。
- 查 `watch_logs.user_id` 会收到 MySQL 错误 1143（column access denied），即使应用层校验有 bug 也拿不到数据。
- 两个账号都没有写权限，MCP Server 从源头上不可能改数据。

MCP Server 的 Secrets Manager 中只放这两个账号。应用层策略 JSON 中的 `db_secret` 字段把角色和账号对应起来。两份配置（JSON 策略、MySQL GRANT）应保持一致，由 IaC 统一生成。

### 4.4 为什么不选其他方案

| 备选 | 没选的原因 |
|---|---|
| 只靠 MySQL GRANT | 错误信息不友好，`list_tables` 仍需应用层过滤，LLM 会反复试错 |
| 只靠应用层 SQL 解析 | 解析器有被绕过的历史风险，缺少硬保证 |
| 每个角色建 VIEW | 与列级 GRANT 效果相同但多一层对象维护；需要更复杂的行级逻辑时再考虑 |
| AgentCore Gateway Policy Engine (Cedar) | 粒度是工具级，不是 SQL 列级；可作为补充控制"谁能调哪个工具"，本次不引入 |
| 每用户一个 DB 账号 | 用户多时不可维护；按角色分账号已满足需求 |

---

## 5. MCP Server 设计

### 5.1 工具列表

| 工具 | 参数 | 说明 |
|---|---|---|
| `list_tables` | 无 | 返回当前角色可见的表及说明 |
| `describe_table` | `table` | 返回当前角色可见的列、类型、注释 |
| `run_query` | `sql` | 只读 SQL，经 L2 校验后执行，返回最多 200 行 |
| `whoami` | 无 | 返回当前用户、角色、可访问范围，便于演示 |

### 5.2 运行契约（AgentCore MCP 协议要求）

- 传输：Streamable HTTP，无状态（`stateless_http=True`）。
- 监听：`0.0.0.0:8000`，路径 `/mcp`。
- 工具 inputSchema 需符合 JSON Schema Draft 7（Quick 在发布连接器时会校验）。
- 容器内通过 `Authorization` 头读取用户 JWT。**v0.3 更新**：CloudFormation `AWS::BedrockAgentCore::Runtime` 提供 `RequestHeaderConfiguration.RequestHeaderAllowlist`，把 `Authorization` 加入白名单即可转发到容器；部署后以实测为准。

### 5.3 代码骨架（Python）

```
mcp_server/
├── server.py          # FastMCP 入口，注册 4 个工具
├── auth.py            # 解析 JWT claims → 角色
├── policy.py          # 加载 SSM 策略，提供 can_access(role, table, cols)
├── sql_guard.py       # sqlglot 解析、校验、改写 SELECT *、追加 LIMIT
├── db.py              # 按角色取 Secrets Manager 凭据，PyMySQL 连接池
├── audit.py           # 结构化日志
└── requirements.txt   # mcp, sqlglot, pymysql, pyjwt[crypto]
```

关键点：

- `server.py` 中通过 `Context.request_context.request.headers` 取 `Authorization`。
- `db.py` 对每个角色维护独立连接池，不共用连接，避免角色串用。
- `requirements.txt` 不放 boto3（运行时已内置），避免直接代码部署包超限。

---

## 6. 客户端接入

### 6.1 Kiro CLI / IDE

`~/.kiro/settings/mcp.json` 或工作区 `.kiro/settings/mcp.json`：

```json
{
  "mcpServers": {
    "whaletv-db": {
      "url": "https://bedrock-agentcore.<region>.amazonaws.com/runtimes/<url-encoded-runtime-arn>/invocations?qualifier=DEFAULT",
      "oauth": {
        "clientId": "<kiro-client-id>",
        "redirectUri": "http://localhost:7778/oauth/callback",
        "oauthScopes": ["openid", "whaletv-mcp/query"]
      }
    }
  }
}
```

流程：Kiro 首次连接收到 401 → 读取 AgentCore 的资源元数据 → 发现 Cognito 授权端点 → 打开浏览器登录 → 回调到本地 7778 端口 → 拿到 token 后自动带上。Cognito 不支持动态客户端注册，所以必须预配置 `clientId`。

### 6.2 AWS Quick

在 Quick 控制台：Customize → Connectors → Create → Cloud connector → Model Context Protocol (MCP)。

| 字段 | 值 |
|---|---|
| MCP server endpoint | 同上 AgentCore Runtime URL |
| Connection type | Public network |
| 认证方式 | **User authentication (OAuth)**（必须选这个） |
| Client ID / Client Secret | `quick-client` 的 ID 和 secret |
| Authorization URL | `https://<domain>.auth.<region>.amazoncognito.com/oauth2/authorize` |
| Token URL | `https://<domain>.auth.<region>.amazoncognito.com/oauth2/token` |
| Redirect URL | Quick 页面给出的回调地址，需加入 Cognito `quick-client` 的允许回调列表 |

**注意**：不要选 "Service authentication"。那是 client_credentials 流程，所有 Quick 用户都会以同一个服务身份访问，token 里没有用户和组信息，L2 无法区分 admin 和 analyst。

Quick 会按 RFC 8707 发送 `resource` 参数并使用 PKCE。Quick 从资源元数据读取 scope，AgentCore 的 `allowedScopes` 需要配置为 `whaletv-mcp/query` 以便正确发布。

---

## 7. 技术栈与 AWS 服务清单

| 层 | 选择 | 说明 |
|---|---|---|
| 身份 | Amazon Cognito User Pool | OIDC 签发方、用户组、托管登录页 |
| 上游 SSO（可选） | IAM Identity Center | 通过 SAML 联邦进 Cognito |
| MCP 托管 | Amazon Bedrock AgentCore Runtime | MCP 协议、内置 JWT Authorizer、VPC 模式 |
| MCP 实现 | Python 3.12 + `mcp` SDK (FastMCP) | Streamable HTTP |
| SQL 校验 | `sqlglot` | MySQL dialect 解析 |
| 数据库 | Aurora MySQL Serverless v2 | 私有子网，最小 0.5 ACU，Demo 成本低 |
| DB 驱动 | PyMySQL | 简单可靠 |
| 凭据 | AWS Secrets Manager | 两个角色 DB 账号 |
| 策略 | SSM Parameter Store | 角色 → 表/列 JSON |
| 网络 | VPC + 安全组 | Runtime 以 VPC 模式访问 Aurora 3306 |
| 日志/审计 | CloudWatch Logs + AgentCore Observability | 结构化审计日志 |
| 部署 | `bedrock-agentcore-starter-toolkit` CLI + AWS CDK (Python) | CDK 建 VPC/Aurora/Cognito/Secrets/SSM/IAM；toolkit 部署 MCP |

AgentCore 执行角色最小权限：`secretsmanager:GetSecretValue`（限两个 secret ARN）、`ssm:GetParameter`（限策略参数）、CloudWatch Logs 写入、VPC ENI 相关权限。

---

## 8. Demo 数据与演示脚本

> **v0.3 更新**：本节的 WhaleTV 四表模型与两角色方案已被 `IMPLEMENTATION-PLAN.md` 第 4 节的电商 12 表、三角色（admin / sales_analyst / support）模型取代。数据库列定义、权限矩阵、演示问题以实施计划和 `db/DATABASE-DESIGN.md` 为准。下文保留作为方案演进记录。

### 8.1 演示数据库 `whaletv_demo`（已被替代）

| 表 | 列 | 说明 |
|---|---|---|
| `users` | user_id, email, phone, vip_level, region, created_at | 含 PII，仅 admin |
| `programs` | program_id, title, category, duration_min, release_year | 节目，所有角色 |
| `watch_logs` | log_id, user_id, program_id, watched_at, duration_sec, device | analyst 看不到 `user_id`、`device` |
| `subscriptions` | sub_id, user_id, plan, start_date, end_date, price | 仅 admin |

数据量：users 200 行、programs 50 行、watch_logs 5000 行、subscriptions 300 行，用脚本生成。

### 8.2 演示用户

| 用户 | 组 | 预期 |
|---|---|---|
| alice | mcp-admin | 连接成功；`list_tables` 返回 4 张表；可查 `users.email` |
| bob | mcp-analyst | 连接成功；`list_tables` 只返回 2 张表；查 `watch_logs.user_id` 被拒；`SELECT * FROM watch_logs` 被改写为 4 列 |
| carol | 无组 | Kiro / Quick 登录成功后，MCP 连接返回 401/403，`tools/list` 都拿不到 |

### 8.3 演示顺序

1. 用 carol 登录 Kiro → 展示 L1 拒绝（AgentCore 层）。
2. 用 bob 登录 Kiro → `whoami` 显示 analyst 范围 → 问"哪个节目观看时长最高" 成功 → 问"看得最多的用户是谁" 被拒（需要 `user_id`）。
3. 用 alice 登录 Quick → 同一问题成功，并能关联 `users` 表。
4. 在 SSM 控制台把 analyst 的 `watch_logs` 加上 `device` 列 → bob 60s 后可查 `device`，但 MySQL GRANT 未改 → 返回 1143 错误，演示两道防线独立生效。再同步 GRANT 后成功。

---

## 9. 安全要点与审计

- 所有 token 都是短期 access token（Cognito 默认 1 小时），刷新由客户端处理。
- MCP Server 不保存任何用户凭据，只在请求期间持有 JWT。
- DB 账号只读、按角色隔离，密码只存在 Secrets Manager，启用自动轮换（Demo 可关）。
- Aurora 不开公网访问；Runtime 通过 VPC 模式访问，安全组只放行 Runtime SG → Aurora 3306。
- 审计日志字段：`sub`、`username`、`client_id`（区分 Quick / Kiro）、`role`、`tool`、`sql`、`decision`、`denied_reason`、`row_count`、`latency_ms`。
- Cognito 用户/组变更有 CloudTrail 记录，可回答"谁什么时候被加入 admin 组"。

---

## 10. 待验证项

实施第一周需要确认的点，任何一项不成立都有备选：

| 项 | 验证方式 | 备选 |
|---|---|---|
| AgentCore Runtime 是否把 `Authorization` 头原样转发到容器 | 部署最小 MCP 打印 headers | **v0.3**：CloudFormation 已有 `RequestHeaderAllowlist` 属性，风险降为低；若实测仍不通，改为 Runtime 前置 AgentCore Gateway |
| Cognito 是否忽略 Quick 发送的 `resource` 参数（RFC 8707） | 用 Quick 实际创建连接器 | 若报错，在 Cognito 前加一个轻量授权代理，或改用 Identity Center 直接作为 OIDC 发行方 |
| Quick 从资源元数据读到的 scope 是否与 Cognito 的 `whaletv-mcp/query` 匹配 | 观察 Quick 发起的 authorize 请求 | 使用 AgentCore 的 `advertisedScopeMapping` 做映射 |
| Kiro 对 Cognito 授权码 + PKCE 流程的兼容性 | 用 kiro-client 实际登录 | Kiro 文档明确支持 Cognito 预注册 client，风险低 |
| `sqlglot` 对 MySQL 复杂查询（CTE、窗口函数）的列提取准确度 | 单元测试 20 条典型 SQL | 遇到无法确定的列引用一律拒绝（fail closed） |

---

## 11. 实施步骤

| 阶段 | 内容 | 产出 |
|---|---|---|
| 1 基础设施 | CDK：VPC、Aurora MySQL Serverless v2、Secrets、SSM 策略、Cognito（用户池、组、域、Resource Server、两个 App Client）、IAM 执行角色 | 一条 `cdk deploy` 可重建 |
| 2 数据 | 建库建表、生成演示数据、创建两个 DB 用户并 GRANT | `init_db.sql` + `seed.py` |
| 3 MCP Server | 四个工具、L2 校验、审计日志、单元测试 | 本地可用 `mcp inspector` 验证 |
| 4 部署 | `agentcore configure --protocol MCP` + JWT authorizer 配置，`agentcore launch`（VPC 模式） | Runtime URL |
| 5 客户端 | Kiro mcp.json；Quick MCP Connector | 三个用户的端到端演示 |
| 6 可选扩展 | IAM Identity Center SAML 联邦；Verified Permissions 替换 JSON 策略 | 按需 |

---

## 12. 参考资料

- AgentCore Inbound JWT Authorizer：https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/inbound-jwt-authorizer.html
- `CustomJWTAuthorizerConfiguration` API（allowedScopes / customClaims / advertisedScopeMapping）：https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_CustomJWTAuthorizerConfiguration.html
- AgentCore Runtime VPC 连接：https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html
- AWS Quick MCP 集成（用户认证 / 服务认证 / 回调 URL）：https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html
- AWS Quick 连接 AgentCore Runtime 自定义 MCP 示例：https://aws-samples.github.io/sample-amazon-quick-suite-knowledge-hub/integration/mcp/custom-mcp-server-agentcore-runtime/
- Kiro 远程 MCP OAuth 配置（预注册 clientId、redirectUri）：https://kiro.dev/docs/mcp/configuration/
- AgentCore Gateway + MCP 客户端授权码流程参考：https://aws.amazon.com/blogs/machine-learning/building-a-secure-auth-code-flow-setup-using-agentcore-gateway-with-mcp-clients/

---

## 13. L0：统一 MCP 管理平台（可见性与分发控制）

### 13.1 目标与边界

L0 回答的问题是：**用户在自己的客户端里能不能看到、能不能安装某个 MCP**。它与 L1 的分工：

| | L0 可见性 | L1 连接 |
|---|---|---|
| 作用 | 不该看到的用户，在 Kiro 的 MCP 面板和 Quick 的连接器列表里根本看不到这个 MCP，也没有安装入口 | 不该访问的用户即使手工把 URL 写进配置，也连不上 |
| 性质 | 体验与治理层，减少暴露面 | 硬保证 |
| 执行方 | Kiro 企业 MCP 注册表、Quick 连接器权限 | AgentCore JWT Authorizer |

两者缺一不可：只有 L0 没有 L1，用户绕过客户端就能访问；只有 L1 没有 L0，所有人都能看到并尝试连接，体验差且暴露了端点。

**不自建客户端侧能力**。Kiro 和 Quick 都已自带"管理员控制哪些 MCP 对哪些人可用"的功能，平台只做一件事：维护一份统一的 MCP 目录，把它翻译成 Kiro 和 Quick 各自需要的配置，并同步到 L1 的 AgentCore 授权配置。

### 13.2 Kiro 与 Quick 的原生能力

**Kiro：企业 MCP 注册表（MCP Registry）**

- 管理员在 Kiro 控制台（Settings → Shared settings）为一个 **Kiro 配置档（Profile）** 设置两项：MCP 总开关、MCP Registry URL。
- 注册表是一份 JSON 文件（MCP 官方 registry schema v0.1 的子集），通过 HTTPS 提供，S3 / CloudFront 即可。Kiro 启动时和每 24 小时拉取一次。
- 注册表生效后，它是唯一的服务器来源：
  - 用户的 MCP 面板只显示注册表中的服务器，选中即安装。
  - 用户自己在 `mcp.json` 里写的、名字不在注册表中的服务器会被**隐藏且不启动**（IDE 显示 "N servers hidden"）。
  - 注册表中移除某服务器后，下次同步时客户端会终止它并阻止重新添加。
- 注册表条目可以为远程服务器携带 OAuth 配置（Kiro CLI V3 直接使用），用户无需自己填 `clientId`。
- 配置档可以在**组织级**设置，并按**账户级**覆盖。例如组织默认用注册表 A，某个团队所在的 AWS 账户覆盖为注册表 B。
- 前提：Pro 版，用户通过 **IAM Identity Center**（或 API key）登录。Builder ID / 社交账号登录的用户不受治理，Kiro Web 会话也不应用 MCP 共享设置。

**Quick：连接器权限（Connector Permissions）与自定义权限档**

- MCP 连接器由管理员创建一次；通过 **Share** 把连接器授予特定**用户或 Identity Center 组**。未被授予的用户在 Connectors 列表和聊天的可用动作里都看不到它。
- 对应 API：`quicksight update-action-connector-permissions`，可脚本化按组授予 / 撤销。
- 通过 **自定义权限档（Custom permissions profile）** 限制普通用户创建连接器的能力。否则用户可以自己新建一个指向同一 URL 的 MCP 连接器（会被 L1 拦住，但仍是多余的暴露面）。

**两者的可见性粒度不同，需要明确**

| 客户端 | 原生粒度 | 含义 |
|---|---|---|
| Quick | 用户 / 组 | 可以做到"同一账户下 alice 看到、carol 看不到" |
| Kiro | Kiro 配置档（组织 / AWS 账户） | 同一配置档下的用户看到同一份注册表。要做到"carol 看不到"，carol 必须属于使用另一份注册表的配置档 |

Kiro 的注册表 URL 是客户端匿名拉取的，不带用户身份，所以无法按用户动态返回不同内容。实际落地时，Kiro 侧的"特定用户"= "特定团队（AWS 账户）"。Demo 中用两个账户体现这一点，见 13.6。

### 13.3 身份对齐：IAM Identity Center 成为组的唯一来源

Kiro 治理和 Quick 共享都基于 IAM Identity Center 的用户和组，而 L1 / L2 基于 Cognito 的 `cognito:groups`。为了三层使用同一套组定义，调整身份架构：

```
 IAM Identity Center（组的唯一来源）
   组：mcp-admin, mcp-analyst
   ├─▶ Kiro：用户通过 Identity Center 登录 Kiro；账户分配决定 Kiro 配置档，配置档决定注册表
   ├─▶ Quick：Quick 账户与 Identity Center 集成，连接器按 Identity Center 组共享
   └─▶ Cognito User Pool（SAML 联邦）
         SAML 断言只带 email（Identity Center 不支持传组）
         Pre Token Generation (V2) Lambda → 按 email 查 Identity Store API 取组 → 写入 cognito:groups
         └─▶ AgentCore JWT Authorizer（L1）/ MCP Server 角色映射（L2）
```

效果：在 Identity Center 把 carol 加入 `mcp-analyst` 组，三层同时生效：Quick 里看到连接器、Cognito token 里带上组、AgentCore 放行、MCP Server 按 analyst 策略过滤数据。Kiro 侧还需要 carol 所在账户的配置档包含该 MCP，见 13.5 的同步逻辑。

第 3.1 节中的"可选：IAM Identity Center 联邦"因此升级为必需项。Cognito 本地用户仅保留给联邦不可用时的应急排障。

### 13.4 平台架构

平台 = 一份目录 + 一个同步器 + 三个下游。

```
 ┌──────────────────────────────────────────────┐
 │  MCP 目录（唯一事实来源）                       │
 │  catalog/mcp-catalog.yaml，Git 管理，PR 审批   │
 │  每个 MCP：name, url, oauth, owner,            │
 │           allowed_groups, kiro_profiles        │
 └──────────────────┬───────────────────────────┘
                    │ push 触发 CodePipeline / CodeBuild
                    ▼
 ┌──────────────────────────────────────────────┐
 │  同步器 sync.py（CodeBuild 内运行）             │
 └───┬──────────────────┬─────────────────┬─────┘
     │                  │                 │
     ▼                  ▼                 ▼
 Kiro 注册表         Quick 权限        AgentCore 授权（L1）
 按 kiro_profile     update-action-   update-agent-runtime
 生成 N 份 JSON      connector-       customClaims.claimMatchValue
 → S3 → CloudFront   permissions      = allowed_groups
 （HTTPS）           按组授予/撤销
                                       （可选）SSM 数据策略（L2）
```

**目录文件示例**

```yaml
mcps:
  - name: whaletv-db
    title: WhaleTV 数据库查询
    description: 只读查询 WhaleTV 演示库，按角色限制表和列
    version: 1.0.0
    owner: data-platform@example.com
    runtime:
      type: agentcore-runtime
      arn: arn:aws:bedrock-agentcore:<region>:<acct>:runtime/whaletv_db-xxxx
      url: https://bedrock-agentcore.<region>.amazonaws.com/runtimes/<encoded-arn>/invocations?qualifier=DEFAULT
    oauth:
      kiro_client_id: <kiro-client-id>
      quick_client_id: <quick-client-id>
      scopes: [openid, whaletv-mcp/query]
    access:
      allowed_groups: [mcp-admin, mcp-analyst]      # 驱动 L1 customClaims 与 Quick 共享
      kiro_profiles: [data-team-account]            # 驱动哪些 Kiro 注册表包含此条目
    quick:
      connector_id: <action-connector-id>           # 首次由管理员在 Quick 控制台创建后回填
```

**同步器职责**

1. 校验目录（schema、组是否存在于 Identity Center、URL 可达）。
2. 为每个 `kiro_profile` 生成注册表 JSON：包含所有 `kiro_profiles` 含该配置档的 MCP，写入 `s3://<bucket>/registry/<profile>.json`，经 CloudFront 以 HTTPS 发布。CloudFront 默认域名自带受信 CA 证书，满足 Kiro 对证书的要求。
3. 对每个 MCP 调用 `update-action-connector-permissions`：对 `allowed_groups` 授予，对上次状态中有、本次没有的组撤销。上次状态存 DynamoDB 表 `mcp-catalog-state`。
4. 对每个 MCP 调用 `update-agent-runtime`，把 `customClaims` 的组列表更新为 `allowed_groups`，保证 L0 与 L1 永远一致。
5. 输出变更报告到 SNS，通知 owner。

平台本身不提供 Web 界面。"管理平台"的操作入口是 Git PR + Kiro 控制台（设置注册表 URL，只做一次）+ Quick 控制台（首次创建连接器）。这符合"利用 Kiro 自带能力、不完全自建"的要求；若后续需要界面，可以在目录之上加一个只读的 Amplify 页面展示目录和同步状态，不改变架构。

### 13.5 Kiro 配置档与注册表的映射

> **v0.3 说明**：当前演示账户只有一个 Kiro 配置档（`QDefaultProfile`），所有 Kiro 用户看到同一份注册表。下表的"账户级覆盖"方案需要第二个 AWS 账户，本 Demo 不实施；Kiro 侧 L0 演示为"只能从注册表安装、手写 URL 被隐藏、无权限用户被 L1 拒绝"。

| Kiro 配置档 | 作用范围 | 注册表 URL | 包含的 MCP |
|---|---|---|---|
| 组织级默认 | 所有账户 | `https://<cf-domain>/registry/org-default.json` | 通用 MCP（如 AWS 文档），**不含** whaletv-db |
| `data-team-account` 账户级覆盖 | 数据团队账户 | `https://<cf-domain>/registry/data-team-account.json` | 通用 MCP + whaletv-db |

用户看到哪份注册表取决于其 Identity Center 账户分配。alice、bob 被分配到数据团队账户；carol 只在普通账户，因此 Kiro 的 MCP 面板里没有 whaletv-db。

注册表条目示例（`data-team-account.json` 片段）：

```json
{
  "servers": [
    {
      "server": {
        "name": "whaletv-db",
        "title": "WhaleTV 数据库查询",
        "description": "只读查询 WhaleTV 演示库，按角色限制表和列",
        "version": "1.0.0",
        "remotes": [
          {
            "type": "streamable-http",
            "url": "https://bedrock-agentcore.<region>.amazonaws.com/runtimes/<encoded-arn>/invocations?qualifier=DEFAULT"
          }
        ]
      }
    }
  ]
}
```

用户在 Kiro 面板选中后，本地 `mcp.json` 只需要一条 `{"type": "registry"}` 声明，URL 等参数来自注册表且只读；OAuth 配置优先由注册表条目提供，若注册表格式暂不支持，用户用注册表覆盖机制在本地补 `oauth.clientId`（见待验证项）。

### 13.6 Demo 演示脚本（L0 部分）

在第 8 节的基础上增加：

| 步骤 | 操作 | 预期 |
|---|---|---|
| 0a | carol 用 Identity Center 登录 Kiro（普通账户） | MCP 面板看不到 whaletv-db |
| 0b | carol 手工在 `mcp.json` 写入 whaletv-db 的 URL | 面板显示 "1 server hidden"，服务器不启动 |
| 0c | carol 改用 Builder ID 登录 Kiro（脱离治理）再手工添加 | L0 失效，但 L1 拒绝：401/403，`tools/list` 失败。演示"L0 是体验层，L1 是硬保证" |
| 0d | carol 登录 Quick | Connectors 列表和聊天动作里没有 WhaleTV 连接器；自定义权限档禁止其新建连接器 |
| 0e | 管理员提 PR 把 `mcp-analyst` 组保留、把 carol 加入 Identity Center 的 `mcp-analyst` 组，并将 carol 分配到数据团队账户 | 同步后：Quick 立即可见；Kiro 下次拉取注册表（可重启客户端触发）后可见；Cognito token 带组，L1 放行；L2 按 analyst 过滤 |
| 0f | 管理员在目录里把 whaletv-db 的 `allowed_groups` 改为仅 `mcp-admin` | 同步器同时撤销 Quick 共享、更新 AgentCore customClaims。bob（analyst）在 Quick 看不到连接器，Kiro 里仍可见（注册表按账户）但连接被 L1 拒绝 |

步骤 0f 直接演示了 13.2 中 Kiro 粒度为账户而非用户的限制，以及 L1 作为兜底的必要性。

### 13.7 AWS 服务增量清单

| 组件 | 服务 | 说明 |
|---|---|---|
| 目录存储 | CodeCommit 或 GitHub + CodeConnections | 目录 YAML，PR 审批即审计 |
| 同步执行 | CodePipeline + CodeBuild | push 触发 `sync.py` |
| 注册表托管 | S3 + CloudFront | HTTPS、受信证书、公网可达（或仅企业网络可达） |
| 状态与差分 | DynamoDB | 记录上次同步的组授予，用于撤销 |
| 通知 | SNS | 变更报告 |
| 身份 | IAM Identity Center | 用户、组、账户分配；Kiro 与 Quick 的登录源 |
| 身份桥接 | Cognito（SAML 联邦）+ Lambda Pre Token Generation V2 | 把 Identity Center 组写入 `cognito:groups` |
| Kiro 治理 | Kiro 控制台 Shared settings | 组织级 / 账户级配置档，MCP 开关与注册表 URL |
| Quick 治理 | Quick 自定义权限档 + 连接器权限 API | 限制创建连接器；按组共享 |

同步器的 IAM 权限：`s3:PutObject`（注册表前缀）、`cloudfront:CreateInvalidation`、`quicksight:UpdateActionConnectorPermissions`、`quicksight:DescribeActionConnectorPermissions`、`bedrock-agentcore:UpdateAgentRuntime`、`identitystore:ListGroups`、`dynamodb:GetItem/PutItem`、`sns:Publish`。

### 13.8 L0 待验证项

| 项 | 验证方式 | 备选 |
|---|---|---|
| Kiro 注册表 JSON 中 OAuth 配置的确切字段格式（官方 schema 子集未列出 `oauth`，但注册表文档说明 CLI V3 使用注册表提供的 `oauth` / `oauthScopes`） | 在测试配置档上发布含 `oauth` 的注册表，用 Kiro CLI V3 连接 | 注册表只给 URL，用户用 `{"type":"registry","oauth":{"clientId":...}}` 覆盖；或由管理员通过 managed settings 预置 |
| Kiro 账户级配置档覆盖是否按预期让两个账户的用户看到不同注册表 | 两个测试账户、两个 Identity Center 用户 | 若只能组织级，则 Kiro 侧退化为"全员可见 + L1 拦截"，Quick 侧仍可按组隐藏 |
| Kiro "组织登录"（`identityProvider` + `oauth.mode: enterprise`）能否以 Cognito 作为 IdP，让用户对所有 MCP 只登录一次 | 配置 `identityProvider.issuer` 为 Cognito 用户池 issuer 测试 | 保持每个 MCP 单独浏览器登录（默认 browser 模式） |
| `update-action-connector-permissions` 对 Identity Center 组 ARN 的接受格式 | 用 `describe-action-connector-permissions` 读取控制台共享后的 Principal 格式 | 按用户逐个授予 |
| Quick 自定义权限档中"禁止创建连接器"的具体能力标识 | 控制台创建档位时查看 Connectors 分组下的能力名 | 不限制创建，依赖 L1 拦截 |
| Identity Center → Cognito SAML 联邦的组属性映射与 Pre Token Generation V2 写 `cognito:groups` | 联邦登录后解码 access token | 用 `custom:idc_groups` 作为 L1 `customClaims` 的 claim 名，MCP Server 也改读该 claim |

### 13.9 与前文方案的变更摘要

| 原设计 | v0.2 变更 |
|---|---|
| IAM Identity Center 为可选 SSO | 必需。Kiro 治理与 Quick 共享均依赖它；组定义以 Identity Center 为源 |
| 用户手工配置 Kiro `mcp.json` | 由企业注册表分发，用户只声明 `{"type":"registry"}` |
| 管理员手工在 Quick 创建并共享连接器 | 首次创建仍手工，共享范围由同步器按目录维护 |
| AgentCore `customClaims` 组列表手工维护 | 由同步器从目录生成，与 L0 一致 |
| 第 11 节实施步骤 | 新增阶段 7：目录仓库、同步器、两个 Kiro 配置档、Quick 权限档 |

### 13.10 参考资料（L0）

- Kiro 企业治理：MCP 开关与注册表 URL：https://kiro.dev/docs/enterprise/governance/mcp/
- Kiro MCP 注册表（用户侧行为、`{"type":"registry"}`、覆盖规则）：https://kiro.dev/docs/mcp/registry/
- Kiro 企业治理总览（组织级 / 账户级配置档）：https://kiro.dev/docs/enterprise/governance/
- Kiro 组织登录（`identityProvider`、`oauth.mode`）：https://kiro.dev/docs/mcp/configuration/
- AWS Quick 连接器共享（Share 菜单）：https://docs.aws.amazon.com/quick/latest/userguide/integration-workflows.html
- AWS Quick `UpdateActionConnectorPermissions` API：https://docs.aws.amazon.com/quicksight/latest/APIReference/API_UpdateActionConnectorPermissions.html
- AWS Quick 自定义权限档：https://docs.aws.amazon.com/quick/latest/userguide/custom-permissions-create.html
