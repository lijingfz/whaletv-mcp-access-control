"""L0: Kiro enterprise MCP registry JSON served over HTTPS (S3 + CloudFront).

The administrator pastes RegistryUrl into Kiro console -> Settings -> Shared settings
-> MCP Registry URL. Users then install the server from Kiro's MCP panel.
"""
from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_cloudfront as cf
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3deploy
from constructs import Construct

from config import Config
from stacks.identity_stack import IdentityStack
from stacks.mcp_stack import McpStack

SERVER_NAME = "whaletv-ecommerce-db"


class RegistryStack(cdk.Stack):
    def __init__(self, scope: Construct, cid: str, *, cfg: Config, identity: IdentityStack, mcp: McpStack, **kw) -> None:
        super().__init__(scope, cid, **kw)

        bucket = s3.Bucket(
            self, "RegistryBucket",
            bucket_name=f"{cfg.prefix}-registry-{cdk.Aws.ACCOUNT_ID}-{cdk.Aws.REGION}",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            removal_policy=cdk.RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )
        dist = cf.Distribution(
            self, "RegistryCdn",
            comment=f"{cfg.prefix} Kiro MCP registry",
            default_behavior=cf.BehaviorOptions(
                origin=origins.S3BucketOrigin.with_origin_access_control(bucket),
                viewer_protocol_policy=cf.ViewerProtocolPolicy.HTTPS_ONLY,
                cache_policy=cf.CachePolicy.CACHING_DISABLED,  # registry edits visible immediately
            ),
            price_class=cf.PriceClass.PRICE_CLASS_100,
        )

        # Registry document (subset of MCP registry schema v0.1 that Kiro accepts).
        # Tokens (McpUrl, client id) resolve at deploy time.
        registry = {
            "servers": [{
                "server": {
                    "name": SERVER_NAME,
                    "title": "WhaleTV 电商数据库查询",
                    "description": "只读查询电商演示库；按登录用户角色限制可见的表和列",
                    "version": "1.0.0",
                    "remotes": [{"type": "streamable-http", "url": mcp.mcp_url}],
                    # Kiro CLI V3 reads oauth settings supplied by the registry for remote servers.
                    "oauth": {
                        "clientId": identity.kiro_client.user_pool_client_id,
                        "redirectUri": "http://localhost:7778/oauth/callback",
                        "oauthScopes": ["openid", "email", "profile", cfg.scope],
                    },
                },
            }],
        }
        s3deploy.BucketDeployment(
            self, "RegistryFiles",
            destination_bucket=bucket,
            destination_key_prefix="registry",
            sources=[s3deploy.Source.json_data("whaletv.json", registry)],
            prune=False,
            content_type="application/json",
            cache_control=[s3deploy.CacheControl.no_cache()],
            distribution=dist,
            distribution_paths=["/registry/*"],
        )

        self.registry_url = f"https://{dist.distribution_domain_name}/registry/whaletv.json"
        cdk.CfnOutput(self, "RegistryUrl", value=self.registry_url)
        cdk.CfnOutput(self, "RegistryBucketName", value=bucket.bucket_name)
        cdk.CfnOutput(self, "RegistryServerName", value=SERVER_NAME)
