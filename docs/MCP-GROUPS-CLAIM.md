# `mcp_groups`：访问令牌里的权限组字段

> 本文说明 Cognito 访问令牌（JWT）中自定义字段 `mcp_groups` 的含义、来源、用途和注意事项。
> 相关文档：`docs/SOLUTION-WALKTHROUGH.md` 第 4.6 节、第 5.3 节。

## 1. 它是什么

`mcp_groups` 是我们在 Cognito 访问令牌里自己加的字段，Cognito 默认没有它。它记录"这个人属于哪些 MCP 权限组"。

例如，令牌里出现 `mcp_groups: ["mcp-sales-analyst"]`，说明当前用户（jing）在 IAM Identity Center 里属于 `mcp-sales-analyst` 组。

| 演示人员 | Identity Center 组 | 令牌中的 `mcp_groups` |
|---|---|---|
| lijing | mcp-admin | `["mcp-admin"]` |
| jing | mcp-sales-analyst | `["mcp-sales-analyst"]` |
| lijingfz | mcp-support | `["mcp-support"]` |
| jingamz | 无 mcp-* 组 | 拿不到令牌（Identity Center 不签发断言） |
| dave（Cognito 测试用户） | 无 | `[]` |

## 2. 怎么写进令牌的

```
jing 在 Identity Center 登录
   │  SAML 断言只有 NameID（用户名）和 email，没有组
   ▼
Cognito 收到断言，验签，建立联邦用户 IdentityCenter_jing
   │  签发令牌前触发 Pre Token Generation（V2）Lambda
   ▼
Pre Token Lambda（lambdas/pre_token/handler.py）
   │  用 email 调 Identity Store：GetUserId → ListGroupMembershipsForMember → DescribeGroup
   │  只保留 mcp- 开头的组
   ▼
写入访问令牌：mcp_groups = ["mcp-sales-analyst"]
```

令牌主要内容示例：

```json
{
  "iss": "https://cognito-idp.us-east-1.amazonaws.com/<USER_POOL_ID>",
  "token_use": "access",
  "client_id": "<KIRO_CLIENT_ID>",
  "scope": "whaletv-mcp/query",
  "username": "IdentityCenter_jing",
  "email": "<jing 的邮箱>",
  "mcp_groups": ["mcp-sales-analyst"]
}
```

两类用户的组来源不同：

| 用户类型 | 判断方式 | 组从哪里来 |
|---|---|---|
| Identity Center 联邦用户 | 用户属性里有 `identities` | Identity Store 查询结果（按 email） |
| Cognito 本地测试用户（alice、bob、carol、dave） | 没有 `identities` | 用户在 Cognito 用户池中所属的组 |

## 3. 谁读这个字段

| 读取方 | 做什么 | 所在层 | 代码位置 |
|---|---|---|---|
| AgentCore JWT Authorizer | 规则 `mcp_groups CONTAINS_ANY [mcp-admin, mcp-sales-analyst, mcp-support]`。为空或不含其中任何一个组，直接返回 401，请求进不了容器 | L1 连接 | `infra/stacks/mcp_stack.py`（`custom_claims`） |
| MCP Server | 把组映射成角色，再选对应的 MySQL 账号和表、列策略 | L2 数据 | `mcp_server/auth.py`、`mcp_server/policy.py` |

MCP Server 中的映射关系：

| `mcp_groups` 中的组 | 角色 | MySQL 账号 | 可见范围 |
|---|---|---|---|
| mcp-admin | admin | mcp_admin | 12 张表，90 列 |
| mcp-sales-analyst | sales_analyst | mcp_sales_analyst | 8 张表，56 列 |
| mcp-support | support | mcp_support | 7 张表，47 列 |

一个人同时在多个组时，`mcp_groups` 会有多个值，MCP Server 按 `admin > sales_analyst > support` 的顺序取最高的角色（`db/roles.yaml` 中的 `role_priority`）。

## 4. 为什么不用 Cognito 自带的 `cognito:groups`

最初的设计用的就是 `cognito:groups`：Pre Token Lambda 通过 `groupOverrideDetails` 覆盖组，AgentCore 检查 `cognito:groups`。

实测结果（2026-12-07）：

- Lambda 日志显示为 lijing 返回了 `groupsToOverride: ['mcp-admin']`。
- 但实际签发的访问令牌里**没有** `cognito:groups`。同一个 Lambda 响应里通过 `claimsToAddOrOverride` 添加的 `email` 却生效了。
- AgentCore 因此返回 `401 Authorization denied`，Kiro 显示 failed。

结论：对 Identity Center 联邦用户，Cognito 没有把 `groupOverrideDetails` 应用到访问令牌上，而 `claimsToAddOrOverride` 可靠生效。所以改为写自定义字段 `mcp_groups`，AgentCore 规则和 MCP Server 同步改读它。

修复后再次验证：lijing 的新令牌包含 `mcp_groups: ["mcp-admin"]`，`tools/list` 返回 4 个工具，`whoami` 返回 admin、12 张表。

MCP Server 读取时，`mcp_groups` 不存在才回退到 `cognito:groups`，保证本地测试用户等情况仍可用。

## 5. 字段名可以改

字段名由环境变量 `GROUPS_CLAIM` 控制，默认 `mcp_groups`（`infra/config.py`）。部署时它会同时传给：

- Pre Token Lambda（写入哪个字段）
- AgentCore Authorizer 的 `customClaims`（检查哪个字段）
- MCP Server 容器的环境变量（读取哪个字段）

改名只需在 `.env` 中设置 `GROUPS_CLAIM=<新名字>` 后执行 `make deploy`，三处保持一致。

## 6. 注意事项

| 问题 | 说明 |
|---|---|
| 组变更多久生效 | 要等令牌重新签发或刷新。访问令牌有效期 1 小时；Lambda 对每个 email 的查询结果缓存 60 秒 |
| 想立即收回权限 | 缩短访问令牌有效期，或在 Cognito 中撤销该用户的刷新令牌 |
| 用户能否自己改这个值 | 不能。令牌由 Cognito 私钥签名，任何改动都会让签名校验失败，AgentCore 第一项校验就会拒绝 |
| 只认 mcp- 前缀 | 用户在 Identity Center 的其他组（如 Quick-AdminPro）不会进入 `mcp_groups` |
| 断言为什么不直接带组 | Identity Center 自定义 SAML 应用的属性映射只支持用户属性，不能传组成员关系 |

## 7. 如何查看自己令牌里的值

- **在 Kiro 里**：问"我是谁"，`whoami` 返回的 `user.groups` 就是 `mcp_groups` 的内容。
- **审计日志**：CloudWatch Logs 中每条 `"type": "audit"` 记录的 `groups` 字段。
- **测试用户**：`make test-aws` 会用 alice、bob、carol、dave 取真实令牌并验证每个人的角色。
