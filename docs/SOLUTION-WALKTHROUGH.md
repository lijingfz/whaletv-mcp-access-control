# WhaleTV 数据库 MCP 权限控制：方案、原理与演示讲解

> 面向客户讲解用。内容基于 2026-12-07 在 us-east-1 的实际部署与测试结果。
> 文中 `<ACCOUNT_ID>`、`<USER_POOL_ID>` 等为占位符，实际值见部署机上的 `outputs/deploy-outputs.json`（含密钥的文件不对外分发）。

---

## 目录

1. [一句话说明与三层模型](#1-一句话说明与三层模型)
2. [整体架构与流程图](#2-整体架构与流程图)
3. [数据库：用户与权限](#3-数据库用户与权限)
4. [身份：Identity Center 应用与 SAML 的对应原理](#4-身份identity-center-应用与-saml-的对应原理)
5. [MCP 的工作原理与激活验证](#5-mcp-的工作原理与激活验证)
6. [L2 数据权限：两道防线](#6-l2-数据权限两道防线)
7. [L0 可见性：Kiro 注册表与 Quick 连接器](#7-l0-可见性kiro-注册表与-quick-连接器)
8. [从头到尾：完整实施流程](#8-从头到尾完整实施流程)
9. [演示脚本](#9-演示脚本)
10. [验证结果](#10-验证结果)
11. [实施中遇到的问题与经验](#11-实施中遇到的问题与经验)
12. [客户常见问题](#12-客户常见问题)
13. [附录：资源清单与常用命令](#13-附录资源清单与常用命令)

---

## 1. 一句话说明与三层模型

一个访问 Aurora MySQL 的 MCP Server 部署在 Amazon Bedrock AgentCore Runtime 上。不同的人通过 Kiro 或 AWS Quick 接入**同一个 MCP 端点**，系统按登录身份决定：能不能看到这个 MCP、能不能连上、连上后能查哪些表和哪些列。

| 层 | 回答的问题 | 由谁执行 | 性质 |
|---|---|---|---|
| **L0 可见性** | 谁能在客户端里看到并安装这个 MCP | Kiro 企业 MCP 注册表；Quick 连接器按组共享 | 治理与体验层，减少暴露面 |
| **L1 连接** | 谁能连上 MCP、调用工具 | Identity Center 应用分配 + AgentCore Runtime 的 JWT Authorizer | 硬保证：不合格的请求到不了容器 |
| **L2 数据** | 连上后能查哪些表、哪些列 | MCP Server 的 SQL 校验（应用层）+ MySQL 列级 GRANT（数据库层） | 两道独立防线 |

三层共用同一套组：`mcp-admin`、`mcp-sales-analyst`、`mcp-support`，定义在 IAM Identity Center 中。管理员只维护组成员关系，三层同时生效。

---

## 2. 整体架构与流程图

### 2.1 组件全景

```mermaid
flowchart TB
  subgraph CLIENT["客户端"]
    direction LR
    U["最终用户"]
    K["Kiro CLI / IDE<br/>MCP Client"]
    Q["AWS Quick<br/>MCP 连接器"]
  end

  REG["L0：CloudFront + S3<br/>Kiro 注册表 whaletv.json"]

  subgraph ID["身份与令牌"]
    direction LR
    COG["Amazon Cognito<br/>OAuth 授权服务器"]
    IDC["IAM Identity Center<br/>用户 / 组 / SAML IdP"]
    PT["Pre Token Lambda<br/>写入 mcp_groups"]
  end

  subgraph RT["Bedrock AgentCore Runtime"]
    direction LR
    AUTH["JWT Authorizer<br/>L1 连接控制"]
    MCP["MCP Server 容器<br/>L2 应用层 sql_guard"]
  end

  subgraph DATA["数据层：VPC 私有子网"]
    direction LR
    SSM["SSM 参数<br/>L2 策略 JSON"]
    SM["Secrets Manager<br/>3 个角色 DB 账号"]
    DB["Aurora MySQL<br/>L2 数据库层 列级 GRANT"]
  end

  U --> K
  U --> Q
  K -->|"① 拉取注册表"| REG
  K -->|"② OAuth 授权码 + PKCE"| COG
  Q -->|"② OAuth 授权码"| COG
  COG -->|"③ SAML 请求"| IDC
  IDC -->|"④ 签名断言"| COG
  COG -->|"⑤ 触发"| PT
  PT -->|"⑥ 按 email 查组"| IDC
  COG -->|"⑦ access token"| K
  K -->|"⑧ Bearer JWT"| AUTH
  Q -->|"⑧ Bearer JWT"| AUTH
  AUTH -->|"⑨ 校验通过后转发"| MCP
  MCP -->|"⑩ 读策略"| SSM
  MCP -->|"⑪ 取凭据"| SM
  MCP -->|"⑫ SQL 3306"| DB
```

管理面（一次性）：`make deploy` 用 CDK 创建图中除 Identity Center 外的全部资源；管理员在 Identity Center 控制台创建 SAML 应用和 mcp-* 组，在 Kiro 控制台设置注册表 URL 与席位。

### 2.2 一次请求的完整时序（以 Kiro 首次连接为例）

```mermaid
sequenceDiagram
  autonumber
  participant B as 浏览器
  participant K as Kiro CLI
  participant AC as AgentCore Runtime
  participant C as Cognito
  participant I as Identity Center
  participant L as Pre Token Lambda
  participant S as MCP Server
  participant D as Aurora MySQL

  K->>AC: POST /invocations initialize（不带令牌）
  AC-->>K: 401，WWW-Authenticate 携带 resource_metadata 与 scope
  K->>AC: GET /.well-known/oauth-protected-resource
  AC-->>K: authorization_servers = Cognito issuer
  K->>C: GET /.well-known/openid-configuration
  C-->>K: authorize、token、jwks 端点
  K->>B: 打开 /oauth2/authorize（client_id、PKCE、scope、resource）
  B->>C: GET /oauth2/authorize
  C-->>B: 302 跳转，携带 SAMLRequest
  B->>I: 输入用户名、密码
  I->>I: 检查用户是否被分配到该 SAML 应用
  I-->>B: 返回签名的 SAML 断言（NameID、email）
  B->>C: POST /saml2/idpresponse
  C->>C: 验签，校验 Audience 与有效期，建立 IdentityCenter_用户名
  C->>L: Pre Token Generation V2 事件
  L->>I: Identity Store 查询该 email 的组
  L-->>C: mcp_groups = [mcp-support]
  C-->>B: 302 到 localhost:7778/oauth/callback，携带 code
  B->>K: 授权码
  K->>C: POST /oauth2/token（code + code_verifier）
  C-->>K: access token 1 小时，refresh token 7 天
  K->>AC: POST /invocations tools/call（Bearer 令牌）
  AC->>AC: 校验签名、issuer、过期、client_id、scope、mcp_groups
  AC->>S: 转发请求与 Authorization 头
  S->>S: 再次验签，mcp_groups 映射为 support，sql_guard 校验
  S->>D: 以 mcp_support 身份执行 SELECT
  D-->>S: 返回行（GRANT 再次把关）
  S-->>K: JSON 结果与实际执行的 SQL
```

### 2.3 分层示意（纯文本版，便于投影）

```
用户 ──登录──▶ Kiro / Quick
                  │
  L0 可见性       │  Kiro 只显示注册表里的 MCP；Quick 只显示共享给本组的连接器
                  │
                  ▼  OAuth 授权码 + PKCE
             Cognito ──SAML──▶ Identity Center（应用分配：只有 mcp-* 组能登录）
                  │◀─断言──
                  │  Pre Token Lambda：查 Identity Store 组 → 令牌写入 mcp_groups
                  ▼  access token（JWT）
  L1 连接    AgentCore JWT Authorizer
                  │  签名 / issuer / 过期 / client_id / scope / mcp_groups 必须全部通过
                  ▼
  L2 数据    MCP Server：mcp_groups → 角色 → sql_guard（表、列、只读、LIMIT）
                  │  用该角色专属的 MySQL 账号连接
                  ▼
             Aurora MySQL：列级 GRANT 再拦一次（1142 表拒绝 / 1143 列拒绝）
```

---

## 3. 数据库：用户与权限

### 3.1 数据库概况

| 项 | 值 |
|---|---|
| 引擎 | Aurora MySQL 3.10.4（MySQL 8.0 兼容），Serverless v2，0.5–2 ACU |
| 网络 | 私有子网（AgentCore 支持的可用区 use1-az1 / use1-az2），无公网访问 |
| 安全组 | 只允许应用安全组（MCP Runtime、初始化 Lambda）访问 3306 |
| 加密 | 存储加密 |
| 库名 | `ecommerce_demo`，`utf8mb4` |
| 数据 | 12 张电商表，共 83,268 行，固定随机种子生成，每次部署完全一致 |

| 表 | 行数 | 说明 | 敏感列 |
|---|---|---|---|
| customers | 2,000 | 客户 | full_name、email、phone、birth_date |
| addresses | 3,417 | 收货地址 | recipient、phone、street |
| orders | 15,000 | 订单（2024-01 至 2025-12，6 月和 11 月为高峰） | 金额明细 |
| order_items | 25,117 | 订单明细 | — |
| payments | 14,411 | 支付 | transaction_ref |
| shipments | 12,376 | 物流 | — |
| reviews | 9,691 | 商品评价 | — |
| products | 500 | 商品 | cost_price |
| categories | 33 | 分类 | — |
| suppliers | 40 | 供应商 | contact_phone |
| product_suppliers | 623 | 供应关系 | purchase_price |
| employees | 60 | 员工 | email、salary |

### 3.2 数据库用户一览

数据库里共 4 个账号。最终用户**永远拿不到**数据库密码，MCP Server 根据用户角色代为选择账号。

| DB 账号 | 用途 | 凭据位置 | 谁会使用 | 权限 |
|---|---|---|---|---|
| `dbadmin` | 集群主账号 | Secrets Manager `whaletv-mcp/db/master` | 仅部署时的 `db_init` Lambda（建表、灌数据、建用户） | 全部权限；MCP Server 的执行角色**无权读取**此密钥 |
| `mcp_admin` | admin 角色 | `whaletv-mcp/db/admin` | MCP Server，当用户属于 `mcp-admin` | 全库 SELECT |
| `mcp_sales_analyst` | 销售分析角色 | `whaletv-mcp/db/sales-analyst` | MCP Server，当用户属于 `mcp-sales-analyst` | 8 张表，其中 3 张列级限制 |
| `mcp_support` | 客服角色 | `whaletv-mcp/db/support` | MCP Server，当用户属于 `mcp-support` | 7 张表，其中 3 张列级限制 |

三个角色账号都**只有 SELECT**，没有任何写权限；密码 32 位，由 Secrets Manager 生成，部署时注入 MySQL。

### 3.3 权限矩阵

| 表 | admin | sales_analyst | support |
|---|---|---|---|
| customers | 全部 10 列 | 仅 customer_id、gender、province、city、vip_level、created_at（**无 PII**） | 仅 customer_id、full_name、email、phone、vip_level（**有联系方式，无地域和生日**） |
| addresses | 全部 | — | 全部 |
| orders | 全部 | 全部 | 不含 total_amount、discount_amount、shipping_fee |
| order_items | 全部 | 全部 | 全部 |
| payments | 全部 | 不含 transaction_ref | — |
| shipments | 全部 | 全部 | 全部 |
| reviews | 全部 | 全部 | 全部 |
| products | 全部 | 不含 cost_price | 仅 product_id、sku、name、price、status |
| categories | 全部 | 全部 | — |
| suppliers | 全部 | — | — |
| product_suppliers | 全部 | — | — |
| employees | 全部 | — | — |
| **可见表数** | **12** | **8** | **7** |

### 3.4 实际执行的 GRANT 语句

```sql
-- admin：全库只读
GRANT SELECT ON ecommerce_demo.* TO 'mcp_admin'@'%';

-- sales_analyst：表级 + 列级
GRANT SELECT ON ecommerce_demo.categories  TO 'mcp_sales_analyst'@'%';
GRANT SELECT ON ecommerce_demo.orders      TO 'mcp_sales_analyst'@'%';
GRANT SELECT ON ecommerce_demo.order_items TO 'mcp_sales_analyst'@'%';
GRANT SELECT ON ecommerce_demo.shipments   TO 'mcp_sales_analyst'@'%';
GRANT SELECT ON ecommerce_demo.reviews     TO 'mcp_sales_analyst'@'%';
GRANT SELECT (product_id, sku, name, category_id, brand, price, stock_qty, status, created_at)
      ON ecommerce_demo.products  TO 'mcp_sales_analyst'@'%';
GRANT SELECT (payment_id, order_id, method, amount, status, paid_at)
      ON ecommerce_demo.payments  TO 'mcp_sales_analyst'@'%';
GRANT SELECT (customer_id, gender, province, city, vip_level, created_at)
      ON ecommerce_demo.customers TO 'mcp_sales_analyst'@'%';

-- support：表级 + 列级
GRANT SELECT (customer_id, full_name, email, phone, vip_level)
      ON ecommerce_demo.customers TO 'mcp_support'@'%';
GRANT SELECT ON ecommerce_demo.addresses   TO 'mcp_support'@'%';
GRANT SELECT (order_id, order_no, customer_id, address_id, status, channel, order_date, pay_amount)
      ON ecommerce_demo.orders    TO 'mcp_support'@'%';
GRANT SELECT ON ecommerce_demo.order_items TO 'mcp_support'@'%';
GRANT SELECT ON ecommerce_demo.shipments   TO 'mcp_support'@'%';
GRANT SELECT (product_id, sku, name, price, status)
      ON ecommerce_demo.products  TO 'mcp_support'@'%';
GRANT SELECT ON ecommerce_demo.reviews     TO 'mcp_support'@'%';
```

数据库层的效果（本地与云端都验证过）：

- `SHOW TABLES` 只列出有权限的表。
- 查询无权限的表返回 **1142**，查询无权限的列返回 **1143**。
- `UPDATE` / `DELETE` / `INSERT` 返回 1142。

### 3.5 从"人"到"数据库账号"的映射

```
Identity Center 用户 ──属于──▶ Identity Center 组 ──Pre Token Lambda──▶ 令牌 mcp_groups
       ──MCP Server 按优先级──▶ 角色 ──▶ Secrets Manager 密钥 ──▶ MySQL 账号
```

| 演示人员（Identity Center） | 组 | 令牌中的 mcp_groups | 角色 | MySQL 账号 |
|---|---|---|---|---|
| `lijing`（lijing@example.com） | mcp-admin | `["mcp-admin"]` | admin | mcp_admin |
| `jing`（jing@example.com） | mcp-sales-analyst | `["mcp-sales-analyst"]` | sales_analyst | mcp_sales_analyst |
| `lijingfz`（lijingfz@example.com） | mcp-support | `["mcp-support"]` | support | mcp_support |
| `jingamz` | 无 mcp-* 组 | — | 无 | 连不上（见 L1） |

一个人同时在多个组时，按 `admin > sales_analyst > support` 取最高者。

另有 4 个 Cognito 本地测试用户 `alice` / `bob` / `carol` / `dave`，分别对应 admin / sales_analyst / support / 无组，只用于自动化测试脚本，不能从浏览器登录页登录。

### 3.6 权限的唯一来源

`db/roles.yaml` 是权限的唯一定义。`db/render.py` 从它同时生成两份产物：

- `db/grants.sql`：部署时由初始化 Lambda 在 MySQL 中执行。
- `policy/data-policy.json`：部署时写入 SSM 参数 `/whaletv-mcp/data-policy`，MCP Server 每 60 秒读取一次。

两道防线因此不会出现定义不一致。

---

## 4. 身份：Identity Center 应用与 SAML 的对应原理

### 4.1 为什么中间要有 Cognito

AgentCore Runtime 的入站认证需要一个 **OAuth 2.0 / OIDC 授权服务器**签发的 JWT，并通过 Discovery URL 获取公钥。Identity Center 本身是 SAML 身份源，不能直接为我们自定义的 MCP 资源签发带 scope 的 OAuth 访问令牌。所以链路是：

```
Identity Center（身份源，SAML IdP） ──SAML──▶ Cognito（SAML SP + OAuth 授权服务器） ──JWT──▶ AgentCore
```

Cognito 在这里同时扮演两个角色：对 Identity Center 是 **SAML 服务提供方（SP）**，对 Kiro / Quick 是 **OAuth 授权服务器**。它还提供 PKCE、资源服务器 scope、Pre Token Lambda 等能力。

### 4.2 一个账号里的三个 Identity Center 应用

在 Identity Center 里，每个下游系统对应一个"应用"，**组分配决定谁能使用该系统**：

| Identity Center 应用 | 类型 | 控制什么 | 分配的组 |
|---|---|---|---|
| Kiro（`KiroCreditPool-…` / `QDefaultProfile`） | AWS 托管 | 谁能登录 Kiro、占用席位 | mcp-admin、mcp-sales-analyst、mcp-support |
| `lijing-quick` | AWS 托管（Quick） | 谁能登录 Quick | Quick-AdminPro / AuthorPro / ReaderPro |
| **`whaletv-mcp-cognito`** | **客户托管 SAML 2.0** | **谁能登录 MCP（经 Cognito）** | mcp-admin、mcp-sales-analyst、mcp-support |

本节讲的就是第三个应用与 Cognito 之间的 SAML 对应。

### 4.3 SAML 信任的建立：交换"元数据"

SAML 信任是双向的，两边各自登记对方的标识和地址：

| 方向 | 内容 | 在哪里配置 | 本次的值 |
|---|---|---|---|
| SP → IdP | **ACS URL**：IdP 把断言 POST 到哪里 | Identity Center 应用 → Application ACS URL | `https://whaletv-mcp-<ACCOUNT_ID>.auth.us-east-1.amazoncognito.com/saml2/idpresponse` |
| SP → IdP | **SAML Audience**（SP 的 entityID） | Identity Center 应用 → Application SAML audience | `urn:amazon:cognito:sp:<USER_POOL_ID>` |
| IdP → SP | **IdP 元数据 URL**：IdP entityID、SSO 端点、签名证书、NameID 格式 | Cognito 用户池 → SAML 身份提供方 `IdentityCenter` → MetadataURL（CDK 配置） | `https://portal.sso.us-east-1.amazonaws.com/saml/metadata/<base64>` |

IdP 元数据里实际包含（已读取验证）：

- entityID / SSO 端点：`https://portal.sso.us-east-1.amazonaws.com/saml/assertion/<base64>`
- X.509 签名证书
- NameID 格式：`urn:oasis:names:tc:SAML:2.0:nameid-format:persistent`

元数据 URL 中的 `<base64>` 是 `base64("<账户ID>_ins-<应用ID去掉 apl- 前缀>")`。部署脚本据此从应用 ARN 自动推导元数据 URL，并实际拉取一次确认有效。

### 4.4 属性映射：断言里放什么

Identity Center 应用 → Edit attribute mapping：

| 应用属性 | Identity Center 属性 | 格式 | 作用 |
|---|---|---|---|
| `Subject` | `${user:subject}` | persistent | 断言的 NameID，Cognito 用它标识联邦用户 |
| `email` | `${user:email}` | unspecified | Cognito 的必填属性；Pre Token Lambda 用它查组 |

Cognito 侧的属性映射为 `email ← email`。Cognito 收到断言后创建或更新联邦用户，用户名为 `<提供方名>_<NameID>`，本次为 `IdentityCenter_lijing`、`IdentityCenter_lijingfz`。

### 4.5 一次 SAML 登录如何"对上号"（SP 发起）

1. Kiro 打开 Cognito 的 `/oauth2/authorize`。`kiro-client` 只允许 `IdentityCenter` 这一个身份提供方，所以 Cognito 不显示自己的登录框，直接生成 SAML AuthnRequest 并跳转。实测解码后的请求：
   - `Issuer = urn:amazon:cognito:sp:<USER_POOL_ID>`：Identity Center 据此找到 Audience 相同的应用 `whaletv-mcp-cognito`
   - `AssertionConsumerServiceURL = …/saml2/idpresponse`：必须与应用配置的 ACS URL 一致
   - `Destination`：Identity Center 的 SSO 端点
2. Identity Center 让用户登录，然后检查该用户（或其所在组）**是否被分配到这个应用**。应用设置了"需要分配"，未分配的用户在这一步就被拒绝。
3. Identity Center 按属性映射生成断言（NameID + email），用自己的私钥签名，POST 到 ACS URL。
4. Cognito 用元数据里的证书**验签**，并校验 Audience、Destination、有效期，然后建立 Cognito 会话。
5. Cognito 触发 Pre Token Lambda，签发 OAuth 令牌，把授权码交回 Kiro。

### 4.6 组信息怎么进令牌：Pre Token Lambda

**SAML 断言不携带组**：Identity Center 自定义 SAML 应用的属性映射只支持用户属性，没有"组成员关系"。所以组信息需要另外获取：

1. Cognito 在签发令牌前调用 Pre Token Generation（V2）Lambda。
2. Lambda 判断这是联邦用户（用户属性里有 `identities`），就用 email 调用 Identity Store API：`GetUserId` → `ListGroupMembershipsForMember` → `DescribeGroup`，取出 `mcp-` 前缀的组。
3. Lambda 通过 `claimsToAddOrOverride` 把组写入访问令牌的自定义 claim **`mcp_groups`**；对 Cognito 本地测试用户，则直接使用其 Cognito 组。
4. Lambda 对每个 email 的查询结果缓存 60 秒，所以组变更最多延迟 60 秒反映到新签发的令牌上。

为什么用自定义 claim 而不用 `cognito:groups`：实测发现，对联邦用户，Cognito 没有把 Lambda 返回的 `groupOverrideDetails` 写进访问令牌，而同一响应中的 `claimsToAddOrOverride` 生效了。

### 4.7 两道"能否登录"的门

| 门 | 位置 | 拦什么 |
|---|---|---|
| 应用分配 | Identity Center | 未分配到 `whaletv-mcp-cognito` 的用户根本拿不到 SAML 断言 |
| JWT 授权规则 | AgentCore | 令牌里 `mcp_groups` 不含任何 mcp-* 组的请求一律 401 |

第二道门不依赖第一道：即使将来有人把其它组也分配到这个 SAML 应用，AgentCore 仍会拒绝不在 mcp-* 组的用户。

---

## 5. MCP 的工作原理与激活验证

### 5.1 MCP 是什么

Model Context Protocol（MCP）是一个开放协议，规定 AI 客户端（Kiro、Quick）如何发现和调用外部工具。

- **消息格式**：JSON-RPC 2.0。
- **传输方式**：Streamable HTTP，即对一个 URL 发 POST，返回 JSON 或 SSE 流。
- **基本交互**：`initialize`（握手）→ `tools/list`（列出工具及参数 schema）→ `tools/call`（调用工具）。
- **大模型如何使用**：客户端把工具列表和描述交给模型，模型决定调用哪个工具、传什么参数，客户端执行调用并把结果交回模型。

本 MCP Server 提供 4 个工具：

| 工具 | 作用 |
|---|---|
| `whoami` | 返回当前用户、角色、可见的表和列 |
| `list_tables` | 列出可见表、可见列、隐藏列数量 |
| `describe_table` | 返回某表可见列的类型和注释 |
| `run_query` | 执行一条只读 SELECT，返回行数据和**实际执行的 SQL** |

工具在拒绝时会返回可用的表和列，模型据此调整查询，而不是盲目重试。

### 5.2 AgentCore Runtime 如何托管 MCP

| 项 | 配置 |
|---|---|
| 运行时名称 | `whaletv_mcp_server`，协议 `MCP` |
| 产物 | arm64 容器镜像，由 CDK 构建并推送到 ECR |
| 容器契约 | 监听 `0.0.0.0:8000/mcp`，无状态模式（`stateless_http=True`） |
| 网络 | VPC 模式：AgentCore 在私有子网创建 ENI，容器经此访问 Aurora |
| 请求头 | `RequestHeaderAllowlist = [Authorization]`：把用户令牌转发给容器 |
| 执行角色 | 只能拉取镜像、写日志、读取 3 个角色 DB 密钥和 SSM 策略参数 |
| 对外端点 | `https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/<URL 编码的运行时 ARN>/invocations?qualifier=DEFAULT` |

AgentCore 负责容器的生命周期、扩缩容和入站认证。MCP Server 只需要实现工具逻辑。

### 5.3 "激活" MCP 的完整过程

从用户视角看，这个 MCP 在 Kiro 里会经历 **出现 → 启用 → 认证 → 连接** 四个阶段。

#### 阶段 A：出现（L0）

管理员在 Kiro 控制台为配置档设置 MCP Registry URL。Kiro 启动时及之后每 24 小时拉取注册表：

- 注册表里的服务器出现在用户的 MCP 面板中，初始为 **disabled**（未启用）。
- 用户自己写在 `mcp.json` 里、但不在注册表中的服务器会被**忽略**（`kiro-cli mcp list` 显示 `Ignored (not in registry)`）。

#### 阶段 B：启用

用户在面板中选中服务器，或在 `~/.kiro/settings/mcp.json` 中声明：

```json
{
  "mcpServers": {
    "whaletv-ecommerce-db": {
      "type": "registry",
      "oauth": { "clientId": "<KIRO_CLIENT_ID>", "redirectUri": "http://localhost:7778/oauth/callback" },
      "oauthScopes": ["openid", "email", "profile", "whaletv-mcp/query"]
    }
  }
}
```

`"type": "registry"` 表示 URL 等参数来自注册表，只读，用户不能改；`oauth` 是允许的本地覆盖项。必须预先配置 `clientId`，因为 Cognito 不支持动态客户端注册（DCR）。

#### 阶段 C：认证（OAuth 自动发现 + 授权码 + PKCE）

1. **首次请求不带令牌**，AgentCore 返回：

   ```
   HTTP/2 401
   www-authenticate: Bearer resource_metadata="https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/<ARN>/invocations/.well-known/oauth-protected-resource?qualifier=DEFAULT", scope="whaletv-mcp/query"
   ```

2. **受保护资源元数据**（RFC 9728）告诉客户端由谁签发令牌：

   ```json
   {
     "resource": "https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/<ARN>/invocations?qualifier=DEFAULT",
     "authorization_servers": ["https://cognito-idp.us-east-1.amazonaws.com/<USER_POOL_ID>"]
   }
   ```

3. **授权服务器元数据**（OIDC Discovery）给出 `authorization_endpoint`、`token_endpoint`、`jwks_uri`。
4. Kiro 生成 PKCE 的 `code_verifier` / `code_challenge`（S256），在本机 7778 端口起一个回调监听，然后打开浏览器访问 `/oauth2/authorize`。参数包括 `client_id`、`code_challenge`、`scope=whaletv-mcp/query`、`resource=<MCP URL>`（RFC 8707）、`redirect_uri=http://localhost:7778/oauth/callback`。
5. Cognito → SAML → Identity Center 登录 → 断言回到 Cognito → Pre Token Lambda 写入 `mcp_groups`（见第 4 节）。
6. Cognito 把浏览器重定向到 `localhost:7778/oauth/callback?code=…`，Kiro 收到授权码。
7. Kiro 用 `code + code_verifier` 向 `/oauth2/token` 换取令牌：access token 有效期 1 小时，refresh token 7 天。令牌保存在 `~/.kiro/secrets.json`，过期前自动刷新。刷新时会重新执行 Pre Token Lambda，所以组变更会在下次刷新时生效。

访问令牌的主要内容（示例）：

```json
{
  "iss": "https://cognito-idp.us-east-1.amazonaws.com/<USER_POOL_ID>",
  "token_use": "access",
  "client_id": "<KIRO_CLIENT_ID>",
  "scope": "whaletv-mcp/query",
  "username": "IdentityCenter_lijingfz",
  "email": "lijingfz@example.com",
  "mcp_groups": ["mcp-support"],
  "exp": 1796670000
}
```

#### 阶段 D：连接与授权（L1）

Kiro 每次调用都带 `Authorization: Bearer <access token>`。AgentCore 的 JWT Authorizer 在请求进入容器**之前**逐项校验，任何一项不通过都返回 401：

| 校验项 | 配置 | 防止什么 |
|---|---|---|
| 签名 | 通过 Discovery URL 获取 Cognito JWKS 公钥 | 伪造令牌 |
| issuer、过期时间 | 来自 Discovery | 其他用户池的令牌、过期令牌 |
| `client_id` | `allowedClients = [kiro-client, quick-client]` | 本用户池其他应用的令牌 |
| `scope` | `allowedScopes = [whaletv-mcp/query]` | 没有申请本 MCP 权限的令牌 |
| `mcp_groups` | `CONTAINS_ANY [mcp-admin, mcp-sales-analyst, mcp-support]` | 已登录但不属于任何授权组的用户 |

全部通过后，AgentCore 把请求连同 `Authorization` 头转发给容器。MCP Server 再用 Cognito JWKS 验一次签名，从 `mcp_groups` 得到角色，进入 L2。

### 5.4 远程主机上使用 Kiro CLI 的注意事项

OAuth 回调地址是 `http://localhost:7778/oauth/callback`，由 Kiro 在**它运行的机器**上监听。本次 Kiro CLI 跑在 EC2 上，浏览器在笔记本上，需要在笔记本上执行 SSH 端口转发，让笔记本的 7778 端口连到 EC2：

```
ssh -N -L 7778:localhost:7778 -i <key.pem> ubuntu@<EC2 公网 IP>
```

否则浏览器登录成功后回调落到笔记本本机，Kiro 等待 60 秒后超时（日志 `mcp.resetServer.responseCeilingExpired`）。Kiro IDE 在本机运行时不存在这个问题。

---

## 6. L2 数据权限：两道防线

### 6.1 第一道：MCP Server 的 SQL 校验（sql_guard）

`run_query` 收到 SQL 后依次执行：

1. **只读、单条**：用 sqlglot 按 MySQL 方言解析成语法树，只允许一条 SELECT（可含 JOIN、子查询、CTE、UNION）；拒绝 INSERT/UPDATE/DELETE/DDL、多语句、`INTO OUTFILE`、`LOAD_FILE`、`SLEEP`、会话变量等。
2. **库限定**：只允许 `ecommerce_demo`，`mysql.*`、`information_schema.*` 一律拒绝。
3. **表可见性**：语句中出现的每张表（包括子查询和 JOIN 里的）都必须对当前角色可见。
4. **列可见性**：以"当前角色可见的表和列"作为 schema 对语句做列限定。任何位置（SELECT、WHERE、JOIN ON、GROUP BY、子查询）引用了不可见的列，或无法确定来源的列，一律拒绝（fail closed）。
5. **`SELECT *` 改写**：展开为当前角色可见的列。例如 sales_analyst 执行 `SELECT * FROM customers` 只得到 6 列。
6. **结果限制**：没有 LIMIT 自动加 `LIMIT 200`，超过 1000 降到 1000；会话设置 `max_execution_time = 15s` 和 `TRANSACTION READ ONLY`。

拒绝时返回明确原因，例如：

```
Column 'total_amount' is not accessible ... It is not a visible column of any table for this role.
Table 'employees' does not exist or is not visible to role 'sales_analyst'. Visible tables: categories, ...
```

### 6.2 第二道：MySQL 列级 GRANT

通过校验的 SQL 用该角色专属的 MySQL 账号执行。即使第一道防线有漏洞或策略被误改，数据库仍会按 GRANT 拒绝（1142 / 1143）。

**两道防线相互独立（实测）**：在 SSM 中把 sales_analyst 的应用层策略放宽到可以看 `products.cost_price`，60 秒后以 bob 查询：

```
"error": "database_error",
"message": "MySQL denied access (error 1143): SELECT command denied to user 'mcp_sales_analyst'@'10.60.8.16' for column 'cost_price' in table 'products'"
```

应用层放行了，数据库层仍然拦住。

### 6.3 审计

每次工具调用都在 CloudWatch Logs（运行时日志组）写一行 JSON。以下是本次演示中 `lijingfz` 的两条真实记录：

```json
{"tool":"run_query","decision":"allow","username":"IdentityCenter_lijingfz","groups":["mcp-support"],"role":"support","tables":["addresses","orders","shipments"],"row_count":1,"latency_ms":208.6}
{"tool":"run_query","decision":"deny","layer":"policy","username":"IdentityCenter_lijingfz","groups":["mcp-support"],"role":"support","reason":"Column 'total_amount' is not accessible ...","latency_ms":42.9}
```

`layer` 字段说明拒绝发生在哪一层：`validation`（非只读）、`policy`（应用层策略）、`mysql`（数据库 GRANT）。

CloudWatch Logs Insights 查询：

```
fields @timestamp, username, role, tool, decision, layer, reason, sql
| filter type = "audit"
| sort @timestamp desc
```

---

## 7. L0 可见性：Kiro 注册表与 Quick 连接器

### 7.1 Kiro：企业 MCP 注册表

- 注册表是一份 JSON（MCP registry schema v0.1 的子集），由 CDK 发布到 S3，通过 CloudFront 以 HTTPS 提供：`https://<CloudFront 域名>/registry/whaletv.json`。
- 管理员在 Kiro 控制台 → Settings → Shared settings → **MCP Registry URL** 中填入该地址。
- 前提：用户通过 Identity Center 登录 Kiro，并在该配置档中有席位。本次通过把 3 个 mcp-* 组加入 Kiro 配置档完成（加组方式下，组成员变更最长约 24 小时同步）。
- 效果：用户只能使用注册表中的服务器；注册表移除某服务器后，下次同步时客户端会停止并阻止重新添加。
- 粒度：注册表按 Kiro 配置档（组织级，可按 AWS 账户覆盖）生效，Kiro 拉取时不带用户身份。所以 Kiro 侧可见性是"按团队/账户"，**按人的硬保证由 L1 完成**。

### 7.2 Quick：连接器按组共享（已准备，待演示）

- 管理员在 Quick 控制台 → Customize → Connectors 创建 MCP 连接器，认证方式选 **User authentication (OAuth)**，参数见 `outputs/quick-connector.md`；Quick 的回调地址已预先加入 Cognito `quick-client`。
- 执行 `make share-quick CONNECTOR_ID=<id>`，调用 `UpdateActionConnectorPermissions` 把连接器以 Viewer 权限共享给三个 mcp-* 组。未被共享的用户在 Connectors 列表和聊天中都看不到它。
- 不要选 Service authentication：那是 client_credentials 流程，所有 Quick 用户共用一个服务身份，L2 无法区分角色。
- 可选：用 Quick 自定义权限档禁止普通用户自建连接器。

---

## 8. 从头到尾：完整实施流程

### 阶段 1：一键部署基础设施（管理员，约 25 分钟）

```
cp .env.example .env      # 设置 IDENTITY_MODE=identity-center
make deploy
```

`scripts/deploy.sh` 依次完成：

1. 预检：AWS 凭证、Docker、CDK、Python；自动探测 Identity Center 实例；在 x86 主机上安装 QEMU 以构建 arm64 镜像。
2. 生成演示数据（83,268 行）；从 `roles.yaml` 渲染 `grants.sql` 与策略 JSON；运行 29 个 SQL 校验单元测试。
3. `cdk deploy --all`，5 个栈：

| 栈 | 资源 |
|---|---|
| network | VPC（只选 AgentCore 支持的可用区）、私有/公有子网、NAT、S3 网关端点、安全组 |
| database | Aurora Serverless v2、4 个 Secrets Manager 密钥、初始化 Lambda（建表、导入数据并校验行数、建用户和 GRANT） |
| identity | Cognito 用户池、托管域名、资源服务器 `whaletv-mcp/query`、kiro-client 与 quick-client、3 个组、Pre Token Lambda、（第二次部署时）SAML 身份提供方 |
| mcp | ECR 镜像、执行角色、SSM 策略参数、AgentCore Runtime（VPC、JWT Authorizer、请求头白名单） |
| registry | S3 + CloudFront、注册表 JSON |

4. `postdeploy.py`：在 Identity Center 创建 mcp-* 组并加入演示用户；设置测试用户密码；生成 `outputs/` 下的全部待填参数文档。

### 阶段 2：打通 Identity Center（管理员，约 5 分钟）

1. Identity Center 创建客户托管 SAML 2.0 应用，填写 ACS URL 与 Audience（来自 `outputs/idc-saml-app.md`）。
2. 属性映射：`Subject → ${user:subject}`（persistent），`email → ${user:email}`。
3. 把应用 ARN 写入 `.env` 的 `IDC_SAML_APP_ARN`，再次 `make deploy`：
   - 脚本由 ARN 推导出 SAML 元数据 URL 并验证可访问；
   - CDK 给 Cognito 添加 SAML 身份提供方，两个客户端改为只允许 Identity Center 登录；
   - postdeploy 把 3 个 mcp-* 组分配到该 SAML 应用。

### 阶段 3：分发到客户端（管理员）

1. Kiro 控制台：把 3 个 mcp-* 组加入 Kiro 配置档（席位）；设置 MCP Registry URL。
2. Quick 控制台：创建连接器，`make share-quick` 按组共享（待演示）。

### 阶段 4：最终用户使用

1. 用 Identity Center 账号登录 Kiro。
2. MCP 面板出现 `whaletv-ecommerce-db`，启用它。
3. 首次连接自动弹出浏览器，经 Cognito 跳到 Identity Center 登录。
4. 连接成功后直接用自然语言提问，例如"我是谁""订单 X 的运单号是多少"。

### 阶段 5：运维

| 操作 | 方法 | 生效时间 |
|---|---|---|
| 给某人开通某角色 | Identity Center 把用户加入对应 mcp-* 组 | 下次签发或刷新令牌（≤1 小时，Lambda 缓存 ≤60 秒）；Kiro 席位最长 24 小时 |
| 收回访问 | 从 mcp-* 组移除 | 同上 |
| 调整某角色能看的列 | 修改 `db/roles.yaml`，`make deploy`（同时更新策略和 GRANT） | 部署完成后约 60 秒 |
| 审计 | CloudWatch Logs Insights | 实时 |
| 验证 | `make test-aws`（4 个测试用户 × 8 个用例） | 约 1 分钟 |

### 阶段 6：一键删除

```
make destroy
```

删除全部 5 个栈（Aurora 不留快照）、撤销 Quick 共享、删除 Identity Center 的 mcp-* 组。需要手工清理的只有：Identity Center 的 SAML 应用、Kiro 控制台的注册表 URL、Quick 连接器。

### 跨账户部署

代码中没有硬编码账户、区域、可用区：账户和区域取自当前凭证，可用区按 AgentCore 支持的可用区 ID 自动选择，全局唯一的名称都拼接账户 ID。没有 Identity Center 的账户可以用 `IDENTITY_MODE=cognito-local`，零手工步骤部署（Quick 连接器除外）。

---

## 9. 演示脚本

建议时长 20 分钟。用 Kiro 演示时，每次切换身份都要：`/mcp` → 选中服务器 → `Ctrl+R` 登出 → 关闭所有无痕窗口 → `Ctrl+A` 重新登录 → 新开无痕窗口用目标用户登录。原因是 Cognito 和 Identity Center 各自保留会话 cookie，不清理会自动沿用上一个用户。

### 第一幕：讲架构（3 分钟）

展示第 2.1 节的组件图和第 1 节的三层模型。强调三层共用一套组。

### 第二幕：admin 视角（4 分钟）

以 `lijing` 登录。

| 提问 | 结果 |
|---|---|
| 我是谁？ | `IdentityCenter_lijing`，角色 admin |
| 我能看哪些表？ | 12 张表，`hidden_column_count` 全为 0 |
| 各部门平均薪资 | 成功（可见 `employees.salary`） |

### 第三幕：切换到客服（5 分钟）

以 `lijingfz` 登录，**同一个 MCP 端点**。

| 提问 | 结果 | 讲解点 |
|---|---|---|
| 我是谁？ | 角色 support，7 张表 | 换人后可见范围立刻不同 |
| 订单 SO20250605000001 的收货人电话和运单号 | 成功：黄芳 / 17507267453 / 中通 ZT723316372737 | 客服的正常工作 |
| 这个订单优惠了多少钱 | **拒绝**：`total_amount` 不可见 | 同一张 orders 表，列级控制 |
| 各部门平均薪资 | **拒绝**：`employees` 不可见 | 表级控制 |

可以指出：AI 助手也不会用可见列（如 `order_items.subtotal` 与 `pay_amount`）去推算被隐藏的优惠金额，因为那等于绕过权限策略。

### 第四幕：无权限用户（2 分钟）

`jingamz` 不在任何 mcp-* 组，也没有 Kiro 席位，所以不能从 Kiro 演示。改为在无痕窗口直接打开 Cognito 授权地址（`outputs/deploy-outputs.json` 中的 `AuthorizeUrl`，加上 `client_id`、`response_type=code`、`scope`、`redirect_uri` 参数），以 `jingamz` 登录。预期结果：Identity Center 因为该用户未被分配到 `whaletv-mcp-cognito` 应用而拒绝。此步骤尚未实测，演示前请先走一遍。

再运行 `make test-aws`，展示 `dave` 的结果（已实测）：即使持有合法令牌，AgentCore 也直接返回 401，请求没有到达容器。

### 第五幕：两道防线（3 分钟）

在 SSM 中放宽 sales_analyst 的策略（加 `cost_price`），60 秒后用销售分析身份查毛利，得到 MySQL 1143 错误。审计日志中 `layer = "mysql"`。演示后恢复（或 `make deploy`）。

### 第六幕：审计与收尾（3 分钟）

CloudWatch Logs Insights 展示每次调用的用户、角色、表、决策和原因。最后说明一键部署、一键删除和跨账户能力。

---

## 10. 验证结果

| 验证项 | 方法 | 结果 |
|---|---|---|
| SQL 校验逻辑 | 29 个单元测试 | 全部通过 |
| 本地端到端 | Docker MySQL + 伪造令牌，4 用户 × 8 用例 | 全部通过 |
| 云端端到端 | `make test-aws`，Cognito 真实令牌，4 用户 × 8 用例 | 全部通过 |
| L1 拒绝无组用户 | dave 调用 AgentCore | HTTP 401 `Authorization denied` |
| 两道防线独立 | 放宽 SSM 策略后查询 | MySQL 1143 |
| Identity Center 联邦 + Kiro | lijing 登录 | `whoami` 返回 admin，12 张表 |
| 切换身份 | lijingfz 登录 | `whoami` 返回 support，7 张表 |
| 列级控制（Kiro 实测） | 客服查运单号 / 查优惠金额 | 前者成功，后者被拒 |
| OAuth 自动发现 | 未认证请求 | 401 + `resource_metadata` + `scope`，资源元数据指向 Cognito |
| 一键部署 / 删除 | `make deploy` / `make destroy` 各完整执行 | 成功，无残留 |
| AWS Quick 接入 | — | 参数已生成，待演示 |

---

## 11. 实施中遇到的问题与经验

| 现象 | 原因 | 处理 |
|---|---|---|
| AgentCore Runtime 创建失败：子网所在可用区不受支持 | AgentCore VPC 模式只支持特定可用区 **ID**（us-east-1 为 use1-az1/az2/az4），可用区名与 ID 的对应关系每个账户不同 | 按可用区 ID 自动选择子网；可用 `AGENTCORE_AZS` 覆盖 |
| 执行角色报 `logs:PutResourcePolicy` 拒绝 | 缺少官方执行角色模板中的权限 | 补齐权限 |
| SSM 参数超出 4 KB | 策略 JSON 约 8 KB | 改用 Advanced 层并压缩 JSON |
| Identity Center 报 "Bad input" | Subject 映射写成了 `${user:subjectId}` | 改为 `${user:subject}` |
| 浏览器登录成功，但 Kiro 状态 failed，AgentCore 返回 401 | 联邦用户的访问令牌里没有 `cognito:groups`（`groupOverrideDetails` 未生效） | 改用自定义 claim `mcp_groups`（`claimsToAddOrOverride`），授权规则与 MCP Server 同步改读该 claim |
| Kiro 登录后一直等待 | Kiro 在 EC2 上，回调到了笔记本的 localhost | SSH 端口转发 7778 |
| 切换用户后仍是上一个人 | Cognito 和 Identity Center 的会话 cookie | 登出 + 关闭所有无痕窗口 + 新开无痕窗口 |
| 注册表生效后，其它 MCP 服务器被忽略 | 注册表成为唯一允许来源 | 把需要的服务器也加入注册表 |
| 测试日志出现 `Session termination failed: 404` | 无状态 MCP Server 不处理会话终止请求 | 无害，已在测试脚本中屏蔽 |

---

## 12. 客户常见问题

**问：为什么不直接让每个用户用自己的数据库账号？**
用户数量多时无法维护，而且要把数据库凭据分发给个人。按角色建账号、由 MCP 代为选择，凭据只存在 Secrets Manager 中，用户永远接触不到。

**问：只靠数据库 GRANT 不够吗？为什么还要 SQL 校验？**
GRANT 是硬保证，但错误信息对大模型不友好，`list_tables` 也需要应用层过滤，`SELECT *` 会直接失败。应用层校验提供友好的拒绝信息、自动裁列和限流；数据库层兜底。两者独立，任何一层出错都不会泄露数据。

**问：只靠应用层校验不够吗？**
SQL 解析器存在被绕过的可能，策略也可能被误改。第 6.2 节的实测说明了数据库层的必要性。

**问：用户被移出组后多久失效？**
新令牌最多延迟 60 秒反映组变更；已签发的访问令牌最长有效 1 小时。需要更快收回时可缩短访问令牌有效期，或在 Cognito 中撤销该用户的刷新令牌。

**问：能做行级权限吗（例如只能看自己区域的订单）？**
可以按同样思路扩展：在令牌中加入区域等属性，sql_guard 对相关表自动追加 WHERE 条件，数据库层可用视图配合。本 Demo 未实现。

**问：能不能让 AI 写数据？**
当前三个角色账号都只有 SELECT，SQL 校验也只允许 SELECT。如需写操作，建议做成参数化的专用工具（例如"创建工单"），而不是放开任意 SQL。

**问：Kiro 能做到按人隐藏 MCP 吗？**
Kiro 注册表按配置档生效，粒度是团队/账户。按人的控制由 L1 保证：看得到但不在授权组的人连不上。Quick 可以按人/组隐藏连接器。

**问：换一个 AWS 账户需要改代码吗？**
不需要。修改 `.env` 后 `make deploy` 即可；没有 Identity Center 时使用 `cognito-local` 模式。

---

## 13. 附录：资源清单与常用命令

### 资源清单（us-east-1）

| 类别 | 资源 |
|---|---|
| 网络 | VPC `whaletv-mcp-vpc`（10.60.0.0/16）、2 个私有子网、NAT 网关、安全组 `whaletv-mcp-app` / `whaletv-mcp-aurora` |
| 数据库 | Aurora 集群 `whaletv-mcp-aurora`；密钥 `whaletv-mcp/db/{master,admin,sales-analyst,support}` |
| 身份 | Cognito 用户池 `whaletv-mcp-users`、域名 `whaletv-mcp-<ACCOUNT_ID>`、客户端 `kiro-client`（公开客户端，PKCE）/ `quick-client`（机密客户端）、Lambda `whaletv-mcp-pre-token` |
| Identity Center | SAML 应用 `whaletv-mcp-cognito`；组 `mcp-admin` / `mcp-sales-analyst` / `mcp-support` |
| MCP | AgentCore Runtime `whaletv_mcp_server`、执行角色 `whaletv-mcp-runtime-role`、SSM 参数 `/whaletv-mcp/data-policy` |
| L0 | S3 桶 `whaletv-mcp-registry-<ACCOUNT_ID>-us-east-1`、CloudFront 分发 |
| 日志 | `/aws/bedrock-agentcore/runtimes/whaletv_mcp_server-*-DEFAULT`、`/aws/lambda/whaletv-mcp-*` |

### 常用命令

| 命令 | 作用 |
|---|---|
| `make deploy` | 一键部署 / 更新 |
| `make destroy` | 一键删除 |
| `make test-aws` | 云端端到端验证 |
| `make test` | SQL 校验单元测试 |
| `make local-db` / `make local-server` / `make local-test` | 本地开发与测试 |
| `make share-quick CONNECTOR_ID=<id>` | 共享 Quick 连接器给 3 个组 |
| `make idc-groups` | 重新应用 Identity Center 组、成员和 SAML 应用分配 |
| `make remove-demo-users` | 演示结束后把演示用户移出 mcp-* 组 |

### 相关文档

| 文件 | 内容 |
|---|---|
| `MCP-access-control-design.md` | 设计文档（三层模型、方案对比） |
| `IMPLEMENTATION-PLAN.md` | 实施计划与实施记录 |
| `db/DATABASE-DESIGN.md` | 数据库表结构详细设计 |
| `docs/MANUAL-STEPS.md` | 控制台手工步骤 |
| `docs/DEMO-SCRIPT.md` | 演示脚本（详细版） |
| `outputs/NEXT-STEPS.md` | 部署后生成的下一步清单（含实际参数，不对外分发） |
