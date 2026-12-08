"""Role-aware read-only MySQL MCP server for Amazon Bedrock AgentCore Runtime.

Contract: Streamable HTTP, stateless, 0.0.0.0:8000, path /mcp.
Every tool resolves the caller's role from the bearer token's cognito:groups
claim, then enforces the L2 policy (sql_guard) before touching the database,
whose per-role user enforces the same policy again with MySQL GRANTs.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from mcp.server.fastmcp import Context, FastMCP

import db
from audit import Audit
from auth import AuthError, User, bearer_from_headers, user_from_token
from policy import RolePolicy, loader
from sql_guard import AccessDenied, InvalidQuery, guard

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("mcp.server")

mcp = FastMCP(
    "whaletv-ecommerce-db",
    instructions=(
        "Read-only access to the WhaleTV e-commerce demo database (MySQL). "
        "Call whoami first to learn your role and which tables/columns you may use, "
        "then list_tables / describe_table, then run_query with a single SELECT. "
        "Only tables and columns visible to your role can be queried; SELECT * is "
        "expanded to visible columns and results are capped at 1000 rows."
    ),
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    stateless_http=True,
    json_response=True,
)


# --------------------------------------------------------------------------- helpers

def _identify(ctx: Context) -> tuple[User, RolePolicy]:
    request = ctx.request_context.request
    if request is None:
        raise AuthError("No HTTP request context.")
    user = user_from_token(bearer_from_headers(request.headers))
    policy = loader.get()
    role = policy.role_for_groups(user.groups)
    if role is None:
        raise AuthError(f"User '{user.username}' has no MCP role (groups: {user.groups or 'none'}).")
    return user, role


def _error(kind: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": kind, "message": message}


# --------------------------------------------------------------------------- tools

@mcp.tool()
def whoami(ctx: Context) -> dict[str, Any]:
    """Return the calling user, their resolved data role and the tables/columns that role may query."""
    audit = Audit("whoami")
    try:
        user, role = _identify(ctx)
    except AuthError as e:
        audit.emit("deny", reason=str(e))
        return _error("unauthorized", str(e))
    audit.user = user
    audit.emit("allow", role=role.name)
    return {
        "ok": True,
        "user": {"username": user.username, "email": user.email, "groups": user.groups, "client_id": user.client_id},
        "role": {"name": role.name, "description": role.description, "group": role.group},
        "visible_tables": {t: cols for t, cols in sorted(role.tables.items())},
        "database": loader.get().database,
    }


@mcp.tool()
def list_tables(ctx: Context) -> dict[str, Any]:
    """List the tables visible to the caller's role, with their visible columns."""
    audit = Audit("list_tables")
    try:
        user, role = _identify(ctx)
    except AuthError as e:
        audit.emit("deny", reason=str(e))
        return _error("unauthorized", str(e))
    audit.user = user
    policy = loader.get()
    tables = []
    for name in sorted(role.tables):
        total = len(policy.all_tables.get(name, role.tables[name]))
        tables.append({"table": name, "visible_columns": role.tables[name],
                       "hidden_column_count": max(total - len(role.tables[name]), 0)})
    audit.emit("allow", role=role.name, table_count=len(tables))
    return {"ok": True, "role": role.name, "tables": tables}


@mcp.tool()
def describe_table(table: str, ctx: Context = None) -> dict[str, Any]:  # type: ignore[assignment]
    """Describe a table (column name, MySQL type, nullability, comment) limited to the columns the caller's role may see."""
    audit = Audit("describe_table")
    try:
        user, role = _identify(ctx)
    except AuthError as e:
        audit.emit("deny", reason=str(e))
        return _error("unauthorized", str(e))
    audit.user = user
    name = table.strip().strip("`").lower()
    if not role.visible(name):
        audit.emit("deny", role=role.name, table=name, reason="table not visible")
        return _error("access_denied",
                      f"Table '{name}' does not exist or is not visible to role '{role.name}'. "
                      f"Visible tables: {', '.join(sorted(role.tables))}.")
    try:
        with db.connection(role.name, role.db_user, role.secret_name_suffix) as conn:
            cols = db.describe_columns(conn, name, role.columns(name))
    except Exception as e:  # noqa: BLE001
        audit.emit("error", role=role.name, table=name, reason=str(e))
        return _error("database_error", str(e))
    audit.emit("allow", role=role.name, table=name)
    return {"ok": True, "table": name, "columns": cols}


@mcp.tool()
def run_query(sql: str, ctx: Context = None) -> dict[str, Any]:  # type: ignore[assignment]
    """Run a single read-only SELECT against the e-commerce database.

    The query is validated against the caller's role: only visible tables and
    columns may appear anywhere in the statement (SELECT list, WHERE, JOIN,
    subqueries, CTEs). SELECT * is rewritten to the visible columns. A LIMIT of
    200 is added when missing and limits above 1000 are reduced.
    Returns rows as JSON objects plus the SQL that was actually executed.
    """
    audit = Audit("run_query")
    try:
        user, role = _identify(ctx)
    except AuthError as e:
        audit.emit("deny", reason=str(e), sql=sql)
        return _error("unauthorized", str(e))
    audit.user = user
    policy = loader.get()

    try:
        g = guard(sql, role, policy.database)
    except AccessDenied as e:
        audit.emit("deny", role=role.name, layer="policy", reason=str(e), sql=sql)
        return _error("access_denied", str(e))
    except InvalidQuery as e:
        audit.emit("deny", role=role.name, layer="validation", reason=str(e), sql=sql)
        return _error("invalid_query", str(e))

    try:
        with db.connection(role.name, role.db_user, role.secret_name_suffix) as conn:
            rows, columns = db.run_select(conn, g.sql)
    except db.QueryError as e:
        # If the application policy let something through, MySQL GRANTs are the backstop.
        audit.emit("deny", role=role.name, layer="mysql", reason=str(e), sql=g.sql)
        return _error("database_error", str(e))
    except Exception as e:  # noqa: BLE001
        audit.emit("error", role=role.name, reason=str(e), sql=g.sql)
        return _error("database_error", f"Unexpected error: {e}")

    audit.emit("allow", role=role.name, tables=g.tables, columns=g.columns, row_count=len(rows),
               limit_added=g.limit_added, star_expanded=g.star_expanded, sql=g.sql)
    return {
        "ok": True,
        "role": role.name,
        "sql_executed": g.sql,
        "columns": columns,
        "row_count": len(rows),
        "rows": rows,
        "notes": [n for n in (
            "SELECT * was expanded to the columns visible to your role." if g.star_expanded else None,
            "A LIMIT was added or reduced to cap the result size." if g.limit_added else None,
        ) if n],
    }



# --------------------------------------------------------------------------- health

@mcp.custom_route("/ping", methods=["GET"])
async def ping(_request):
    from starlette.responses import JSONResponse
    return JSONResponse({"status": "ok"})


if __name__ == "__main__":
    log.info("starting MCP server on :%s/mcp (stateless streamable-http)", os.environ.get("PORT", "8000"))
    mcp.run(transport="streamable-http")
