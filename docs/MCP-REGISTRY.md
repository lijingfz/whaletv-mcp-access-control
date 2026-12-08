# Kiro MCP Registry URL：控制 Kiro 里能用哪些 MCP

> 本文说明 Kiro 企业 MCP 注册表（MCP Registry URL）的作用、范围、配置方法和边界，以及它在三层权限模型中的位置。
> 相关文档：`docs/SOLUTION-WALKTHROUGH.md` 第 7 节，`docs/MANUAL-STEPS.md` B 节。

## 1. 一句话说明

MCP Registry URL 是 **Kiro 的 MCP 服务器白名单**：决定一个组织里的 Kiro 用户可以使用哪些 MCP 服务器。

它不会让某个 MCP 变成"只有 Kiro 能用"。限制"哪些客户端能调用这个 MCP"由 AgentCore 负责（见第 6 节）。

## 2. 它控制什么

| 行为 | 说明 |
|---|---|
| 只允许清单中的服务器 | 注册表生效后，它是唯一允许的服务器来源 |
| 隐藏清单外的服务器 | 用户自己写在 `~/.kiro/settings/mcp.json` 或工作区 `mcp.json` 里、但不在清单中的服务器会被隐藏，不会启动 |
| 参数只读 | 清单里的地址、包名、启动参数等用户不能修改 |
| 允许的本地补充 | 用户可以补充 HTTP 请求头、环境变量、超时、OAuth 设置，可以选择作用范围（全局、工作区、某个 Agent）和工具信任设置 |
| 定期同步 | Kiro 启动时以及之后每 24 小时拉取一次清单 |
| 下架即生效 | 管理员从清单删除某服务器后，下次同步时客户端会停止它，并阻止用户重新添加 |

本 Demo 中实际观察到的效果（`kiro-cli mcp list`）：

```
kiro_default
  ✓ whaletv-ecommerce-db

  Ignored (not in registry):
  ⚠ awslabs.security-agent-mcp-server
  ⚠ AWS-Quick
  ⚠ protoshield
```

## 3. 作用范围

| 对象 | 是否受注册表控制 |
|---|---|
| 通过 IAM Identity Center 登录的 Kiro IDE、Kiro CLI 用户 | 受控 |
| 使用 API key 的 Kiro 用户 | 受控 |
| 用 Builder ID 或社交账号登录的 Kiro 用户 | 不受控 |
| Kiro Web 会话 | 不受控（官方文档说明 MCP 共享设置不适用于 Kiro Web） |
| AWS Quick | 不受控。Quick 用连接器按用户/组共享来控制可见性 |
| 其他 MCP 客户端，或用 curl 直接调用 | 不受控 |

**粒度是 Kiro 配置档，不是个人**：

- 注册表 URL 设置在 Kiro 配置档上，可以设在组织级，再按 AWS 账户覆盖。
- 同一个配置档下的所有用户看到同一份清单。Kiro 拉取清单时不携带用户身份，所以无法按人返回不同内容。
- 想让不同团队看到不同清单，需要把团队放在不同 AWS 账户，并为该账户覆盖注册表 URL。本 Demo 账户只有一个配置档 `QDefaultProfile`，所以 Kiro 侧是"全员同一份清单"。

## 4. 配置方法

### 4.1 管理员（一次性）

1. 准备清单 JSON，并通过 HTTPS 提供访问。证书必须由受信 CA 签发，不支持自签名证书。地址可以只在公司内网可达。
2. Kiro 控制台 → **Settings** → **Shared settings**：
   - 确认 **Model Context Protocol (MCP)** 为 On；
   - **MCP Registry URL** → Edit → 填入清单地址 → Save。
3. 让用户能使用 Kiro：在 Kiro 控制台把用户或组加入配置档（会占用席位）。本 Demo 加入了 `mcp-admin`、`mcp-sales-analyst`、`mcp-support` 三个组。加组方式下，组成员变化最长约 24 小时同步。

本 Demo 的清单由 CDK 自动发布（`infra/stacks/registry_stack.py`）：

| 项 | 值 |
|---|---|
| 存储 | S3 桶 `whaletv-mcp-registry-<ACCOUNT_ID>-us-east-1`，禁止公开访问 |
| 分发 | CloudFront，仅 HTTPS，不缓存（修改后立即可见） |
| 地址 | `https://<CloudFront 域名>/registry/whaletv.json`，部署后见 `outputs/deploy-outputs.json` 的 `RegistryUrl` |

### 4.2 清单格式

格式是 MCP registry 标准 v0.1 的子集。本 Demo 的清单：

```json
{
  "servers": [
    {
      "server": {
        "name": "whaletv-ecommerce-db",
        "title": "WhaleTV 电商数据库查询",
        "description": "只读查询电商演示库；按登录用户角色限制可见的表和列",
        "version": "1.0.0",
        "remotes": [
          {
            "type": "streamable-http",
            "url": "https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/<URL 编码的运行时 ARN>/invocations?qualifier=DEFAULT"
          }
        ],
        "oauth": {
          "clientId": "<KIRO_CLIENT_ID>",
          "redirectUri": "http://localhost:7778/oauth/callback",
          "oauthScopes": ["openid", "email", "profile", "whaletv-mcp/query"]
        }
      }
    }
  ]
}
```

| 字段 | 说明 |
|---|---|
| `name` | 清单内唯一，用户本地配置靠这个名字对应 |
| `remotes` | 远程服务器，类型为 `streamable-http` 或 `sse`，恰好一项 |
| `packages` | 本地服务器（npm、pypi、oci），本 Demo 未使用 |
| `oauth` | Kiro CLI V3 会使用清单提供的 OAuth 设置；官方 schema 子集未列出此字段，所以用户本地也写一份覆盖，保证登录可用 |

### 4.3 用户（每人一次）

在 Kiro IDE 的 MCP 面板选中服务器启用；或在 `~/.kiro/settings/mcp.json` 中声明（部署后生成在 `outputs/kiro-mcp-registry.json`）：

```json
{
  "mcpServers": {
    "whaletv-ecommerce-db": {
      "type": "registry",
      "oauth": {
        "clientId": "<KIRO_CLIENT_ID>",
        "redirectUri": "http://localhost:7778/oauth/callback"
      },
      "oauthScopes": ["openid", "email", "profile", "whaletv-mcp/query"]
    }
  }
}
```

- `"type": "registry"`：表示参数来自注册表。在 Kiro CLI V3 中必须这样声明；如果同名条目自带 `url` 或 `command`，会被跳过。
- `oauth` 是允许的本地覆盖。必须预先配置 `clientId`，因为 Cognito 不支持动态客户端注册（DCR）。

启用后第一次连接会打开浏览器，经 Cognito 跳到 Identity Center 登录（见 `docs/SOLUTION-WALKTHROUGH.md` 第 5.3 节）。

## 5. 它不做什么

| 误解 | 实际情况 |
|---|---|
| 注册表保护了 MCP 服务器 | 不保护。它只管 Kiro 客户端里"看不看得到、能不能装"。有人绕过 Kiro，或用不受治理的登录方式，仍可以请求 MCP 端点。真正把关的是 L1 |
| 注册表让 MCP 只能被 Kiro 使用 | 不会。Quick 或其他客户端只要拿到合法令牌就能调用。限制客户端靠 AgentCore 的 `allowedClients` |
| 注册表能按人隐藏 MCP | 不能。粒度是配置档（团队或账户）。按人的硬保证由 L1 完成 |
| 清单内容是保密的 | 不是。本 Demo 的清单在公开 CloudFront 上，知道地址就能读到。里面只有 MCP 地址和 Kiro 的公开客户端 ID，没有密钥 |

如果连 MCP 地址也不想暴露，可以把清单放在只有公司内网能访问的 HTTPS 地址上。

## 6. 与其他控制手段的分工

| 想控制的事 | 用什么 | 所在层 |
|---|---|---|
| Kiro 用户能用哪些 MCP | Kiro MCP Registry URL | L0 |
| Quick 用户能看到哪个连接器 | Quick 连接器共享（`make share-quick`） | L0 |
| 哪些客户端能调用这个 MCP | AgentCore `allowedClients = [kiro-client, quick-client]` | L1 |
| 哪些人能连上这个 MCP | Identity Center 应用分配 + AgentCore `mcp_groups CONTAINS_ANY [...]` | L1 |
| 连上后能查哪些表和列 | sql_guard + MySQL 列级 GRANT | L2 |

L0 是治理层，作用是减少暴露面、统一管理；L1、L2 是硬保证。只有 L0 没有 L1，用户换个客户端就能访问；只有 L1 没有 L0，所有人都能看到并尝试连接。两者需要配合。

## 7. 运维要点

| 场景 | 处理 |
|---|---|
| 新增一个允许的 MCP | 在 `infra/stacks/registry_stack.py` 的 `registry["servers"]` 里加一项，`make deploy`。用户重启 Kiro 或等最长 24 小时后可见 |
| 下架一个 MCP | 从清单删除并部署。下次同步时客户端停止它并阻止重新添加 |
| 启用注册表后，原来的其他 MCP 不能用了 | 注册表是唯一来源。需要保留的服务器也要加进清单 |
| 面板中服务器显示为未启用 | 正常。注册表只负责"可见"，用户需要自己启用（见 4.3） |
| Kiro 读不到组织的 MCP 设置 | 官方文档说明：客户端连不上治理接口时按失败关闭处理，MCP 暂时全部不可用，恢复后自动重试 |
| 删除 Demo | `make destroy` 会删除 S3 和 CloudFront，但 Kiro 控制台中的注册表 URL 需要手工清除，否则配置档仍指向一个已不存在的地址 |

## 8. 参考

- Kiro 企业治理：MCP 开关与注册表 URL：https://kiro.dev/docs/enterprise/governance/mcp/
- Kiro MCP 注册表（用户侧行为、`"type": "registry"`、覆盖规则）：https://kiro.dev/docs/mcp/registry/
- Kiro 企业治理总览（组织级、账户级配置档）：https://kiro.dev/docs/enterprise/governance/
