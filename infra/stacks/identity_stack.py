"""Cognito User Pool that issues the JWTs AgentCore validates (L1) and the
MCP server maps to roles (L2).

cognito-local    : native users alice/bob/carol/dave are the only users; passwords set by postdeploy
identity-center  : SAML federation to IAM Identity Center (enabled once IDC_SAML_METADATA_URL
                   is set) + Pre Token Lambda that resolves Identity Center groups
"""
from __future__ import annotations

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as _lambda
from aws_cdk import aws_logs as logs
from constructs import Construct

from config import ROLES, Config

ROOT = Path(__file__).resolve().parents[2]

# Demo users: username -> (email, role or None)
DEMO_USERS = {
    "alice": ("alice@example.com", "admin"),
    "bob": ("bob@example.com", "sales_analyst"),
    "carol": ("carol@example.com", "support"),
    "dave": ("dave@example.com", None),  # authenticated but in no mcp-* group -> L1 rejects
}


class IdentityStack(cdk.Stack):
    def __init__(self, scope: Construct, cid: str, *, cfg: Config, **kw) -> None:
        super().__init__(scope, cid, **kw)
        self.cfg = cfg

        self.user_pool = cognito.UserPool(
            self, "UserPool",
            user_pool_name=f"{cfg.prefix}-users",
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(username=True, email=True),
            auto_verify=cognito.AutoVerifiedAttrs(email=True),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True, mutable=True),
            ),
            password_policy=cognito.PasswordPolicy(min_length=12, require_symbols=False),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            feature_plan=cognito.FeaturePlan.ESSENTIALS,  # needed for access-token customisation
            removal_policy=cdk.RemovalPolicy.DESTROY,
            deletion_protection=False,
        )

        domain_prefix = cfg.cognito_domain_prefix or f"{cfg.prefix}-{cdk.Aws.ACCOUNT_ID}"
        self.domain = self.user_pool.add_domain(
            "Domain", cognito_domain=cognito.CognitoDomainOptions(domain_prefix=domain_prefix),
        )

        # Groups (one per role) ----------------------------------------------------
        self.groups: dict[str, cognito.CfnUserPoolGroup] = {}
        for role, r in ROLES["roles"].items():
            self.groups[role] = cognito.CfnUserPoolGroup(
                self, f"Group-{role}", user_pool_id=self.user_pool.user_pool_id,
                group_name=r["group"], description=r["description"],
            )

        # Resource server + scope that identifies this MCP ---------------------------
        query_scope = cognito.ResourceServerScope(scope_name=cfg.scope_name, scope_description="Query the MCP")
        resource_server = self.user_pool.add_resource_server(
            "ResourceServer", identifier=cfg.resource_server, scopes=[query_scope],
        )
        oauth_scopes = [
            cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE,
            cognito.OAuthScope.resource_server(resource_server, query_scope),
        ]

        # Federation (identity-center mode, second deploy) ----------------------------
        supported = [cognito.UserPoolClientIdentityProvider.COGNITO]
        self.saml_provider = None
        if cfg.federated:
            self.saml_provider = cognito.UserPoolIdentityProviderSaml(
                self, "IdcSaml",
                user_pool=self.user_pool,
                name="IdentityCenter",
                metadata=cognito.UserPoolIdentityProviderSamlMetadata.url(cfg.idc_saml_metadata_url),
                attribute_mapping=cognito.AttributeMapping(email=cognito.ProviderAttribute.other("email")),
                idp_signout=False,
            )
            supported = [cognito.UserPoolClientIdentityProvider.custom(self.saml_provider.provider_name)]

        # App clients -----------------------------------------------------------------
        kiro_callbacks = ["http://localhost:7778/oauth/callback", "http://127.0.0.1:7778/oauth/callback",
                          *cfg.extra_kiro_redirects]
        self.kiro_client = self.user_pool.add_client(
            "KiroClient",
            user_pool_client_name="kiro-client",
            generate_secret=False,
            auth_flows=cognito.AuthFlow(user_srp=True, user_password=True),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=oauth_scopes, callback_urls=kiro_callbacks, logout_urls=kiro_callbacks,
            ),
            supported_identity_providers=supported,
            prevent_user_existence_errors=True,
            access_token_validity=cdk.Duration.hours(1),
            refresh_token_validity=cdk.Duration.days(7),
        )
        quick_callbacks = [f"https://{cdk.Aws.REGION}.quicksight.aws.amazon.com/sn/oauthcallback",
                           *cfg.extra_quick_redirects]
        self.quick_client = self.user_pool.add_client(
            "QuickClient",
            user_pool_client_name="quick-client",
            generate_secret=True,
            auth_flows=cognito.AuthFlow(user_srp=True),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=oauth_scopes, callback_urls=quick_callbacks,
            ),
            supported_identity_providers=supported,
            prevent_user_existence_errors=True,
            access_token_validity=cdk.Duration.hours(1),
            refresh_token_validity=cdk.Duration.days(30),
        )
        for client in (self.kiro_client, self.quick_client):
            client.node.add_dependency(resource_server)
            if self.saml_provider:
                client.node.add_dependency(self.saml_provider)

        # Pre Token Generation Lambda (both modes) --------------------------------------
        # - adds the MCP resource-server scope to native-user tokens (USER_PASSWORD_AUTH tests)
        # - identity-center mode: resolves Identity Center groups for federated users
        pre_token = _lambda.Function(
            self, "PreTokenFn",
            function_name=f"{cfg.prefix}-pre-token",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=_lambda.Code.from_asset(str(ROOT / "lambdas" / "pre_token")),
            timeout=cdk.Duration.seconds(10),
            environment={
                "IDENTITY_STORE_ID": cfg.idc_identity_store_id if cfg.identity_mode == "identity-center" else "",
                "GROUP_PREFIX": "mcp-",
                "MCP_SCOPE": cfg.scope,
                "GROUPS_CLAIM": cfg.groups_claim,
            },
            log_retention=logs.RetentionDays.ONE_WEEK,
        )
        if cfg.identity_mode == "identity-center":
            pre_token.add_to_role_policy(iam.PolicyStatement(
                actions=["identitystore:GetUserId", "identitystore:ListGroupMembershipsForMember",
                         "identitystore:DescribeGroup"],
                resources=["*"],
            ))
        self.user_pool.add_trigger(
            cognito.UserPoolOperation.PRE_TOKEN_GENERATION_CONFIG, pre_token, cognito.LambdaVersion.V2_0,
        )

        # Demo users (both modes; in identity-center mode they are break-glass/test users
        # that can only authenticate with USER_PASSWORD_AUTH, not through the hosted UI) ---
        if cfg.create_demo_users:
            for username, (email, role) in DEMO_USERS.items():
                user = cognito.CfnUserPoolUser(
                    self, f"User-{username}",
                    user_pool_id=self.user_pool.user_pool_id,
                    username=username,
                    desired_delivery_mediums=[],
                    message_action="SUPPRESS",
                    user_attributes=[
                        cognito.CfnUserPoolUser.AttributeTypeProperty(name="email", value=email),
                        cognito.CfnUserPoolUser.AttributeTypeProperty(name="email_verified", value="true"),
                    ],
                )
                if role:
                    att = cognito.CfnUserPoolUserToGroupAttachment(
                        self, f"UserGroup-{username}",
                        user_pool_id=self.user_pool.user_pool_id,
                        username=username, group_name=ROLES["roles"][role]["group"],
                    )
                    att.add_dependency(user)
                    att.add_dependency(self.groups[role])

        # Derived values used by other stacks and scripts --------------------------------
        self.discovery_url = (
            f"https://cognito-idp.{cdk.Aws.REGION}.amazonaws.com/{self.user_pool.user_pool_id}"
            "/.well-known/openid-configuration"
        )
        self.hosted_ui_base = f"https://{domain_prefix}.auth.{cdk.Aws.REGION}.amazoncognito.com"

        cdk.CfnOutput(self, "UserPoolId", value=self.user_pool.user_pool_id)
        cdk.CfnOutput(self, "DiscoveryUrl", value=self.discovery_url)
        cdk.CfnOutput(self, "HostedUiBase", value=self.hosted_ui_base)
        cdk.CfnOutput(self, "AuthorizeUrl", value=f"{self.hosted_ui_base}/oauth2/authorize")
        cdk.CfnOutput(self, "TokenUrl", value=f"{self.hosted_ui_base}/oauth2/token")
        cdk.CfnOutput(self, "KiroClientId", value=self.kiro_client.user_pool_client_id)
        cdk.CfnOutput(self, "QuickClientId", value=self.quick_client.user_pool_client_id)
        cdk.CfnOutput(self, "Scope", value=cfg.scope)
        cdk.CfnOutput(self, "IdentityMode", value=cfg.identity_mode)
        cdk.CfnOutput(self, "Federated", value=str(cfg.federated).lower())
        # Values needed to create the SAML application in IAM Identity Center
        cdk.CfnOutput(self, "SamlAcsUrl", value=f"{self.hosted_ui_base}/saml2/idpresponse")
        cdk.CfnOutput(self, "SamlAudience", value=f"urn:amazon:cognito:sp:{self.user_pool.user_pool_id}")
        cdk.CfnOutput(self, "Groups", value=",".join(cfg.groups))
