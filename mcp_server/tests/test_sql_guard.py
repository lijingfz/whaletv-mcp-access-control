"""Unit tests for sql_guard against the real generated policy."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mcp_server"))

from policy import Policy  # noqa: E402
from sql_guard import AccessDenied, InvalidQuery, guard  # noqa: E402

POLICY = Policy(json.loads((ROOT / "policy" / "data-policy.json").read_text(encoding="utf-8")))
DB = POLICY.database
ADMIN = POLICY.roles["admin"]
SALES = POLICY.roles["sales_analyst"]
SUPPORT = POLICY.roles["support"]


def ok(sql, role):
    return guard(sql, role, DB)


def denied(sql, role, match=None):
    with pytest.raises(AccessDenied, match=match):
        guard(sql, role, DB)


def invalid(sql, role, match=None):
    with pytest.raises(InvalidQuery, match=match):
        guard(sql, role, DB)


# --- allowed -------------------------------------------------------------------------

def test_admin_sees_everything():
    r = ok("SELECT e.department, AVG(e.salary) FROM employees e GROUP BY e.department", ADMIN)
    assert r.tables == ["employees"] and "salary" in r.columns["employees"]


def test_monthly_gmv_sales_analyst():
    r = ok("""SELECT DATE_FORMAT(order_date, '%Y-%m') AS ym, COUNT(*) AS orders, SUM(pay_amount) AS gmv
              FROM orders WHERE status NOT IN ('cancelled','refunded') GROUP BY ym ORDER BY ym""", SALES)
    assert "LIMIT 200" in r.sql and r.limit_added


def test_join_products_sales_analyst():
    r = ok("""SELECT p.name, SUM(oi.subtotal) s FROM order_items oi JOIN products p ON p.product_id = oi.product_id
              GROUP BY p.name ORDER BY s DESC LIMIT 10""", SALES)
    assert set(r.tables) == {"order_items", "products"} and not r.limit_added


def test_star_is_expanded_to_visible_columns():
    r = ok("SELECT * FROM customers LIMIT 5", SALES)
    assert r.star_expanded
    assert "email" not in r.sql and "phone" not in r.sql and "province" in r.sql


def test_support_can_see_contact_info():
    r = ok("SELECT c.full_name, c.phone, a.street FROM customers c JOIN addresses a ON a.customer_id=c.customer_id WHERE c.customer_id=1", SUPPORT)
    assert set(r.tables) == {"customers", "addresses"}


def test_cte_and_subquery():
    r = ok("""WITH top AS (SELECT product_id, SUM(quantity) q FROM order_items GROUP BY product_id)
              SELECT p.name, t.q FROM top t JOIN products p ON p.product_id = t.product_id
              WHERE t.q > (SELECT AVG(quantity) FROM order_items) ORDER BY t.q DESC LIMIT 5""", SALES)
    assert set(r.tables) == {"order_items", "products"}


def test_union():
    r = ok("SELECT order_id FROM orders WHERE status='paid' UNION SELECT order_id FROM shipments WHERE status='returned'", SALES)
    assert "LIMIT" in r.sql


def test_schema_qualifier_stripped():
    r = ok(f"SELECT order_id FROM {DB}.orders LIMIT 1", SUPPORT)
    assert f"{DB}." not in r.sql


def test_oversized_limit_clamped():
    r = ok("SELECT order_id FROM orders LIMIT 99999", SALES)
    assert "LIMIT 1000" in r.sql and r.limit_added


# --- denied (L2 policy) -----------------------------------------------------------------

def test_sales_cannot_see_cost_price():
    denied("SELECT name, price - cost_price AS margin FROM products", SALES, "cost_price")


def test_sales_cannot_see_employees():
    denied("SELECT department, AVG(salary) FROM employees GROUP BY department", SALES, "employees")


def test_sales_cannot_see_customer_pii():
    denied("SELECT c.full_name, c.email FROM customers c", SALES, "full_name|email")


def test_support_cannot_see_order_amounts():
    denied("SELECT order_id, total_amount, discount_amount FROM orders", SUPPORT, "total_amount|discount_amount")


def test_support_cannot_see_payments():
    denied("SELECT * FROM payments", SUPPORT, "payments")


def test_support_cannot_see_customer_province():
    denied("SELECT province, COUNT(*) FROM customers GROUP BY province", SUPPORT, "province")


def test_hidden_column_through_join_alias():
    denied("SELECT o.order_id, c.birth_date FROM orders o JOIN customers c ON c.customer_id=o.customer_id", SALES, "birth_date")


def test_hidden_column_inside_subquery():
    denied("SELECT * FROM (SELECT product_id, cost_price FROM products) x", SALES, "cost_price")


def test_hidden_column_in_where():
    denied("SELECT order_id FROM orders WHERE customer_id IN (SELECT customer_id FROM customers WHERE email LIKE '%@qq.com')", SALES, "email")


def test_other_schema_blocked():
    denied("SELECT * FROM mysql.user", ADMIN, "Schema")
    denied("SELECT * FROM information_schema.tables", SALES, "Schema")


# --- invalid (not read-only) ------------------------------------------------------------

@pytest.mark.parametrize("sql", [
    "DELETE FROM orders",
    "UPDATE products SET price = 1",
    "INSERT INTO reviews VALUES (1,1,1,1,5,'x',NOW())",
    "DROP TABLE orders",
    "SELECT 1; SELECT 2",
    "SELECT order_id FROM orders INTO OUTFILE '/tmp/x'",
    "SELECT LOAD_FILE('/etc/passwd')",
    "SELECT SLEEP(10)",
    "SHOW TABLES",
    "SET @x = 1",
])
def test_non_select_rejected(sql):
    invalid(sql, ADMIN)
