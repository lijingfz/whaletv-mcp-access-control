"""Validate and rewrite a user SQL statement against a role's table/column policy.

Guarantees (fail closed on anything unexpected):
  * exactly one statement, and it is a SELECT (CTEs, JOINs, subqueries, UNION allowed)
  * every referenced table is visible to the role
  * every referenced column resolves to a visible column of a visible table
  * SELECT * is expanded to the visible columns only
  * a LIMIT is enforced on the outer query
  * no OUTFILE/DUMPFILE, no file/sleep/benchmark functions, no other schemas
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from policy import RolePolicy

DIALECT = "mysql"
FORBIDDEN_FUNCS = {"load_file", "sleep", "benchmark", "sys_eval", "sys_exec", "get_lock", "release_lock",
                   "master_pos_wait", "uuid_short"}
FORBIDDEN_WORDS = re.compile(r"\b(outfile|dumpfile|load_file|into\s+@)", re.IGNORECASE)


class AccessDenied(Exception):
    """Policy violation. Message is safe to return to the caller."""


class InvalidQuery(Exception):
    """Not a valid single read-only SELECT."""


@dataclass
class GuardResult:
    sql: str
    tables: list[str]
    columns: dict[str, list[str]] = field(default_factory=dict)  # table -> referenced columns
    limit_added: bool = False
    star_expanded: bool = False


def guard(sql: str, role: RolePolicy, database: str, default_limit: int = 200, max_limit: int = 1000) -> GuardResult:
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise InvalidQuery("Empty SQL.")
    if FORBIDDEN_WORDS.search(sql):
        raise InvalidQuery("File operations and session variables are not allowed.")

    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except ParseError as e:
        raise InvalidQuery(f"SQL parse error: {e}") from e
    if len(statements) != 1:
        raise InvalidQuery("Exactly one statement is allowed.")
    tree = statements[0]

    if not isinstance(tree, (exp.Select, exp.SetOperation)):
        raise InvalidQuery(f"Only SELECT statements are allowed (got {type(tree).__name__}).")

    for node in tree.walk():
        if isinstance(node, (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.Command,
                             exp.Set, exp.Use, exp.Lock, exp.Merge, exp.LoadData, exp.Into)):
            raise InvalidQuery("Only read-only SELECT statements are allowed.")
        if isinstance(node, exp.Func):
            name = (node.sql_name() if hasattr(node, "sql_name") else type(node).__name__).lower()
            if isinstance(node, exp.Anonymous):
                name = str(node.this).lower()
            if name in FORBIDDEN_FUNCS:
                raise InvalidQuery(f"Function {name.upper()}() is not allowed.")
        if isinstance(node, exp.Parameter) or isinstance(node, exp.SessionParameter):
            raise InvalidQuery("Session variables are not allowed.")

    # Tables: strip our own schema qualifier, refuse any other schema, check visibility ----
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    real_tables: set[str] = set()
    for table in tree.find_all(exp.Table):
        if not table.name:
            continue
        if table.db and table.db.lower() != database.lower():
            raise AccessDenied(f"Schema '{table.db}' is not accessible.")
        if table.catalog:
            raise AccessDenied("Catalog-qualified tables are not accessible.")
        table.set("db", None)
        table.set("catalog", None)
        name = table.name.lower()
        if name in cte_names:
            continue
        if not role.visible(name):
            raise AccessDenied(
                f"Table '{name}' does not exist or is not visible to role '{role.name}'. "
                f"Visible tables: {', '.join(sorted(role.tables))}."
            )
        real_tables.add(name)

    # Qualify columns against the role's visible schema (also expands SELECT *) ----------
    schema = {t: {c: "VARCHAR" for c in cols} for t, cols in role.tables.items()}
    had_star = any(isinstance(n, exp.Star) for n in tree.find_all(exp.Star))
    try:
        tree = qualify(tree, schema=schema, dialect=DIALECT, validate_qualify_columns=True,
                       quote_identifiers=False, identify=False)
    except OptimizeError as e:
        raise AccessDenied(_friendly_resolve_error(str(e), role)) from e

    # Column check per scope: alias -> source table (or derived scope) -------------------
    referenced: dict[str, set[str]] = {t: set() for t in real_tables}
    for scope in traverse_scope(tree):
        _check_scope_columns(scope, role, referenced)

    # Enforce LIMIT on the outer query ----------------------------------------------------
    limit_added = False
    limit_node = tree.args.get("limit")
    if limit_node is None:
        tree = tree.limit(default_limit)
        limit_added = True
    else:
        try:
            current = int(limit_node.expression.this)
        except (AttributeError, TypeError, ValueError):
            current = max_limit + 1
        if current > max_limit:
            tree.set("limit", exp.Limit(expression=exp.Literal.number(max_limit)))
            limit_added = True

    return GuardResult(
        sql=tree.sql(dialect=DIALECT),
        tables=sorted(real_tables),
        columns={t: sorted(c) for t, c in referenced.items()},
        limit_added=limit_added,
        star_expanded=had_star,
    )


def _check_scope_columns(scope: Scope, role: RolePolicy, referenced: dict[str, set[str]]) -> None:
    for column in scope.columns:
        alias = column.table
        if not alias:
            # qualify() with validate=True should have assigned every column a table.
            raise AccessDenied(f"Column '{column.name}' could not be resolved to a visible table.")
        source = scope.sources.get(alias)
        if source is None:
            # Correlated reference to an outer scope; walk up.
            parent = scope.parent
            while parent is not None and source is None:
                source = parent.sources.get(alias)
                parent = parent.parent
        if source is None:
            raise AccessDenied(f"Column '{alias}.{column.name}' could not be resolved.")
        if isinstance(source, exp.Table):
            table = source.name.lower()
            col = column.name.lower()
            if not role.visible(table):
                raise AccessDenied(f"Table '{table}' is not visible to role '{role.name}'.")
            allowed = [c.lower() for c in role.columns(table)]
            if col not in allowed:
                raise AccessDenied(
                    f"Column '{table}.{col}' is not visible to role '{role.name}'. "
                    f"Visible columns of {table}: {', '.join(role.columns(table))}."
                )
            referenced.setdefault(table, set()).add(col)
        # Scope source (CTE / derived table): its own projections were validated in that scope.


def _friendly_resolve_error(msg: str, role: RolePolicy) -> str:
    m = re.search(r"Column '\"?([^'\"]+)\"?' could not be resolved", msg) or re.search(r"Unknown column: (\S+)", msg)
    if m:
        col = m.group(1).split(".")[-1]
        owners = [t for t, cols in role.tables.items() if col.lower() in (c.lower() for c in cols)]
        hint = f" It exists in visible table(s): {', '.join(owners)}." if owners else \
               " It is not a visible column of any table for this role."
        return f"Column '{col}' is not accessible or is ambiguous.{hint}"
    if "Unknown table" in msg or "could not be resolved" in msg:
        return f"Query references a table or column not visible to role '{role.name}'. Visible tables: {', '.join(sorted(role.tables))}."
    return f"Query could not be validated: {msg}"
