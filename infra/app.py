#!/usr/bin/env python3
"""CDK app: five stacks, deployed in dependency order by `cdk deploy --all`.

  Network  -> Database -> Identity -> Mcp -> Registry
"""
import os

import aws_cdk as cdk

from config import Config
from stacks.database_stack import DatabaseStack
from stacks.identity_stack import IdentityStack
from stacks.mcp_stack import McpStack
from stacks.network_stack import NetworkStack
from stacks.registry_stack import RegistryStack

cfg = Config()
env = cdk.Environment(
    account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
    region=os.environ.get("CDK_DEFAULT_REGION"),
)
app = cdk.App()
P = cfg.prefix

network = NetworkStack(app, f"{P}-network", cfg=cfg, env=env)
database = DatabaseStack(app, f"{P}-database", cfg=cfg, network=network, env=env)
identity = IdentityStack(app, f"{P}-identity", cfg=cfg, env=env)
mcp = McpStack(app, f"{P}-mcp", cfg=cfg, network=network, database=database, identity=identity, env=env)
registry = RegistryStack(app, f"{P}-registry", cfg=cfg, identity=identity, mcp=mcp, env=env)

for stack in (network, database, identity, mcp, registry):
    cdk.Tags.of(stack).add("Project", P)
    cdk.Tags.of(stack).add("ManagedBy", "cdk")

app.synth()
