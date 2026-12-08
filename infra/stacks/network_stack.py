"""VPC for Aurora, the db_init Lambda and the AgentCore Runtime ENIs.

NAT_GATEWAY=true  : private subnets with egress through one NAT gateway (default, simplest)
NAT_GATEWAY=false : isolated private subnets + interface endpoints for the AWS APIs we call
"""
from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from constructs import Construct

from az import agentcore_az_names
from config import Config


class NetworkStack(cdk.Stack):
    def __init__(self, scope: Construct, cid: str, *, cfg: Config, **kw) -> None:
        super().__init__(scope, cid, **kw)

        private_type = ec2.SubnetType.PRIVATE_WITH_EGRESS if cfg.nat_gateway else ec2.SubnetType.PRIVATE_ISOLATED
        subnets = [ec2.SubnetConfiguration(name="private", subnet_type=private_type, cidr_mask=22)]
        if cfg.nat_gateway:
            subnets.insert(0, ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24))

        # AgentCore Runtime VPC mode only works in specific AZ IDs; resolve them for this account.
        azs = agentcore_az_names(self.region, count=2)

        self.vpc = ec2.Vpc(
            self, "Vpc",
            vpc_name=f"{cfg.prefix}-vpc",
            ip_addresses=ec2.IpAddresses.cidr("10.60.0.0/16"),
            availability_zones=azs,
            nat_gateways=1 if cfg.nat_gateway else 0,
            subnet_configuration=subnets,
            enable_dns_hostnames=True,
            enable_dns_support=True,
        )
        self.private_subnets = ec2.SubnetSelection(subnet_type=private_type)

        # S3 gateway endpoint is free and lets db_init fetch the seed asset without NAT.
        self.vpc.add_gateway_endpoint("S3Endpoint", service=ec2.GatewayVpcEndpointAwsService.S3)

        # Security groups ----------------------------------------------------
        self.app_sg = ec2.SecurityGroup(
            self, "AppSg", vpc=self.vpc, security_group_name=f"{cfg.prefix}-app",
            description="MCP runtime and db_init Lambda", allow_all_outbound=True,
        )
        self.db_sg = ec2.SecurityGroup(
            self, "DbSg", vpc=self.vpc, security_group_name=f"{cfg.prefix}-aurora",
            description="Aurora MySQL", allow_all_outbound=False,
        )
        self.db_sg.add_ingress_rule(self.app_sg, ec2.Port.tcp(3306), "MySQL from app tier")

        if not cfg.nat_gateway:
            ep_sg = ec2.SecurityGroup(self, "EndpointSg", vpc=self.vpc, description="VPC interface endpoints")
            ep_sg.add_ingress_rule(self.app_sg, ec2.Port.tcp(443))
            for name, svc in {
                "SecretsManager": ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER,
                "Ssm": ec2.InterfaceVpcEndpointAwsService.SSM,
                "Logs": ec2.InterfaceVpcEndpointAwsService.CLOUDWATCH_LOGS,
                "Sts": ec2.InterfaceVpcEndpointAwsService.STS,
            }.items():
                self.vpc.add_interface_endpoint(
                    f"{name}Endpoint", service=svc, subnets=self.private_subnets,
                    security_groups=[ep_sg], private_dns_enabled=True,
                )

        cdk.CfnOutput(self, "VpcId", value=self.vpc.vpc_id)
        cdk.CfnOutput(self, "AvailabilityZones", value=",".join(azs))
        cdk.CfnOutput(self, "PrivateSubnetIds",
                      value=",".join(s.subnet_id for s in self.vpc.select_subnets(subnet_type=private_type).subnets))
        cdk.CfnOutput(self, "AppSecurityGroupId", value=self.app_sg.security_group_id)
