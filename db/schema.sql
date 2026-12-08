-- ecommerce_demo schema. Executed by lambdas/db_init on first deploy.
-- Statements are split on ';' by the loader; keep one statement per block.

CREATE DATABASE IF NOT EXISTS ecommerce_demo
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE ecommerce_demo;

CREATE TABLE IF NOT EXISTS categories (
  category_id   INT          NOT NULL PRIMARY KEY,
  name          VARCHAR(50)  NOT NULL COMMENT '分类名称',
  parent_id     INT          NULL     COMMENT '父分类，NULL 为一级分类',
  level         TINYINT      NOT NULL COMMENT '1 一级 2 二级',
  INDEX idx_parent (parent_id)
) COMMENT='商品分类';

CREATE TABLE IF NOT EXISTS suppliers (
  supplier_id   INT          NOT NULL PRIMARY KEY,
  name          VARCHAR(100) NOT NULL COMMENT '供应商名称',
  contact_name  VARCHAR(50)  NOT NULL COMMENT '联系人',
  contact_phone VARCHAR(20)  NOT NULL COMMENT '联系电话（敏感）',
  province      VARCHAR(20)  NOT NULL,
  city          VARCHAR(30)  NOT NULL,
  rating        DECIMAL(2,1) NOT NULL COMMENT '评级 1.0-5.0'
) COMMENT='供应商';

CREATE TABLE IF NOT EXISTS products (
  product_id    INT           NOT NULL PRIMARY KEY,
  sku           VARCHAR(30)   NOT NULL UNIQUE COMMENT 'SKU 编码',
  name          VARCHAR(120)  NOT NULL COMMENT '商品名称',
  category_id   INT           NOT NULL,
  brand         VARCHAR(50)   NOT NULL COMMENT '品牌',
  price         DECIMAL(12,2) NOT NULL COMMENT '售价',
  cost_price    DECIMAL(12,2) NOT NULL COMMENT '成本价（敏感）',
  stock_qty     INT           NOT NULL COMMENT '库存',
  status        VARCHAR(10)   NOT NULL COMMENT 'on_sale / off_shelf',
  created_at    DATETIME      NOT NULL,
  INDEX idx_category (category_id),
  INDEX idx_brand (brand)
) COMMENT='商品';

CREATE TABLE IF NOT EXISTS product_suppliers (
  product_id     INT           NOT NULL,
  supplier_id    INT           NOT NULL,
  purchase_price DECIMAL(12,2) NOT NULL COMMENT '采购价（敏感）',
  lead_days      SMALLINT      NOT NULL COMMENT '供货周期（天）',
  PRIMARY KEY (product_id, supplier_id)
) COMMENT='商品供应关系';

CREATE TABLE IF NOT EXISTS customers (
  customer_id   INT          NOT NULL PRIMARY KEY,
  full_name     VARCHAR(50)  NOT NULL COMMENT '姓名（PII）',
  email         VARCHAR(100) NOT NULL COMMENT '邮箱（PII）',
  phone         VARCHAR(20)  NOT NULL COMMENT '手机（PII）',
  gender        CHAR(1)      NOT NULL COMMENT 'M / F',
  birth_date    DATE         NOT NULL COMMENT '出生日期（PII）',
  province      VARCHAR(20)  NOT NULL,
  city          VARCHAR(30)  NOT NULL,
  vip_level     TINYINT      NOT NULL COMMENT '0 普通 1 银 2 金 3 钻石',
  created_at    DATETIME     NOT NULL COMMENT '注册时间',
  INDEX idx_province (province),
  INDEX idx_vip (vip_level)
) COMMENT='客户';

CREATE TABLE IF NOT EXISTS addresses (
  address_id    INT          NOT NULL PRIMARY KEY,
  customer_id   INT          NOT NULL,
  recipient     VARCHAR(50)  NOT NULL COMMENT '收货人（PII）',
  phone         VARCHAR(20)  NOT NULL COMMENT '收货电话（PII）',
  province      VARCHAR(20)  NOT NULL,
  city          VARCHAR(30)  NOT NULL,
  district      VARCHAR(30)  NOT NULL,
  street        VARCHAR(120) NOT NULL COMMENT '详细地址（PII）',
  is_default    TINYINT(1)   NOT NULL,
  INDEX idx_customer (customer_id)
) COMMENT='收货地址';

CREATE TABLE IF NOT EXISTS employees (
  employee_id   INT           NOT NULL PRIMARY KEY,
  name          VARCHAR(50)   NOT NULL,
  email         VARCHAR(100)  NOT NULL COMMENT '工作邮箱（敏感）',
  department    VARCHAR(30)   NOT NULL COMMENT '部门',
  title         VARCHAR(50)   NOT NULL COMMENT '职位',
  hire_date     DATE          NOT NULL,
  salary        DECIMAL(12,2) NOT NULL COMMENT '月薪（敏感）',
  manager_id    INT           NULL,
  INDEX idx_department (department)
) COMMENT='员工';

CREATE TABLE IF NOT EXISTS orders (
  order_id        INT           NOT NULL PRIMARY KEY,
  order_no        VARCHAR(30)   NOT NULL UNIQUE COMMENT '订单号',
  customer_id     INT           NOT NULL,
  address_id      INT           NOT NULL,
  status          VARCHAR(12)   NOT NULL COMMENT 'created/paid/shipped/delivered/cancelled/refunded',
  channel         VARCHAR(12)   NOT NULL COMMENT 'app/web/miniprogram/offline',
  order_date      DATETIME      NOT NULL,
  total_amount    DECIMAL(12,2) NOT NULL COMMENT '商品总额',
  discount_amount DECIMAL(12,2) NOT NULL COMMENT '优惠金额',
  shipping_fee    DECIMAL(12,2) NOT NULL COMMENT '运费',
  pay_amount      DECIMAL(12,2) NOT NULL COMMENT '实付金额',
  INDEX idx_customer (customer_id),
  INDEX idx_order_date (order_date),
  INDEX idx_status (status)
) COMMENT='订单';

CREATE TABLE IF NOT EXISTS order_items (
  item_id       INT           NOT NULL PRIMARY KEY,
  order_id      INT           NOT NULL,
  product_id    INT           NOT NULL,
  quantity      INT           NOT NULL,
  unit_price    DECIMAL(12,2) NOT NULL COMMENT '成交单价',
  subtotal      DECIMAL(12,2) NOT NULL,
  INDEX idx_order (order_id),
  INDEX idx_product (product_id)
) COMMENT='订单明细';

CREATE TABLE IF NOT EXISTS payments (
  payment_id      INT           NOT NULL PRIMARY KEY,
  order_id        INT           NOT NULL,
  method          VARCHAR(10)   NOT NULL COMMENT 'alipay/wechat/card/cod',
  amount          DECIMAL(12,2) NOT NULL,
  status          VARCHAR(10)   NOT NULL COMMENT 'success/failed/refunded',
  paid_at         DATETIME      NULL,
  transaction_ref VARCHAR(40)   NOT NULL COMMENT '第三方流水号（敏感）',
  INDEX idx_order (order_id),
  INDEX idx_paid_at (paid_at)
) COMMENT='支付';

CREATE TABLE IF NOT EXISTS shipments (
  shipment_id   INT          NOT NULL PRIMARY KEY,
  order_id      INT          NOT NULL,
  carrier       VARCHAR(20)  NOT NULL COMMENT '承运商',
  tracking_no   VARCHAR(30)  NOT NULL COMMENT '运单号',
  shipped_at    DATETIME     NOT NULL,
  delivered_at  DATETIME     NULL,
  status        VARCHAR(12)  NOT NULL COMMENT 'in_transit/delivered/returned',
  INDEX idx_order (order_id),
  INDEX idx_carrier (carrier)
) COMMENT='物流';

CREATE TABLE IF NOT EXISTS reviews (
  review_id      INT          NOT NULL PRIMARY KEY,
  order_item_id  INT          NOT NULL,
  customer_id    INT          NOT NULL,
  product_id     INT          NOT NULL,
  rating         TINYINT      NOT NULL COMMENT '1-5',
  content        VARCHAR(500) NOT NULL,
  created_at     DATETIME     NOT NULL,
  INDEX idx_product (product_id),
  INDEX idx_rating (rating)
) COMMENT='商品评价';
