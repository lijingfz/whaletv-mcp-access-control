#!/usr/bin/env bash
# Start a local MySQL 8 container with the demo schema, seed data and role GRANTs.
# Used for developing/testing the MCP server without AWS.
#
#   scripts/local_db.sh up      # start + initialise (idempotent)
#   scripts/local_db.sh down    # remove container
#
# Role passwords are fixed for local use only: local_<role>_pw
set -euo pipefail
cd "$(dirname "$0")/.."

NAME=whaletv-mysql
PORT=${LOCAL_MYSQL_PORT:-3307}
ROOT_PW=localroot

case "${1:-up}" in
  down)
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    echo "removed $NAME"; exit 0 ;;
  up) ;;
  *) echo "usage: $0 up|down"; exit 1 ;;
esac

[ -f db/seed/manifest.json ] || python db/generate_data.py
python db/render.py >/dev/null

if ! docker ps --format '{{.Names}}' | grep -qx "$NAME"; then
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker run -d --name "$NAME" -p "$PORT:3306" \
    -e MYSQL_ROOT_PASSWORD=$ROOT_PW \
    -v "$PWD/db/seed:/seed:ro" \
    mysql:8.4 --local-infile=1 --character-set-server=utf8mb4 >/dev/null
  echo "waiting for mysql..."
  for _ in $(seq 1 60); do
    docker exec -e MYSQL_PWD=$ROOT_PW "$NAME" mysql -uroot -e "SELECT 1" >/dev/null 2>&1 && break
    sleep 2
  done
fi

mysql() { docker exec -i -e MYSQL_PWD=$ROOT_PW "$NAME" mysql -uroot --local-infile=1 "$@"; }

mysql < db/schema.sql

# Load CSVs with LOAD DATA LOCAL INFILE (fast). Empty strings -> NULL for nullable columns.
python - <<'EOF' | mysql ecommerce_demo
import json
m = json.load(open("db/seed/manifest.json"))
print("SET FOREIGN_KEY_CHECKS=0;")
for t in m["load_order"]:
    header = open(f"db/seed/{t}.csv", encoding="utf-8").readline().strip().split(",")
    cols = ", ".join(f"@{c}" for c in header)
    sets = ", ".join(f"`{c}` = NULLIF(@{c}, '')" for c in header)
    print(f"TRUNCATE TABLE `{t}`;")
    print(f"LOAD DATA LOCAL INFILE '/seed/{t}.csv' INTO TABLE `{t}` CHARACTER SET utf8mb4 "
          f"FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '\"' LINES TERMINATED BY '\\n' IGNORE 1 LINES ({cols}) SET {sets};")
EOF

sed -e 's/{{ADMIN_PASSWORD}}/local_admin_pw/' \
    -e 's/{{SALES_ANALYST_PASSWORD}}/local_sales_analyst_pw/' \
    -e 's/{{SUPPORT_PASSWORD}}/local_support_pw/' db/grants.sql | mysql

echo "row counts:"
mysql -N ecommerce_demo -e "$(python - <<'EOF'
import json
m = json.load(open("db/seed/manifest.json"))
print(" UNION ALL ".join(f"SELECT '{t}', COUNT(*) FROM `{t}`" for t in m["load_order"]))
EOF
)"
echo "local MySQL ready on 127.0.0.1:$PORT (root/$ROOT_PW)"
