# 演示脚本（约 20 分钟）

三个角色、一个无权限用户，同一个 MCP 端点。先讲三层，再按层演示。

| 演示身份 | identity-center 模式（Identity Center 用户） | cognito-local 模式 | 角色 |
|---|---|---|---|
| 管理员 | `lijing` | `alice` | admin：全部表、全部列 |
| 销售分析 | `jing` | `bob` | sales_analyst：无 PII、无成本、无员工 |
| 客服 | `lijingfz` | `carol` | support：有客户联系方式与物流，无金额明细与支付 |
| 无权限 | `jingamz` | `dave` | 不在任何 `mcp-*` 组 |

## 0. 开场（2 分钟）

- 画出架构：Kiro / Quick → Cognito（Identity Center 联邦）→ AgentCore Runtime（L1）→ MCP Server（L2 应用层）→ Aurora（L2 数据库层）。
- 强调：三层用同一套组定义（`mcp-admin` / `mcp-sales-analyst` / `mcp-support`）。

## 1. L1：谁能连上（3 分钟）

**Kiro，无权限用户登录**

1. `jingamz` 登录 Kiro，`mcp.json` 已配置 `whaletv-ecommerce-db`。
2. 面板显示连接失败。`/mcp` 查看错误：AgentCore 返回 401/403，`tools/list` 都没有发生。
3. 说明：拒绝发生在托管层，MCP 容器没有收到请求。打开 AgentCore 控制台 Runtime 的 Authorizer 配置页，展示 `mcp_groups CONTAINS_ANY [...]` 规则。

**切换为有权限用户**

4. `jing` 登录 → 连接成功 → 4 个工具。

## 2. L2：连上后能看什么（8 分钟）

在 Kiro 里对话。每个问题先说预期，再看结果。

**jing（sales_analyst）**

| 提问 | 预期 | 看点 |
|---|---|---|
| "我是谁，能看哪些表？" | `whoami` 返回 sales_analyst，8 张表 | customers 只有 6 列，无姓名/邮箱/电话 |
| "近 12 个月每月 GMV 和订单量" | 成功，12 行 | 正常业务分析 |
| "按省份统计 VIP 金卡以上客户数" | 成功 | 能用 province、vip_level |
| "毛利最高的 10 个商品" | 拒绝：`cost_price` 不可见 | 错误信息告诉模型可用列，模型会改用售价 |
| "各部门平均薪资" | 拒绝：`employees` 不可见 | 返回的可见表列表里没有 employees |
| "查一下客户 1 的手机号" | 拒绝：`phone` 不可见 | PII 保护 |
| "SELECT * FROM customers LIMIT 3" | 成功，但只有 6 列 | 展示 `sql_executed`：`*` 被改写成显式列 |

**切换 lijingfz（support）**

| 提问 | 预期 | 看点 |
|---|---|---|
| "订单 SO20250605000001 的收货人电话和运单号" | 成功 | 客服场景：addresses + shipments |
| "这个订单优惠了多少钱？" | 拒绝：`discount_amount` 不可见 | 同一张 orders 表，不同列 |
| "近 12 个月 GMP" | 拒绝：`total_amount` 不可见 | |

**切换 lijing（admin）**

| 提问 | 预期 |
|---|---|
| "各部门平均薪资，从高到低" | 成功 |
| "毛利最高的 10 个商品" | 成功 |

## 3. 两道防线独立生效（3 分钟）

目的：证明即使应用层策略被改宽，数据库 GRANT 仍然拦住。

1. SSM 控制台打开参数 `/whaletv-mcp/data-policy`，把 `sales_analyst.tables.products` 加上 `"cost_price"`，保存。
2. 60 秒后用 `jing` 再问"毛利最高的 10 个商品"：应用层放行，MySQL 返回 **1143 column access denied**，MCP 返回 `database_error`。
3. CloudWatch Logs 看 audit 行：`"layer": "mysql"`。
4. 把参数改回去（或 `make deploy` 重置）。

## 4. L0：看得见与看不见（3 分钟）

**Quick**

1. `jingamz` 登录 Quick → Customize → Connectors：没有 WhaleTV 连接器；聊天中也没有相关动作。
2. `jing` 登录 Quick → 看到连接器 → 聊天中问"近 12 个月每月 GMV" → Quick 通过 MCP 调用，首次需 OAuth 授权（跳到 Identity Center）→ 成功。
3. `jing` 问"各部门平均薪资" → 被拒，和 Kiro 里一致。说明：客户端不同，权限一致，因为判断在 MCP 和数据库，不在客户端。

**Kiro 注册表**

4. 展示 Kiro 控制台 Shared settings 里的 MCP Registry URL。
5. 在受管 Kiro 中打开 MCP 面板：只有注册表里的服务器；手写一个别的 URL 到 `mcp.json`，面板显示 "1 server hidden"。
6. 说明本账户只有一个 Kiro 配置档，Kiro 侧按团队（账户）而非按人控制可见性；按人的硬保证由 L1 完成（回到第 1 节）。

## 5. 收尾（1 分钟）

- 审计：CloudWatch Logs Insights
  `fields @timestamp, username, role, tool, decision, layer, sql | filter type = "audit" | sort @timestamp desc`
- 一键删除：`make destroy`。

## 备用：不依赖 Kiro / Quick 的脚本演示

```
make test-aws
```

用 Cognito 测试用户 alice / bob / carol / dave 跑完全部用例，每行 PASS / FAIL。适合网络不稳定时快速展示结论。
