"""Pick Availability Zones that AgentCore Runtime VPC mode supports.

AgentCore only creates ENIs in specific AZ *IDs* per region, and AZ names map to
IDs differently in every account. We resolve names at synth time via EC2.
Source: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html#agentcore-supported-azs
"""
from __future__ import annotations

import functools
import os

# AZ IDs supported on platform V1 (V2-only zones such as use1-az6 are excluded).
SUPPORTED_AZ_IDS: dict[str, list[str]] = {
    "us-east-1": ["use1-az1", "use1-az2", "use1-az4"],
    "us-east-2": ["use2-az1", "use2-az2", "use2-az3"],
    "us-west-1": ["usw1-az1", "usw1-az3"],
    "us-west-2": ["usw2-az1", "usw2-az2", "usw2-az3"],
    "ap-southeast-5": ["apse5-az1", "apse5-az2", "apse5-az3"],
    "ap-south-1": ["aps1-az1", "aps1-az2", "aps1-az3"],
    "ap-south-2": ["aps2-az1", "aps2-az2", "aps2-az3"],
    "ap-northeast-2": ["apne2-az1", "apne2-az2", "apne2-az3"],
    "ap-southeast-1": ["apse1-az1", "apse1-az2", "apse1-az3"],
    "ap-southeast-2": ["apse2-az1", "apse2-az2", "apse2-az3"],
    "ap-southeast-7": ["apse7-az1", "apse7-az2", "apse7-az3"],
    "ap-northeast-1": ["apne1-az1", "apne1-az2", "apne1-az4"],
    "ca-central-1": ["cac1-az1", "cac1-az2", "cac1-az4"],
    "eu-central-1": ["euc1-az1", "euc1-az2", "euc1-az3"],
    "eu-west-1": ["euw1-az1", "euw1-az2", "euw1-az3"],
    "eu-west-2": ["euw2-az1", "euw2-az2", "euw2-az3"],
    "eu-south-1": ["eus1-az1", "eus1-az2", "eus1-az3"],
    "eu-west-3": ["euw3-az1", "euw3-az2", "euw3-az3"],
    "eu-south-2": ["eus2-az1", "eus2-az2", "eus2-az3"],
    "eu-north-1": ["eun1-az1", "eun1-az2", "eun1-az3"],
    "sa-east-1": ["sae1-az1", "sae1-az2", "sae1-az3"],
    "us-gov-west-1": ["usgw1-az1", "usgw1-az2", "usgw1-az3"],
}


@functools.lru_cache(maxsize=None)
def agentcore_az_names(region: str, count: int = 2) -> list[str]:
    """Return `count` AZ names in `region` whose IDs AgentCore supports.

    Honours AGENTCORE_AZS=<name>,<name> as a manual override.
    """
    override = os.environ.get("AGENTCORE_AZS", "")
    if override:
        return [a.strip() for a in override.split(",") if a.strip()][:count]

    supported = SUPPORTED_AZ_IDS.get(region)
    if not supported:
        raise RuntimeError(f"AgentCore Runtime VPC mode is not documented for region {region}; set AGENTCORE_AZS")

    import boto3

    ec2 = boto3.client("ec2", region_name=region)
    zones = ec2.describe_availability_zones(
        Filters=[{"Name": "zone-type", "Values": ["availability-zone"]}, {"Name": "state", "Values": ["available"]}]
    )["AvailabilityZones"]
    by_id = {z["ZoneId"]: z["ZoneName"] for z in zones}
    names = [by_id[i] for i in supported if i in by_id]
    if len(names) < count:
        raise RuntimeError(f"only {len(names)} AgentCore-supported AZs available in {region}: {names}")
    return sorted(names[:count])
