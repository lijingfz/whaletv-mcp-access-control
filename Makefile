SHELL := /bin/bash
.PHONY: help deploy destroy synth diff test local-db local-db-down local-server local-test test-aws outputs share-quick idc-groups remove-demo-users render data

help:
	@echo "make deploy            一键部署（需要 .env，默认 cognito-local 模式）"
	@echo "make destroy           一键删除全部 AWS 资源"
	@echo "make synth             只合成 CloudFormation 模板"
	@echo "make test              sql_guard 单元测试"
	@echo "make local-db          本机 Docker MySQL + 数据 + 权限"
	@echo "make local-server      本机启动 MCP Server（连接 local-db）"
	@echo "make local-test        对本机 MCP Server 跑端到端用例"
	@echo "make test-aws          对已部署的 MCP 跑端到端用例（cognito-local 模式）"
	@echo "make share-quick CONNECTOR_ID=<id>   把 Quick 连接器共享给三个角色组"
	@echo "make idc-groups        重新应用 Identity Center 组 / 成员 / SAML 应用分配"
	@echo "make remove-demo-users 把演示用户移出 mcp-* 组（停止占用许可）"

deploy:
	@scripts/deploy.sh

destroy:
	@scripts/destroy.sh

synth: render
	@. scripts/common.sh && load_env && aws_identity && ensure_venv && cd infra && cdk synth --quiet && echo "synth ok"

diff: render
	@. scripts/common.sh && load_env && aws_identity && ensure_venv && cd infra && cdk diff

data:
	@. scripts/common.sh && ensure_venv && python db/generate_data.py

render:
	@. scripts/common.sh && ensure_venv && python db/render.py && cp policy/data-policy.json mcp_server/data-policy.json

test: render
	@. scripts/common.sh && ensure_venv && python -m pytest mcp_server/tests -q

local-db:
	@. scripts/common.sh && ensure_venv && scripts/local_db.sh up

local-db-down:
	@scripts/local_db.sh down

local-server: render
	@. scripts/common.sh && ensure_venv && cd mcp_server && \
	AUTH_MODE=insecure-local DB_HOST=127.0.0.1 DB_PORT=3307 POLICY_FILE=../policy/data-policy.json \
	DB_LOCAL_PASSWORD_ADMIN=local_admin_pw DB_LOCAL_PASSWORD_SALES_ANALYST=local_sales_analyst_pw DB_LOCAL_PASSWORD_SUPPORT=local_support_pw \
	python server.py

local-test:
	@. scripts/common.sh && ensure_venv && python scripts/test_mcp.py --mode local --url http://127.0.0.1:8000/mcp

test-aws:
	@. scripts/common.sh && load_env && ensure_venv && python scripts/test_mcp.py --mode cognito

outputs:
	@. scripts/common.sh && load_env && ensure_venv && python scripts/postdeploy.py

share-quick:
	@test -n "$(CONNECTOR_ID)" || (echo "usage: make share-quick CONNECTOR_ID=<id>"; exit 1)
	@. scripts/common.sh && load_env && ensure_venv && python scripts/postdeploy.py share-quick $(CONNECTOR_ID)

idc-groups:
	@. scripts/common.sh && load_env && ensure_venv && python scripts/postdeploy.py idc-groups

remove-demo-users:
	@. scripts/common.sh && load_env && ensure_venv && python scripts/postdeploy.py remove-demo-users
