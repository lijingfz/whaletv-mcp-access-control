# 实施计划：MCP 权限控制 Demo

> 对应设计：`MCP-access-control-design.md` v0.2
> 状态：阶段 0–5 已完成并在演示账户（us-east-1）部署验证通过（2026-12-07）。阶段 6、7 等待控制台手工步骤，见 `outputs/NEXT-STEPS.md` 与 `docs/MANUAL-STEPS.md`。
> 目标区域：us-east-1

---

## 1. 当前 AWS 账户现状盘点（2026-12 实测）

以下信息全部通过只读 API 从当前账户读取。

### 1.1 账户与工具链

| 项 | 实际值 | 对计划的影响 |
|---|---|---|
| 账户 | `<ACCOUNT_ID>`，Organizations 管理账户（org `<ORG_ID>`） | Identity Center 实例归本账户所有，可以直接读写身份库 |
| 执行身份 | 具有管理员权限的 EC2 实例角色 | 权限足够部署全部资源 |
| 默认区域 | 环境变量 `AWS_REGION=us-east-1`（`aws configure` 里是 us-west-2） | 脚本统一显式传 `--region`，不依赖 profile 默认值 |
| CDK bootstrap | us-east-1 已 bootstrap（版本 30） | 新账户需要 `cdk bootstrap`，部署脚本自动检测 |
| 本机工具 | aws-cli 2.42、CDK 2.1128、Docker 29.3、Python 3.12、Node 22、uv 0.11、kiro-cli 3.8.2 | 满足 CDK Python + Docker 镜像构建 |
| us-east-1 VPC | 已有 3 个（默认 VPC、atx-vpc、eksctl），配额 5 | Demo 新建 1 个 VPC，剩余配额够用；也可配置复用已有 VPC |
| Aurora | us-east-1 无现存集群 | 无命名冲突 |
| AgentCore Runtime | 已有 5 个 Runtime（含 `doris_mcp_server`、`dorismcp_dorismcp`） | 说明账户已开通 AgentCore；之前做过 MCP + Quick 的 Demo（`doris-mcp-quick` 用户池含 `quick-user` / `quick-service` 两个客户端） |

### 1.2 IAM Identity Center

| 项 | 实际值 |
|---|---|
| 实例 | `arn:aws:sso:::instance/<IDC_INSTANCE_ID>`，主区域 us-east-1 |
| 身份库 | `<IDENTITY_STORE_ID>`（内置目录，无外部 IdP） |
| 用户（5 个） | `lijing`（lijing@example.com）、`jing`（jing@example.com）、`lijingfz`（lijingfz@example.com）、`jingamz`，以及一个管理员账号 |
| 组（11 个） | `Quick-AdminPro` / `Quick-AuthorPro` / `Quick-ReaderPro`，其余为 Control Tower 默认组 |
| 已有应用 | `lijing-quick`（Quick）、`Kiro Sign-In -`、`KiroCreditPool-<ID>`、`QDefaultProfile`（Kiro 配置档）、`Cognito-QuickDesktop`（自定义 SAML，指向 Cognito） |

**关键发现：`Cognito-QuickDesktop` 已经是一个 Identity Center → Cognito 的 SAML 联邦**。Cognito 用户池 `QuickDesktopUserPool`（`<USER_POOL_ID>`）配置了 SAML IdP `IAMIdentityCenterProvider`，属性映射只有 `email`，三个 Quick-* 组被分配到这个 SAML 应用。这证明设计文档 13.3 节的联邦路径在本账户已经走通过一次，可以照搬。

### 1.3 AWS Quick

| 项 | 实际值 |
|---|---|
| 订阅 | `lijing-quick`，**Enterprise 版**，认证方式 `IAM_IDENTITY_CENTER` |
| 用户 | 仅 `lijing`（ADMIN_PRO） |
| 组 | 与 Identity Center 同步，`Quick-AdminPro` 只有 `lijing` 一人，Author/Reader 组为空 |

Enterprise 版满足 MCP 连接器的前提。连接器按 Identity Center 组共享的 API（`UpdateActionConnectorPermissions`）可用。

### 1.4 Kiro

| 项 | 实际值 |
|---|---|
| 登录方式 | IAM Identity Center（存在 `Kiro Sign-In`、`QDefaultProfile` 应用） |
| 已分配用户 | 仅 `lijingfz` 分配到 `QDefaultProfile` |
| 配置档数量 | 1 个（`QDefaultProfile`） |

Kiro 用 Identity Center 登录，意味着企业 MCP 注册表治理可用。但只有一个配置档，注册表 URL 对所有 Kiro 用户相同。

---

## 2. 现状对设计的修正

### 2.1 Identity Center SAML 不能传递组（设计文档 13.3 需修正）

查官方文档确认：Identity Center 自定义 SAML 应用的属性映射只支持用户属性（`${user:email}`、`${user:name}`、`${path:enterprise.department}` 等），**没有组成员关系属性**。本账户现有的 `Cognito-QuickDesktop` 也只映射了 email。

修正方案：Cognito Pre Token Generation（V2）Lambda 收到联邦用户后，用 email 调用 `identitystore:GetUserId` → `identitystore:ListGroupMembershipsForMember`，得到 Identity Center 组名，过滤出 `mcp-*` 前缀的组，通过 `groupOverrideDetails.groupsToOverride` 写入 access token 的 `cognito:groups`。下游 L1（AgentCore customClaims）和 L2（MCP Server 角色映射）不变。

本账户是 Identity Center 实例所有者，Lambda 直接调身份库 API 即可。跨账户部署到非管理账户时，需要在管理账户建一个只读角色供 Lambda assume，或退回 Cognito 本地模式。

### 2.2 无法自动化、必须在控制台操作的步骤

| 步骤 | 原因 | 预计耗时 | 自动化程度 |
|---|---|---|---|
| Identity Center 创建自定义 SAML 应用（ACS URL、Audience、属性映射） | `sso-admin` API 和 CloudFormation `AWS::SSO::Application` 都不支持配置 SAML 参数 | 5 分钟 | 部署脚本输出全部待填值；应用创建后，组分配可用 API 完成 |
| Kiro 控制台设置 MCP Registry URL | Kiro 治理设置无公开 API | 2 分钟 | 部署脚本输出 URL |
| Quick 控制台创建 MCP 连接器 | 连接器创建需走 OAuth 授权交互 | 5 分钟 | 创建后的共享用 API 自动完成 |
| Identity Center 新建演示用户（如需） | API 创建的用户无法设置初始密码，需邮件验证 | 每人 2 分钟 | 可改为复用现有用户，见 2.4 |

其余全部由 `make deploy` 完成。

### 2.3 两种身份模式

为同时满足"本账户与 Identity Center / Kiro / Quick 结合"和"换账户一键部署"，部署参数 `IDENTITY_MODE` 支持两种模式：

| 模式 | 适用 | 用户来源 | 手工步骤 |
|---|---|---|---|
| `identity-center`（本账户默认） | 拥有 Identity Center 实例的账户 | Identity Center 用户，经 SAML 联邦进 Cognito | 2.2 表中的四项 |
| `cognito-local`（可移植） | 任何账户 | CDK 创建 Cognito 本地用户 alice/bob/carol/dave | 仅 Quick 连接器创建；Kiro 用注册表或手工 `mcp.json` |

两种模式共用同一套 Aurora、MCP Server、AgentCore 配置，差别只在 Cognito 用户池的 IdP 和 Pre Token Lambda 是否启用。

### 2.4 演示人员与许可

Identity Center 现有 5 个用户都属于演示者本人，建议直接复用为演示角色，不新建用户：

| 演示角色 | Identity Center 用户 | 加入的新组 | Kiro | Quick |
|---|---|---|---|---|
| admin | `lijing`（gmail） | `mcp-admin` | 需分配到 Kiro 配置档 | 已是 ADMIN_PRO |
| sales_analyst | `jing`（jing@example.com） | `mcp-sales-analyst` | 需分配 | 需加入 `Quick-AuthorPro` 或 `Quick-ReaderPro` |
| support | `lijingfz`（lijingfz@example.com） | `mcp-support` | 已分配 | 需加入 `Quick-ReaderPro` |
| 无权限 | `jingamz` | 不加入任何 mcp-* 组 | 可选 | 可选，用于演示 L0 看不到连接器 |

**许可提醒**：把用户分配到 Kiro 配置档会占用 Kiro 席位；加入 Quick-* 组会在首次登录时自动开通 Quick 用户并计费（Reader Pro / Author Pro）。演示结束后可从组中移除。这部分需要你确认。

### 2.5 L0 在本账户的实际粒度

- **Quick**：按 Identity Center 组共享连接器，可以做到 `jingamz` 看不到、其他三人看到。完全符合设计。
- **Kiro**：只有一个配置档 `QDefaultProfile`，所有 Kiro 用户看到同一份注册表。要演示"某些 Kiro 用户看不到"，需要新建第二个 AWS 账户并配置账户级覆盖，超出本 Demo 范围。本 Demo 中 Kiro 侧演示：注册表存在时，用户只能从注册表安装，手写 URL 的服务器被隐藏；无权限用户装了也被 L1 拒绝。

---

## 3. 项目结构

在 `/home/ubuntu/AI-code/whaleTV/` 根目录下：

```
whaleTV/
├── MCP-access-control-design.md      # 设计（已有，Phase 0 修正 13.3）
├── IMPLEMENTATION-PLAN.md            # 本文件
├── README.md                         # 快速开始：make deploy / make destroy
├── Makefile                          # 一键入口
├── .env.example                      # 部署参数模板
├── infra/                            # AWS CDK (Python)
│   ├── app.py
│   ├── cdk.json
│   ├── requirements.txt
│   └── stacks/
│       ├── network_stack.py          # VPC、子网、安全组、端点
│       ├── database_stack.py         # Aurora Serverless v2、Secrets、初始化 Lambda
│       ├── identity_stack.py         # Cognito、组、客户端、SAML IdP、Pre Token Lambda
│       ├── mcp_stack.py              # ECR 镜像、执行角色、AgentCore Runtime、SSM 策略
│       └── registry_stack.py         # S3 + CloudFront 托管 Kiro 注册表 JSON
├── db/
│   ├── schema.sql                    # 建库建表
│   ├── grants.sql                    # 三个 DB 用户与表级 / 列级 GRANT（模板，密码运行时注入）
│   ├── generate_data.py              # Faker 生成 CSV（固定随机种子）
│   ├── seed/                         # 生成的 CSV（gitignore，部署时作为 CDK 资产上传）
│   └── DATABASE-DESIGN.md            # 数据库详细设计
├── lambdas/
│   ├── db_init/                      # 自定义资源：建表、建用户、灌数据
│   └── pre_token/                    # Cognito Pre Token Generation：查 Identity Center 组
├── mcp_server/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── server.py                     # FastMCP 入口
│   ├── auth.py                       # JWT claims → 角色
│   ├── policy.py                     # 角色 → 表/列 策略
│   ├── sql_guard.py                  # sqlglot 解析、校验、改写
│   ├── db.py                         # 按角色的连接池
│   ├── audit.py
│   └── tests/                        # sql_guard 单元测试
├── policy/
│   └── data-policy.json              # L2 策略（部署时写入 SSM）
├── registry/
│   └── template.json                 # Kiro 注册表模板，部署后填入 URL
├── scripts/
│   ├── deploy.sh                     # 预检、bootstrap、generate_data、cdk deploy、后处理
│   ├── destroy.sh                    # cdk destroy、清理 ECR / 日志组
│   ├── postdeploy.py                 # 写 outputs/、分配 Identity Center 组、共享 Quick 连接器
│   ├── test_mcp.py                   # 以各演示用户身份调用 MCP，验证 L1 / L2
│   └── idc_setup.py                  # Identity Center：建组、加成员、分配 SAML 应用
├── outputs/                          # 部署输出（gitignore）
│   ├── kiro-mcp.json                 # 可直接粘贴的 Kiro 配置
│   ├── quick-connector.md            # Quick 控制台待填参数
│   └── idc-saml-app.md               # Identity Center SAML 应用待填参数
└── docs/
    ├── DEMO-SCRIPT.md                # 演示脚本
    └── MANUAL-STEPS.md               # 控制台手工步骤（带截图位）
```

---

## 4. 数据库详细设计

### 4.1 概览

- 引擎：Aurora MySQL 3.x（MySQL 8.0 兼容），Serverless v2，0.5–2 ACU，单 writer，私有子网，不开公网。
- 库名：`ecommerce_demo`，字符集 `utf8mb4`。
- 业务：中文电商（商品、订单、支付、物流、评价、客户、员工）。
- 数据生成：`Faker(zh_CN)`，固定种子 42，覆盖最近 24 个月，订单量按月有季节性波动（11 月、6 月高峰），便于做时间序列类问答。

### 4.2 表结构

| 表 | 主要列 | 行数 | 敏感列 |
|---|---|---|---|
| `customers` | customer_id PK, full_name, email, phone, gender, birth_date, province, city, vip_level(0-3), created_at | 2,000 | full_name, email, phone, birth_date |
| `addresses` | address_id PK, customer_id FK, recipient, phone, province, city, district, street, is_default | 3,000 | recipient, phone, street |
| `categories` | category_id PK, name, parent_id, level | 30 | 无 |
| `products` | product_id PK, sku, name, category_id FK, brand, price, cost_price, stock_qty, status, created_at | 500 | cost_price |
| `suppliers` | supplier_id PK, name, contact_name, contact_phone, province, city, rating | 40 | contact_phone |
| `product_suppliers` | product_id FK, supplier_id FK, purchase_price, lead_days | 600 | purchase_price |
| `orders` | order_id PK, order_no, customer_id FK, address_id FK, status, channel, order_date, total_amount, discount_amount, shipping_fee, pay_amount | 15,000 | 无（关联 customers 才涉及 PII） |
| `order_items` | item_id PK, order_id FK, product_id FK, quantity, unit_price, subtotal | 40,000 | 无 |
| `payments` | payment_id PK, order_id FK, method, amount, status, paid_at, transaction_ref | 15,000 | transaction_ref |
| `shipments` | shipment_id PK, order_id FK, carrier, tracking_no, shipped_at, delivered_at, status | 13,500 | tracking_no |
| `reviews` | review_id PK, order_item_id FK, customer_id FK, product_id FK, rating(1-5), content, created_at | 8,000 | 无 |
| `employees` | employee_id PK, name, email, department, title, hire_date, salary, manager_id | 60 | salary, email |

总计约 97,000 行。建表 SQL 中所有金额用 `DECIMAL(12,2)`，时间用 `DATETIME`，常用查询列建索引（`orders.order_date`、`orders.customer_id`、`order_items.order_id`、`order_items.product_id`、`payments.order_id`）。

状态枚举：
- `orders.status`：created / paid / shipped / delivered / cancelled / refunded
- `orders.channel`：app / web / miniprogram / offline
- `payments.method`：alipay / wechat / card / cod
- `shipments.carrier`：顺丰 / 中通 / 圆通 / 京东物流 / 邮政

### 4.3 数据库用户与权限

三个只读 DB 用户，与 Cognito / Identity Center 组一一对应。密码由 Secrets Manager 生成，`grants.sql` 在初始化 Lambda 中渲染。

| DB 用户 | 对应组 | 表级范围 | 列级限制 |
|---|---|---|---|
| `mcp_admin` | `mcp-admin` | 全部 12 张表 | 无 |
| `mcp_sales_analyst` | `mcp-sales-analyst` | categories, products, orders, order_items, payments, shipments, reviews, customers | `products` 不含 cost_price；`payments` 不含 transaction_ref；`customers` 仅 customer_id, gender, province, city, vip_level, created_at |
| `mcp_support` | `mcp-support` | customers, addresses, orders, order_items, shipments, products, reviews | `customers` 仅 customer_id, full_name, email, phone, vip_level；`orders` 仅 order_id, order_no, customer_id, address_id, status, channel, order_date, pay_amount；`products` 仅 product_id, sku, name, price, status |

三个用户都看不到的表：`mcp_sales_analyst` 看不到 employees / suppliers / product_suppliers / addresses；`mcp_support` 看不到 employees / suppliers / product_suppliers / payments。

GRANT 示例（`grants.sql` 片段）：

```sql
CREATE USER 'mcp_sales_analyst'@'%' IDENTIFIED BY '{{SALES_ANALYST_PASSWORD}}';
GRANT SELECT ON ecommerce_demo.categories  TO 'mcp_sales_analyst'@'%';
GRANT SELECT ON ecommerce_demo.orders      TO 'mcp_sales_analyst'@'%';
GRANT SELECT ON ecommerce_demo.order_items TO 'mcp_sales_analyst'@'%';
GRANT SELECT ON ecommerce_demo.shipments   TO 'mcp_sales_analyst'@'%';
GRANT SELECT ON ecommerce_demo.reviews     TO 'mcp_sales_analyst'@'%';
GRANT SELECT (product_id, sku, name, category_id, brand, price, stock_qty, status, created_at)
      ON ecommerce_demo.products TO 'mcp_sales_analyst'@'%';
GRANT SELECT (payment_id, order_id, method, amount, status, paid_at)
      ON ecommerce_demo.payments TO 'mcp_sales_analyst'@'%';
GRANT SELECT (customer_id, gender, province, city, vip_level, created_at)
      ON ecommerce_demo.customers TO 'mcp_sales_analyst'@'%';
```

应用层策略 `policy/data-policy.json` 与 `grants.sql` 由同一份 YAML（`db/roles.yaml`）生成，避免两处不一致。

### 4.4 演示用问题样例

| 问题 | admin | sales_analyst | support |
|---|---|---|---|
| 近 12 个月每月 GMV 和订单量 | ✅ | ✅ | ❌ orders 缺 total_amount |
| 毛利最高的 10 个商品 | ✅ | ❌ 缺 cost_price | ❌ |
| 订单号 X 的收货人电话和物流单号 | ✅ | ❌ 看不到 addresses | ✅ |
| 各省 VIP 客户数分布 | ✅ | ✅ | ❌ customers 缺 province |
| 各部门平均薪资 | ✅ | ❌ 看不到 employees | ❌ |
| 客户 X 的联系方式 | ✅ | ❌ 缺 email/phone | ✅ |

### 4.5 初始化流程

1. CDK 部署 Aurora，等待 `available`。
2. `db_init` Lambda（VPC 内，Python 3.12 + pymysql，15 分钟超时）作为 CloudFormation 自定义资源触发：
   - 执行 `schema.sql`
   - 从 Secrets Manager 读三个角色密码，渲染并执行 `grants.sql`
   - 从 CDK 资产 S3 桶逐表读取 CSV，每 2,000 行一批 `executemany` 插入，外键顺序：categories → suppliers → products → product_suppliers → customers → addresses → employees → orders → order_items → payments → shipments → reviews
   - 校验每张表 `COUNT(*)` 与预期一致，不一致则失败回滚
3. 删除栈时自定义资源不做清理（整个集群随栈删除）。

预计 97k 行插入在 Lambda 内 1–2 分钟完成。

---

## 5. MCP Server 实施要点

与设计文档第 5 节一致，补充实施细节：

- 基础镜像 `python:3.12-slim`，arm64（AgentCore Runtime 要求 arm64 镜像），CDK `DockerImageAsset` 构建并推 ECR。本机为 x86_64，需 `docker buildx` + QEMU，部署脚本自动检测并启用。
- 工具：`whoami`、`list_tables`、`describe_table`、`run_query`。
- 身份来源：AgentCore Runtime 的 `RequestHeaderConfiguration.RequestHeaderAllowlist` 把 `Authorization` 头放行到容器（CloudFormation 已支持该属性，设计文档第 10 节的待验证项 1 已有正面答案，部署后再实测确认）。
- 角色映射：`cognito:groups` 中按 `mcp-admin > mcp-sales-analyst > mcp-support` 优先级取第一个命中。
- 连接池：每个角色一个 pymysql 连接池（大小 2），密码从 Secrets Manager 读取并缓存 10 分钟。
- SQL 校验：`sqlglot` MySQL dialect；只允许单条 SELECT；展开 `SELECT *` 为允许列；提取所有表引用（含 JOIN、子查询、CTE）和列引用；无法确定来源的列一律拒绝；无 LIMIT 时追加 `LIMIT 200`；设置 `SET SESSION max_execution_time=15000`。
- 审计：JSON 行日志到 CloudWatch，字段同设计第 9 节。

---

## 6. 部署与删除

### 6.1 参数（`.env`）

```
AWS_REGION=us-east-1
PROJECT_PREFIX=whaletv-mcp          # 所有资源名前缀
IDENTITY_MODE=identity-center       # 或 cognito-local
COGNITO_DOMAIN_PREFIX=              # 留空则自动生成 <prefix>-<accountid>
IDC_INSTANCE_ARN=                   # identity-center 模式必填，脚本可自动探测
IDC_IDENTITY_STORE_ID=              # 同上
IDC_SAML_METADATA_URL=              # 手工创建 SAML 应用后回填，二次部署时启用联邦
NAT_GATEWAY=true                    # false 则改用 VPC 端点（省 ~$32/月，多 ~$22/月端点费）
DEMO_USER_PASSWORD=                 # cognito-local 模式的演示用户密码，留空自动生成
```

账户 ID、区域全部从 `CDK_DEFAULT_ACCOUNT` / `CDK_DEFAULT_REGION` 读取，代码中不出现任何硬编码账户信息。全局唯一名称（Cognito 域、S3 桶）用账户 ID 拼接。

### 6.2 一键部署 `make deploy`

```
scripts/deploy.sh
 1. 预检：aws 身份、区域、docker、cdk、python；缺失则报错退出
 2. 若 IDENTITY_MODE=identity-center 且 IDC_* 为空，自动探测 Identity Center 实例
 3. cdk bootstrap（若未 bootstrap）
 4. python db/generate_data.py  → db/seed/*.csv
 5. cdk deploy --all --require-approval never
      Network → Database（含 db_init）→ Identity → Mcp → Registry
 6. scripts/postdeploy.py
      - 读取栈输出
      - identity-center 模式：创建 mcp-* 三个组（若不存在）、按 2.4 表加成员
      - cognito-local 模式：创建 alice/bob/carol/dave 并加组、设永久密码
      - 写 outputs/kiro-mcp.json、quick-connector.md、idc-saml-app.md
      - 生成 Kiro 注册表 JSON 并上传 S3、CloudFront 失效
 7. 打印摘要：MCP URL、Cognito 域、客户端 ID、注册表 URL、下一步手工操作清单
```

首次部署约 20–25 分钟（Aurora 创建约 10 分钟，arm64 镜像交叉构建约 5 分钟）。

identity-center 模式的二次部署：手工创建 SAML 应用后，把元数据 URL 填入 `.env` 的 `IDC_SAML_METADATA_URL`，再次 `make deploy`，CDK 为 Cognito 添加 SAML IdP 并把两个 App Client 的 IdP 切换为 SAML；随后 `postdeploy.py` 调用 `create-application-assignment` 把 mcp-* 组分配到 SAML 应用。

### 6.3 一键删除 `make destroy`

```
scripts/destroy.sh
 1. 可选：撤销 Quick 连接器共享（若 outputs/ 中记录了 connector_id）
 2. cdk destroy --all --force
      Aurora：deletion_protection=false，removal_policy=DESTROY，不留快照
      S3：auto_delete_objects=true
      Cognito：removal_policy=DESTROY（含用户与组）
      ECR：empty_on_delete=true
      CloudWatch 日志组：removal_policy=DESTROY
 3. identity-center 模式：删除 mcp-* 三个 Identity Center 组（可用 --keep-idc-groups 保留）
 4. 提示仍需手工删除的项：Identity Center SAML 应用、Kiro 注册表 URL 设置、Quick 连接器
```

约 10 分钟。删除后账户内不残留计费资源。

### 6.4 跨账户部署检查清单

| 条件 | cognito-local | identity-center |
|---|---|---|
| 任意 AWS 账户 | ✅ | 需拥有或被委派 Identity Center 管理 |
| 区域 | 任何支持 AgentCore Runtime 和 Aurora Serverless v2 的区域 | 同左，且 Identity Center 实例所在区域需可达 |
| Quick | 需 Enterprise 订阅才能用 MCP 连接器 | 同左，且 Quick 认证方式为 Identity Center |
| Kiro | 任意登录方式可手工配置；注册表治理需 Identity Center 登录 | 同左 |
| 手工步骤 | Quick 连接器创建 | Quick 连接器创建、SAML 应用、Kiro 注册表 URL |

### 6.5 成本估算（us-east-1，演示期间持续运行）

| 资源 | 月费用 |
|---|---|
| Aurora Serverless v2 0.5 ACU 常驻 | ~$43 |
| NAT Gateway（可关） | ~$32 + 流量 |
| AgentCore Runtime | 按调用计费，演示量级 < $5 |
| Cognito、Secrets Manager（4 个）、SSM、S3、CloudFront、Lambda | < $5 |
| 合计 | ~$80–90/月；不演示时 `make destroy`，重建 25 分钟 |

---

## 7. 客户端接入实施

### 7.1 Kiro（本机 kiro-cli 3.8.2 / Kiro IDE）

- `outputs/kiro-mcp.json` 直接合并进 `~/.kiro/settings/mcp.json`，含 `url`、`oauth.clientId`、`oauth.redirectUri=http://localhost:7778/oauth/callback`、`oauthScopes`。
- identity-center 模式下，浏览器登录会跳到 Cognito 托管页，再跳到 Identity Center 登录页；用哪个 Identity Center 用户登录决定角色。
- L0：管理员在 Kiro 控制台把 `QDefaultProfile` 的 MCP Registry URL 设为 CloudFront 地址。生效后 Kiro 面板出现 `whaletv-ecommerce-db`，手写的同名以外服务器被隐藏。
- 待实测：注册表条目能否直接携带 `oauth.clientId`。若不能，用户在 `mcp.json` 用 `{"type":"registry","oauth":{...}}` 覆盖；`outputs/kiro-mcp.json` 同时给出两种写法。

### 7.2 AWS Quick

- 管理员（`lijing`）在 Quick 控制台创建 MCP 连接器，认证选 **User authentication (OAuth)**，参数全部来自 `outputs/quick-connector.md`。Quick 页面显示的 Redirect URL 需回填到 `.env` 的 `QUICK_REDIRECT_URL`，再 `make deploy` 一次写入 Cognito `quick-client` 的回调列表（或 `postdeploy.py --add-quick-redirect <url>` 单独执行，不重跑 CDK）。
- 创建完成后 `postdeploy.py --share-quick-connector <connector-id>` 调用 `UpdateActionConnectorPermissions` 把连接器共享给 `mcp-admin`、`mcp-sales-analyst`、`mcp-support` 三个组。
- 演示用户首次登录 Quick 需在相应 Quick-* 组中（见 2.4）。

### 7.3 自动化验证 `scripts/test_mcp.py`

不依赖 Kiro 或 Quick，直接验证 L1 / L2：

- cognito-local 模式：用 `USER_PASSWORD_AUTH` 为 alice/bob/carol/dave 取 token。
- identity-center 模式：无法脚本化登录 Identity Center，改为读取环境变量中手工获取的 token，或用 cognito-local 的测试用户池并行验证。
- 对每个用户：`tools/list`、`whoami`、`list_tables`、4.4 表中的 6 个问题对应的 SQL，断言允许 / 拒绝结果与预期一致。
- 对无权限用户：断言 HTTP 401/403，`tools/list` 失败。

---

## 8. 对设计文档的修订（Phase 0 执行）

| 位置 | 修订 |
|---|---|
| 3.1 可选联邦、13.3 | SAML 断言不带组；改为 Pre Token Lambda 查 Identity Store API |
| 4.1 / 8.1 | WhaleTV 示例表替换为第 4 节电商模型；角色由 2 个改为 3 个 |
| 5.2 / 10 | 待验证项 1 更新：CloudFormation `RequestHeaderAllowlist` 可配置，待部署后实测 |
| 13.5 | 本账户只有一个 Kiro 配置档，注明 Kiro 侧 L0 粒度限制 |

---

## 9. 执行阶段

| 阶段 | 内容 | 产出 | 验收 |
|---|---|---|---|
| 0 修订与骨架 | 修订设计文档；建项目目录、Makefile、.env.example、README；CDK app 骨架 | 目录结构可 `cdk synth` | `cdk synth` 无错 |
| 1 网络 + 数据库 | NetworkStack、DatabaseStack、schema.sql、roles.yaml → grants.sql、generate_data.py、db_init Lambda、DATABASE-DESIGN.md | Aurora 建好并灌数据 | 用 db_init 日志核对 12 张表行数；用三个 DB 用户各执行一条越权 SQL 得到 1142/1143 错误 |
| 2 身份 | IdentityStack（cognito-local 全量 + identity-center 可选 SAML/Pre Token Lambda）、idc_setup.py | 用户池、组、两个客户端、演示用户 | alice 取 token 后 `cognito:groups` 含 mcp-admin；carol 不含任何 mcp-* |
| 3 MCP Server | 四个工具、sql_guard + 单元测试、Dockerfile、本地用 MCP Inspector 联调（本地连 Aurora 需 SSM 端口转发或临时堡垒，改为本地 MySQL 容器 + 同一 schema） | 镜像可构建，单测通过 | 20 条 SQL 用例全部按预期允许/拒绝/改写 |
| 4 AgentCore 部署 | McpStack：ECR、执行角色、Runtime（MCP 协议、JWT authorizer、VPC、header allowlist）、SSM 策略 | Runtime READY | `test_mcp.py` 全部断言通过（cognito-local） |
| 5 L0 注册表 + 一键脚本 | RegistryStack、deploy.sh、destroy.sh、postdeploy.py、outputs 生成 | `make deploy` / `make destroy` 跑通 | 在当前账户完整跑一次 destroy → deploy，无残留、无手工干预 |
| 6 Identity Center 联邦 | 手工创建 SAML 应用（我给出参数，你在控制台操作）；二次部署启用联邦；组分配 | Identity Center 用户可登录并取到带组的 token | 用 `lijing` 登录 Kiro 连 MCP，`whoami` 返回 admin |
| 7 Kiro + Quick 接入 | Kiro 注册表 URL 设置；Quick 连接器创建与共享；DEMO-SCRIPT.md、MANUAL-STEPS.md | 端到端演示可执行 | 三个角色在 Kiro 和 Quick 各完成 4.4 表中一次允许、一次拒绝 |

阶段 0–5 全部可以由我独立完成并在当前账户验证。阶段 6、7 需要你在控制台操作共约 15 分钟，我提供逐步参数。

---

## 10. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| AgentCore Runtime 不把 `Authorization` 头转发到容器 | L2 拿不到用户身份 | 已确认 CloudFormation 有 `RequestHeaderAllowlist`；若实测仍不通，改为 Runtime 前置 AgentCore Gateway |
| Cognito 拒绝 Quick 的 RFC 8707 `resource` 参数 | Quick 无法完成 OAuth | Cognito 通常忽略未知参数；若失败，加一层 API Gateway + Lambda 的 OAuth 代理去掉该参数 |
| Kiro 注册表 JSON 不支持携带 OAuth 配置 | 用户需手工补 clientId | 注册表只给 URL，`outputs/kiro-mcp.json` 提供覆盖写法 |
| Pre Token Lambda 调 Identity Store 增加登录延迟 | 每次登录多 200–500 ms | 可接受；加 DynamoDB 缓存可降到 <50 ms，Demo 不做 |
| arm64 交叉构建失败 | 镜像推不上去 | 改用 AgentCore 直接代码部署（zip + CodeConfiguration），CloudFormation 已支持 |
| Quick / Kiro 许可费用 | 加入组即计费 | 演示前加入、演示后移出，脚本提供 `--remove-demo-users` |

---

## 11. 需要你确认的决策

1. **身份模式**：本账户用 `identity-center` 模式，并同时保留 `cognito-local` 作为可移植模式。两者都实现。（建议：是）
2. **演示人员**：复用 2.4 表中的 4 个现有 Identity Center 用户，不新建用户。（建议：是）
3. **许可占用**：允许把 `lijing`、`jing` 分配到 Kiro 配置档，把 `jing`、`lijingfz` 加入 Quick-* 组。（需要你确认，涉及费用）
4. **角色数量**：3 个数据角色（admin / sales_analyst / support）+ 1 个无权限用户。（建议：是）
5. **数据模型**：第 4 节的电商 12 张表、约 97k 行。（建议：是）
6. **NAT Gateway**：默认开启，简单可靠，约 $32/月；可改 VPC 端点。（建议：开启）
7. **项目位置**：`whaleTV/` 根目录按第 3 节组织。（建议：是）
8. **Kiro 侧 L0**：接受本账户单配置档的限制，不新建第二个账户。（建议：接受）

确认后从阶段 0 开始执行。


---

## 12. 实施记录（2026-12-07）

| 阶段 | 结果 |
|---|---|
| 0 | 设计文档 v0.3；项目骨架、Makefile、.env.example、README |
| 1 | Aurora MySQL 3.10.4 Serverless v2，12 表 83,268 行由 `db_init` Lambda 在栈内导入并校验；三个 DB 用户列级 GRANT 生效（本地 Docker 与云端均验证 1142/1143） |
| 2 | Cognito 用户池、3 组、kiro-client / quick-client、Pre Token V2 Lambda；Identity Center 已创建 `mcp-admin/mcp-sales-analyst/mcp-support` 并加入 lijing / jing / lijingfz |
| 3 | MCP Server 4 个工具；sql_guard 29 个单元测试通过；本地端到端 4 用户 × 8 用例全部通过 |
| 4 | AgentCore Runtime（VPC 模式、JWT Authorizer 含 `cognito:groups` 规则、`Authorization` 头转发）部署成功；`make test-aws` 全部通过；无组用户在 AgentCore 层被 401 拒绝 |
| 5 | `make deploy` / `make destroy` 各完整跑通一次；Kiro 注册表 JSON 经 CloudFront 可访问；`outputs/` 生成全部待填参数 |

### 验证通过的事实（原待验证项）

- AgentCore Runtime 把 `Authorization` 头转发到容器：**成立**（`RequestHeaderAllowlist`）。
- AgentCore 对外发布 RFC 9728 资源元数据并在 401 的 `WWW-Authenticate` 中携带 `resource_metadata` 与 `scope`：**成立**，Kiro / Quick 可自动发现 Cognito。
- 两道防线独立：在 SSM 把 sales_analyst 放宽到 `cost_price` 后，MySQL 返回 1143：**成立**。
- Cognito Pre Token V2 可为 `USER_PASSWORD_AUTH` 令牌补 resource-server scope：**成立**（测试脚本依赖此点）。

### 过程中修正的问题

| 问题 | 处理 |
|---|---|
| AgentCore VPC 模式只支持特定 AZ ID（us-east-1 为 use1-az1/az2/az4），首次部署选到 use1-az6 失败 | 新增 `infra/az.py`，按账户的 AZ ID 映射选择子网；可用 `AGENTCORE_AZS` 覆盖 |
| 执行角色缺 `logs:PutResourcePolicy` | 按官方执行角色模板补齐 |
| SSM 标准参数 4 KB 不够放策略 | 使用 Advanced 层（8 KB），JSON 压缩存储 |
| x86 构建机无法构建 arm64 镜像 | `deploy.sh` 自动安装 QEMU binfmt |
| support 角色需要 `orders.address_id` 才能关联地址 | `roles.yaml` 补列 |
| CDK CLI 2.1128 与 aws-cdk-lib 2.278 不兼容 | 升级 CLI 到 2.1149 |
| Identity Center SAML 属性写成 `${user:subjectId}`，登录报 "Bad input" | 正确为 `${user:subject}`，文档已改 |
| 联邦用户的 access token 没有 `cognito:groups`（`groupOverrideDetails` 未生效），AgentCore 返回 401 | Pre Token Lambda 改写自定义 claim `mcp_groups`（`claimsToAddOrOverride`），AgentCore 授权规则与 MCP Server 改读该 claim；联邦用户 lijing 实测 `whoami` 返回 admin |
| Kiro CLI 在 EC2 上，浏览器在笔记本，OAuth 回调到不了 Kiro | SSH `-L 7778:localhost:7778` 端口转发，已写入 MANUAL-STEPS |

### 待手工完成（阶段 6、7）

1. Identity Center 创建 SAML 应用 → 回填 `.env` → `make deploy`（`docs/MANUAL-STEPS.md` A）。
2. Kiro 控制台设置 MCP Registry URL（B）；把 `lijing`、`jing` 分配到 Kiro 应用。
3. Quick 创建连接器 → `make share-quick CONNECTOR_ID=...`（C）；把 `jing`、`lijingfz` 加入 `Quick-ReaderPro`（D）。
