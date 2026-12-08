"""AgentCore Runtime hosting the MCP server (L1 authorizer + L2 policy source).

- Container image built from mcp_server/ (linux/arm64) and pushed to ECR by CDK.
- Inbound JWT authorizer: Cognito discovery URL, allowed clients (kiro, quick),
  allowed scope, and a custom claim rule: mcp_groups CONTAINS_ANY <role groups>.
- Authorization header forwarded to the container so the server can map user -> role.
- L2 policy JSON stored in SSM (advanced tier) so it can be edited live during a demo.
"""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from config import ROLES, Config
from stacks.database_stack import DatabaseStack
from stacks.identity_stack import IdentityStack
from stacks.network_stack import NetworkStack

ROOT = Path(__file__).resolve().parents[2]


class McpStack(cdk.Stack):
    def __init__(self, scope: Construct, cid: str, *, cfg: Config, network: NetworkStack,
                 database: DatabaseStack, identity: IdentityStack, **kw) -> None:
        super().__init__(scope, cid, **kw)

        # L2 policy -> SSM (compact JSON; advanced tier allows 8 KB) -------------------
        policy_path = ROOT / "policy" / "data-policy.json"
        policy_compact = json.dumps(json.loads(policy_path.read_text(encoding="utf-8")),
                                    ensure_ascii=False, separators=(",", ":"))
        if len(policy_compact.encode("utf-8")) > 8000:
            raise ValueError("policy/data-policy.json exceeds the 8 KB SSM advanced-tier limit")
        self.policy_param = ssm.StringParameter(
            self, "DataPolicy",
            parameter_name=f"/{cfg.prefix}/data-policy",
            string_value=policy_compact,
            tier=ssm.ParameterTier.ADVANCED,
            description="MCP L2 role -> table/column policy (generated from db/roles.yaml)",
        )

        # Container image -------------------------------------------------------------
        image = ecr_assets.DockerImageAsset(
            self, "McpImage",
            directory=str(ROOT / "mcp_server"),
            platform=ecr_assets.Platform.LINUX_ARM64,
            exclude=["tests", "__pycache__", "*.pyc", ".pytest_cache"],
        )

        # Execution role ---------------------------------------------------------------
        role = iam.Role(
            self, "RuntimeRole",
            role_name=f"{cfg.prefix}-runtime-role",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": cdk.Aws.ACCOUNT_ID},
                    "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-agentcore:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:*"},
                },
            ),
        )
        image.repository.grant_pull(role)
        role.add_to_policy(iam.PolicyStatement(actions=["ecr:GetAuthorizationToken"], resources=["*"]))
        role.add_to_policy(iam.PolicyStatement(
            actions=["logs:DescribeLogStreams", "logs:CreateLogGroup", "logs:DescribeLogGroups",
                     "logs:CreateLogStream", "logs:PutLogEvents"],
            resources=[f"arn:aws:logs:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:log-group:/aws/bedrock-agentcore/runtimes/*",
                       f"arn:aws:logs:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:log-group:*"],
        ))
        role.add_to_policy(iam.PolicyStatement(
            actions=["logs:PutResourcePolicy"],
            resources=[f"arn:aws:logs:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:log-group:/aws/bedrock-agentcore/runtimes/{cfg.runtime_name}-*"],
        ))
        role.add_to_policy(iam.PolicyStatement(
            actions=["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"],
            resources=["*"],
        ))
        role.add_to_policy(iam.PolicyStatement(
            actions=["cloudwatch:PutMetricData"], resources=["*"],
            conditions={"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}},
        ))
        role.add_to_policy(iam.PolicyStatement(
            actions=["bedrock-agentcore:GetWorkloadAccessToken", "bedrock-agentcore:GetWorkloadAccessTokenForJWT"],
            resources=[f"arn:aws:bedrock-agentcore:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:workload-identity-directory/default",
                       f"arn:aws:bedrock-agentcore:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:workload-identity-directory/default/workload-identity/{cfg.runtime_name}-*"],
        ))
        for secret in database.role_secrets.values():
            secret.grant_read(role)
        self.policy_param.grant_read(role)

        # Runtime ----------------------------------------------------------------------
        groups = cfg.groups
        self.runtime = agentcore.CfnRuntime(
            self, "Runtime",
            agent_runtime_name=cfg.runtime_name,
            description="WhaleTV demo: role-aware read-only MySQL MCP server",
            role_arn=role.role_arn,
            agent_runtime_artifact=agentcore.CfnRuntime.AgentRuntimeArtifactProperty(
                container_configuration=agentcore.CfnRuntime.ContainerConfigurationProperty(
                    container_uri=image.image_uri,
                ),
            ),
            network_configuration=agentcore.CfnRuntime.NetworkConfigurationProperty(
                network_mode="VPC",
                network_mode_config=agentcore.CfnRuntime.VpcConfigProperty(
                    subnets=[s.subnet_id for s in network.vpc.select_subnets(
                        subnet_type=network.private_subnets.subnet_type).subnets],
                    security_groups=[network.app_sg.security_group_id],
                ),
            ),
            protocol_configuration="MCP",
            authorizer_configuration=agentcore.CfnRuntime.AuthorizerConfigurationProperty(
                custom_jwt_authorizer=agentcore.CfnRuntime.CustomJWTAuthorizerConfigurationProperty(
                    discovery_url=identity.discovery_url,
                    allowed_clients=[identity.kiro_client.user_pool_client_id,
                                     identity.quick_client.user_pool_client_id],
                    allowed_scopes=[cfg.scope],
                    custom_claims=[agentcore.CfnRuntime.CustomClaimValidationTypeProperty(
                        inbound_token_claim_name=cfg.groups_claim,
                        inbound_token_claim_value_type="STRING_ARRAY",
                        authorizing_claim_match_value=agentcore.CfnRuntime.AuthorizingClaimMatchValueTypeProperty(
                            claim_match_operator="CONTAINS_ANY",
                            claim_match_value=agentcore.CfnRuntime.ClaimMatchValueTypeProperty(
                                match_value_string_list=groups,
                            ),
                        ),
                    )],
                ),
            ),
            request_header_configuration=agentcore.CfnRuntime.RequestHeaderConfigurationProperty(
                request_header_allowlist=["Authorization"],
            ),
            lifecycle_configuration=agentcore.CfnRuntime.LifecycleConfigurationProperty(
                idle_runtime_session_timeout=900, max_lifetime=28800,
            ),
            environment_variables={
                "POLICY_PARAM": self.policy_param.parameter_name,
                "SECRET_PREFIX": f"{cfg.prefix}/",
                "DB_HOST": database.db_host,
                "DB_NAME": ROLES["database"],
                "COGNITO_ISSUER": f"https://cognito-idp.{cdk.Aws.REGION}.amazonaws.com/{identity.user_pool.user_pool_id}",
                "GROUPS_CLAIM": cfg.groups_claim,
                "LOG_LEVEL": "INFO",
            },
        )
        self.runtime.node.add_dependency(role)

        # MCP endpoint URL used by Kiro / Quick -----------------------------------------
        # https://bedrock-agentcore.<region>.amazonaws.com/runtimes/<urlencoded arn>/invocations?qualifier=DEFAULT
        self.runtime_arn = self.runtime.attr_agent_runtime_arn
        self.mcp_url = cdk.Fn.join("", [
            f"https://bedrock-agentcore.{cdk.Aws.REGION}.amazonaws.com/runtimes/",
            _url_encode_token(self.runtime_arn),
            "/invocations?qualifier=DEFAULT",
        ])

        cdk.CfnOutput(self, "RuntimeArn", value=self.runtime_arn)
        cdk.CfnOutput(self, "RuntimeId", value=self.runtime.attr_agent_runtime_id)
        cdk.CfnOutput(self, "McpUrl", value=self.mcp_url)
        cdk.CfnOutput(self, "PolicyParameter", value=self.policy_param.parameter_name)
        cdk.CfnOutput(self, "ImageUri", value=image.image_uri)


def _url_encode_token(arn_token: str) -> str:
    """ARN is a deploy-time token; encode the only reserved characters it contains (':' and '/')."""
    # arn:aws:bedrock-agentcore:REGION:ACCOUNT:runtime/NAME-ID  -> ':' -> %3A, '/' -> %2F
    step1 = cdk.Fn.join("%3A", cdk.Fn.split(":", arn_token))
    return cdk.Fn.join("%2F", cdk.Fn.split("/", step1))
