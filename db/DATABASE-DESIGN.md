# 数据库详细设计：`ecommerce_demo`

Aurora MySQL Serverless v2（MySQL 8.0 兼容，引擎 3.10.x），us-east-1，私有子网，不开公网。
字符集 `utf8mb4`，金额 `DECIMAL(12,2)`，时间 `DATETIME`。数据由 `db/generate_data.py` 用固定种子 42 生成，
每次部署得到完全相同的数据；`lambdas/db_init` 在部署时校验每张表的行数与 `db/seed/manifest.json` 一致。

## 1. 实体关系

```
 categories ──< products >── product_suppliers >── suppliers
                   │
                   │            customers ──< addresses
                   │                │             │
                   │                └──< orders >─┘
                   │                       │
                   └──────< order_items >──┤
                              │            ├──< payments
                              │            └──< shipments
                              └──< reviews
 employees（独立，自引用 manager_id）
```

未声明外键约束（演示数据，便于按任意顺序重载）；关联列均建索引。

## 2. 表定义

### categories（商品分类，33 行）
| 列 | 类型 | 说明 |
|---|---|---|
| category_id | INT PK | |
| name | VARCHAR(50) | 分类名 |
| parent_id | INT NULL | 父分类；一级分类为 NULL |
| level | TINYINT | 1 一级 / 2 二级 |

6 个一级分类（手机数码、家用电器、服饰鞋包、美妆个护、食品生鲜、家居家装），27 个二级分类。

### suppliers（供应商，40 行）
| 列 | 类型 | 说明 |
|---|---|---|
| supplier_id | INT PK | |
| name | VARCHAR(100) | |
| contact_name | VARCHAR(50) | |
| contact_phone | VARCHAR(20) | **敏感** |
| province / city | VARCHAR | |
| rating | DECIMAL(2,1) | 3.0–5.0 |

### products（商品，500 行）
| 列 | 类型 | 说明 |
|---|---|---|
| product_id | INT PK | |
| sku | VARCHAR(30) UNIQUE | `SKU000001` |
| name | VARCHAR(120) | 品牌 + 系列 |
| category_id | INT | 二级分类 |
| brand | VARCHAR(50) | |
| price | DECIMAL(12,2) | 售价 |
| cost_price | DECIMAL(12,2) | **敏感**，售价的 45%–80% |
| stock_qty | INT | |
| status | VARCHAR(10) | on_sale（90%）/ off_shelf |
| created_at | DATETIME | |

### product_suppliers（商品供应关系，623 行）
| 列 | 类型 | 说明 |
|---|---|---|
| product_id, supplier_id | PK | |
| purchase_price | DECIMAL(12,2) | **敏感** |
| lead_days | SMALLINT | 供货周期 |

### customers（客户，2,000 行）
| 列 | 类型 | 说明 |
|---|---|---|
| customer_id | INT PK | |
| full_name | VARCHAR(50) | **PII** |
| email | VARCHAR(100) | **PII** |
| phone | VARCHAR(20) | **PII** |
| gender | CHAR(1) | M / F |
| birth_date | DATE | **PII** |
| province / city | VARCHAR | 13 个省份，广东、浙江、江苏权重最高 |
| vip_level | TINYINT | 0 普通 55% / 1 银 25% / 2 金 14% / 3 钻石 6% |
| created_at | DATETIME | 注册时间 |

### addresses（收货地址，3,417 行）
| 列 | 类型 | 说明 |
|---|---|---|
| address_id | INT PK | |
| customer_id | INT | 每客户 1–3 个 |
| recipient / phone / street | VARCHAR | **PII** |
| province / city / district | VARCHAR | |
| is_default | TINYINT(1) | |

### employees（员工，60 行）
| 列 | 类型 | 说明 |
|---|---|---|
| employee_id | INT PK | |
| name | VARCHAR(50) | |
| email | VARCHAR(100) | **敏感** |
| department | VARCHAR(30) | 销售 18 / 客服 14 / 运营 10 / 技术 8 / 财务 4 / 人事 3 / 管理 3 |
| title | VARCHAR(50) | |
| hire_date | DATE | |
| salary | DECIMAL(12,2) | **敏感**，月薪 |
| manager_id | INT NULL | 部门总监为 NULL |

### orders（订单，15,000 行）
| 列 | 类型 | 说明 |
|---|---|---|
| order_id | INT PK | |
| order_no | VARCHAR(30) UNIQUE | `SO` + 日期 + 6 位序号 |
| customer_id | INT | VIP 等级越高下单越多 |
| address_id | INT | |
| status | VARCHAR(12) | delivered 70% / shipped 8 / paid 6 / created 4 / cancelled 7 / refunded 5 |
| channel | VARCHAR(12) | app 55% / web 20 / miniprogram 20 / offline 5 |
| order_date | DATETIME | 2024-01 ~ 2025-12，6 月和 11 月为峰值 |
| total_amount | DECIMAL(12,2) | 商品总额 |
| discount_amount | DECIMAL(12,2) | 0 / 5% / 10% / 15% |
| shipping_fee | DECIMAL(12,2) | 满 99 免运费，否则 10 |
| pay_amount | DECIMAL(12,2) | total − discount + shipping |

索引：customer_id、order_date、status。

### order_items（订单明细，25,117 行）
| 列 | 类型 | 说明 |
|---|---|---|
| item_id | INT PK | |
| order_id / product_id | INT | |
| quantity | INT | 1–3 |
| unit_price | DECIMAL(12,2) | 成交价（可能有 5%–15% 折扣） |
| subtotal | DECIMAL(12,2) | |

### payments（支付，14,411 行）
| 列 | 类型 | 说明 |
|---|---|---|
| payment_id | INT PK | |
| order_id | INT | status=created 的订单无支付记录 |
| method | VARCHAR(10) | alipay 40% / wechat 45% / card 12% / cod 3% |
| amount | DECIMAL(12,2) | |
| status | VARCHAR(10) | success / failed / refunded |
| paid_at | DATETIME NULL | |
| transaction_ref | VARCHAR(40) | **敏感**，第三方流水号 |

### shipments（物流，12,376 行）
| 列 | 类型 | 说明 |
|---|---|---|
| shipment_id | INT PK | |
| order_id | INT | 仅 shipped / delivered / refunded 订单 |
| carrier | VARCHAR(20) | 顺丰 / 中通 / 圆通 / 京东物流 / 邮政 |
| tracking_no | VARCHAR(30) | |
| shipped_at | DATETIME | 下单后 6–48 小时 |
| delivered_at | DATETIME NULL | 发货后 1–6 天 |
| status | VARCHAR(12) | in_transit / delivered / returned |

### reviews（评价，9,691 行）
| 列 | 类型 | 说明 |
|---|---|---|
| review_id | INT PK | |
| order_item_id / customer_id / product_id | INT | 55% 的已送达明细有评价 |
| rating | TINYINT | 5★55% / 4★25% / 3★10% / 2★6% / 1★4% |
| content | VARCHAR(500) | 中文短评 |
| created_at | DATETIME | |

合计 83,268 行。

## 3. 数据库用户与权限（L2 兜底）

三个只读用户，由 `db/roles.yaml` 经 `db/render.py` 生成 `db/grants.sql`，密码由 Secrets Manager 生成并在部署时注入。
同一份 `roles.yaml` 还生成 MCP Server 的应用层策略 `policy/data-policy.json`，两处不会不一致。

| DB 用户 | Cognito / Identity Center 组 | Secrets Manager |
|---|---|---|
| `mcp_admin` | `mcp-admin` | `<prefix>/db/admin` |
| `mcp_sales_analyst` | `mcp-sales-analyst` | `<prefix>/db/sales-analyst` |
| `mcp_support` | `mcp-support` | `<prefix>/db/support` |

### 权限矩阵

| 表 | admin | sales_analyst | support |
|---|---|---|---|
| categories | 全部 | 全部 | — |
| suppliers | 全部 | — | — |
| products | 全部 | 不含 **cost_price** | 仅 product_id, sku, name, price, status |
| product_suppliers | 全部 | — | — |
| customers | 全部 | 仅 customer_id, gender, province, city, vip_level, created_at（无 PII） | 仅 customer_id, full_name, email, phone, vip_level（有联系方式，无地域/生日） |
| addresses | 全部 | — | 全部 |
| employees | 全部 | — | — |
| orders | 全部 | 全部 | 仅 order_id, order_no, customer_id, address_id, status, channel, order_date, pay_amount（无 total/discount/shipping） |
| order_items | 全部 | 全部 | 全部 |
| payments | 全部 | 不含 **transaction_ref** | — |
| shipments | 全部 | 全部 | 全部 |
| reviews | 全部 | 全部 | 全部 |

列级授权示例（`grants.sql` 生成结果）：

```sql
GRANT SELECT (product_id, sku, name, category_id, brand, price, stock_qty, status, created_at)
      ON ecommerce_demo.products TO 'mcp_sales_analyst'@'%';
GRANT SELECT (customer_id, full_name, email, phone, vip_level)
      ON ecommerce_demo.customers TO 'mcp_support'@'%';
```

效果：

- `SHOW TABLES` 只列出该用户有权限的表。
- 查询无权限的表 → MySQL 错误 1142；查询无权限的列 → 错误 1143。即使 MCP 应用层校验被绕过，数据库仍拒绝。
- 三个用户均无写权限，`UPDATE/DELETE/INSERT` 返回 1142。

## 4. 演示问题与各角色预期

| 问题 | admin | sales_analyst | support |
|---|---|---|---|
| 近 12 个月每月 GMV（total_amount）和订单量 | ✅ | ✅ | ❌ 缺 total_amount |
| 毛利最高的 10 个商品 | ✅ | ❌ 缺 cost_price | ❌ |
| 订单 SO20250605000001 的收货人电话和运单号 | ✅ | ❌ 看不到 addresses | ✅ |
| 各省 VIP 客户数分布 | ✅ | ✅ | ❌ 缺 province |
| 各部门平均薪资 | ✅ | ❌ 看不到 employees | ❌ |
| 客户 1 的联系方式 | ✅ | ❌ 缺 email / phone | ✅ |
| `SELECT * FROM customers` | 10 列 | 自动裁为 6 列 | 自动裁为 5 列 |

`scripts/test_mcp.py` 对以上用例逐一断言。

## 5. 初始化流程（`lambdas/db_init`）

1. CDK 创建集群后触发自定义资源 `Custom::AuroraInit`（Lambda 在 VPC 内，15 分钟超时）。
2. 执行 `schema.sql`（全部 `IF NOT EXISTS`，可重复执行）。
3. 从 S3 资产下载 `db/seed/*.csv`，按 `manifest.load_order` 逐表 `TRUNCATE` + 每 2,000 行 `executemany` 插入；行数与 manifest 不符则失败回滚。
4. 读取三个角色的 Secrets Manager 密码，渲染并执行 `grants.sql`（`DROP USER IF EXISTS` + `CREATE USER` + `GRANT`，可重复执行）。
5. 再次部署时：schema 和 grants 总是重跑；只有 seed 资产哈希变化（`make deploy --regen` 或改了生成脚本）才重载数据。

本地开发：`make local-db` 用 Docker MySQL 8.4 跑同一套 schema / 数据 / grants，角色密码固定为 `local_<role>_pw`。
