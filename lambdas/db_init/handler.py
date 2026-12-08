"""CloudFormation custom resource: initialise Aurora MySQL for the demo.

Create : schema -> seed data -> grants
Update : schema (idempotent) -> reload seed only if SeedHash changed -> grants (always; idempotent)
Delete : no-op (cluster is removed with the stack)

Returns Data.RowCounts (JSON) so the stack output shows what was loaded.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import time
import zipfile

import boto3
import pymysql

log = logging.getLogger()
log.setLevel(logging.INFO)

DB_NAME = os.environ["DB_NAME"]
MASTER_SECRET_ARN = os.environ["MASTER_SECRET_ARN"]
ROLE_SECRET_ARNS = dict(kv.split("=", 1) for kv in os.environ["ROLE_SECRET_ARNS"].split(","))
SEED_BUCKET = os.environ["SEED_BUCKET"]
SEED_KEY = os.environ["SEED_KEY"]
HERE = os.path.dirname(__file__)
BATCH = 2000

sm = boto3.client("secretsmanager")
s3 = boto3.client("s3")


def _secret(arn: str) -> dict:
    return json.loads(sm.get_secret_value(SecretId=arn)["SecretString"])


def _connect(master: dict, database: str | None = None) -> pymysql.Connection:
    last = None
    for attempt in range(12):  # Aurora may still be warming up right after creation
        try:
            return pymysql.connect(
                host=master["host"], port=int(master.get("port", 3306)),
                user=master["username"], password=master["password"],
                database=database, charset="utf8mb4", autocommit=True,
                connect_timeout=15, read_timeout=600, write_timeout=600,
                local_infile=False,
            )
        except pymysql.err.OperationalError as e:  # noqa: PERF203
            last = e
            log.warning("connect attempt %d failed: %s", attempt + 1, e)
            time.sleep(10)
    raise RuntimeError(f"could not connect to Aurora: {last}")


def _statements(sql: str) -> list[str]:
    out, buf = [], []
    for line in sql.splitlines():
        s = line.strip()
        if not s or s.startswith("--"):
            continue
        buf.append(line)
        if s.endswith(";"):
            out.append("\n".join(buf).rstrip(";").strip())
            buf = []
    if buf:
        out.append("\n".join(buf).strip())
    return out


def _run_sql_file(conn: pymysql.Connection, path: str, replacements: dict[str, str] | None = None) -> int:
    sql = open(path, encoding="utf-8").read()
    for k, v in (replacements or {}).items():
        sql = sql.replace(k, v)
    n = 0
    with conn.cursor() as cur:
        for stmt in _statements(sql):
            cur.execute(stmt)
            n += 1
    return n


def _load_seed(conn: pymysql.Connection) -> dict[str, int]:
    log.info("downloading seed s3://%s/%s", SEED_BUCKET, SEED_KEY)
    body = s3.get_object(Bucket=SEED_BUCKET, Key=SEED_KEY)["Body"].read()
    zf = zipfile.ZipFile(io.BytesIO(body))
    manifest = json.loads(zf.read("manifest.json"))
    counts: dict[str, int] = {}
    with conn.cursor() as cur:
        cur.execute("SET SESSION foreign_key_checks = 0")
        cur.execute("SET SESSION unique_checks = 0")
        for table in manifest["load_order"]:
            cur.execute(f"TRUNCATE TABLE `{table}`")
            text = io.TextIOWrapper(zf.open(f"{table}.csv"), encoding="utf-8", newline="")
            reader = csv.reader(text)
            header = next(reader)
            cols = ", ".join(f"`{c}`" for c in header)
            ph = ", ".join(["%s"] * len(header))
            sql = f"INSERT INTO `{table}` ({cols}) VALUES ({ph})"
            total, batch = 0, []
            for row in reader:
                batch.append([None if v == "" else v for v in row])
                if len(batch) >= BATCH:
                    cur.executemany(sql, batch)
                    total += len(batch)
                    batch = []
            if batch:
                cur.executemany(sql, batch)
                total += len(batch)
            expected = manifest["row_counts"][table]
            if total != expected:
                raise RuntimeError(f"{table}: loaded {total}, manifest says {expected}")
            counts[table] = total
            log.info("%-18s %7d rows", table, total)
    return counts


def _count_rows(conn: pymysql.Connection) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND table_type='BASE TABLE'",
            (DB_NAME,),
        )
        tables = [r[0] for r in cur.fetchall()]
        counts = {}
        for t in tables:
            cur.execute(f"SELECT COUNT(*) FROM `{t}`")
            counts[t] = cur.fetchone()[0]
    return counts


def _apply_grants(conn: pymysql.Connection) -> None:
    replacements = {}
    for role, arn in ROLE_SECRET_ARNS.items():
        replacements["{{" + role.upper() + "_PASSWORD}}"] = _secret(arn)["password"]
    n = _run_sql_file(conn, os.path.join(HERE, "grants.sql"), replacements)
    log.info("applied %d grant statements", n)


def on_event(event: dict, _ctx) -> dict:
    req = event["RequestType"]
    props = event.get("ResourceProperties", {})
    old = event.get("OldResourceProperties", {})
    physical_id = event.get("PhysicalResourceId") or f"aurora-init-{DB_NAME}"
    log.info("%s %s", req, json.dumps(props))

    if req == "Delete":
        return {"PhysicalResourceId": physical_id}

    master = _secret(MASTER_SECRET_ARN)
    conn = _connect(master)
    try:
        _run_sql_file(conn, os.path.join(HERE, "schema.sql"))
        conn.select_db(DB_NAME)

        counts = _count_rows(conn)
        need_seed = req == "Create" or props.get("SeedHash") != old.get("SeedHash") or not counts or min(counts.values()) == 0
        if need_seed:
            counts = _load_seed(conn)
        else:
            log.info("seed unchanged, skipping data load")

        _apply_grants(conn)
    finally:
        conn.close()

    return {"PhysicalResourceId": physical_id, "Data": {"RowCounts": json.dumps(counts)}}
