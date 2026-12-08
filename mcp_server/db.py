"""Per-role MySQL access. Each role connects with its own least-privilege DB user,
so MySQL's table/column GRANTs back up the application-layer policy.

Credentials: Secrets Manager secret "<SECRET_PREFIX><secret_name_suffix>",
cached for CREDS_TTL seconds. Local override: DB_LOCAL_PASSWORD_<ROLE>.
"""
from __future__ import annotations

import datetime as dt
import decimal
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Any

import pymysql
import pymysql.cursors

log = logging.getLogger("mcp.db")

DB_HOST = os.environ.get("DB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("DB_PORT", "3306"))
DB_NAME = os.environ.get("DB_NAME", "ecommerce_demo")
SECRET_PREFIX = os.environ.get("SECRET_PREFIX", "")
CREDS_TTL = int(os.environ.get("CREDS_TTL", "600"))
QUERY_TIMEOUT_MS = int(os.environ.get("QUERY_TIMEOUT_MS", "15000"))

_lock = threading.Lock()
_creds: dict[str, tuple[float, dict]] = {}
_sm = None


class QueryError(Exception):
    pass


def _credentials(role: str, db_user: str, secret_suffix: str) -> dict:
    env_pw = os.environ.get(f"DB_LOCAL_PASSWORD_{role.upper()}")
    if env_pw:
        return {"username": db_user, "password": env_pw, "host": DB_HOST, "port": DB_PORT}
    global _sm
    now = time.monotonic()
    with _lock:
        hit = _creds.get(role)
        if hit and now - hit[0] < CREDS_TTL:
            return hit[1]
        if _sm is None:
            import boto3
            _sm = boto3.client("secretsmanager")
        raw = _sm.get_secret_value(SecretId=f"{SECRET_PREFIX}{secret_suffix}")["SecretString"]
        creds = json.loads(raw)
        _creds[role] = (now, creds)
        log.info("loaded credentials for role %s (user %s)", role, creds.get("username"))
        return creds


@contextmanager
def connection(role: str, db_user: str, secret_suffix: str):
    c = _credentials(role, db_user, secret_suffix)
    conn = pymysql.connect(
        host=c.get("host", DB_HOST), port=int(c.get("port", DB_PORT)),
        user=c["username"], password=c["password"], database=DB_NAME,
        charset="utf8mb4", autocommit=True, connect_timeout=10,
        read_timeout=QUERY_TIMEOUT_MS // 1000 + 5,
        cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(f"SET SESSION max_execution_time = {QUERY_TIMEOUT_MS}")
            cur.execute("SET SESSION TRANSACTION READ ONLY")
        yield conn
    finally:
        conn.close()


def run_select(conn, sql: str) -> tuple[list[dict[str, Any]], list[str]]:
    with conn.cursor() as cur:
        try:
            cur.execute(sql)
        except pymysql.err.OperationalError as e:
            code = e.args[0] if e.args else 0
            if code in (1142, 1143):  # table / column access denied -> MySQL GRANT caught it
                raise QueryError(f"MySQL denied access (error {code}): {e.args[1]}") from e
            if code == 3024:
                raise QueryError("Query exceeded the execution time limit.") from e
            raise QueryError(f"MySQL error {code}: {e.args[1] if len(e.args) > 1 else e}") from e
        except pymysql.err.ProgrammingError as e:
            raise QueryError(f"MySQL error: {e.args[1] if len(e.args) > 1 else e}") from e
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description] if cur.description else []
    return [_jsonable(r) for r in rows], cols


def describe_columns(conn, table: str, allowed: list[str]) -> list[dict[str, Any]]:
    """Column metadata (type, comment) for the allowed columns, in schema order."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name, column_type, is_nullable, column_comment "
            "FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
            (DB_NAME, table),
        )
        rows = cur.fetchall()
    allowed_l = {c.lower() for c in allowed}
    return [
        {"name": r["COLUMN_NAME"] if "COLUMN_NAME" in r else r["column_name"],
         "type": r.get("COLUMN_TYPE", r.get("column_type")),
         "nullable": (r.get("IS_NULLABLE", r.get("is_nullable")) == "YES"),
         "comment": r.get("COLUMN_COMMENT", r.get("column_comment")) or ""}
        for r in rows
        if (r.get("COLUMN_NAME") or r.get("column_name")).lower() in allowed_l
    ]


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in row.items():
        if isinstance(v, decimal.Decimal):
            out[k] = float(v)
        elif isinstance(v, (dt.datetime, dt.date, dt.time)):
            out[k] = v.isoformat(sep=" ") if isinstance(v, dt.datetime) else v.isoformat()
        elif isinstance(v, dt.timedelta):
            out[k] = str(v)
        elif isinstance(v, (bytes, bytearray)):
            out[k] = v.decode("utf-8", "replace")
        else:
            out[k] = v
    return out
