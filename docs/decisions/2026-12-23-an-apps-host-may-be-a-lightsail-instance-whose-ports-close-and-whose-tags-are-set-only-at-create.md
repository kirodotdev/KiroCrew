# An app's host may be a Lightsail instance whose ports close and whose tags are set only at create

Summary: An app's host may be a Lightsail instance in the owner's account: one instance, a one-use hybrid activation and its node; the lane closes the public ports as soon as Lightsail allows, the printed launcher policy tags only at create, billing names the instance and every Run Command and session, and a removal deletes only the instance this launch created.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-23

## Decision
An app that the owner granted hosts may launch them on the `aws_lightsail` lane, inside the
same `app_hosts` limits as EC2. Each host is one Lightsail Linux instance, a one-use Systems
Manager hybrid activation (one registration, an hour to live) and the managed node it
registers; a gateway that runs from a checkout also ships its source as one object that is
deleted when the install ends. The lane closes every public port as soon as Lightsail allows
it after the create and records for how long they were open; the user data stops ssh. The
launcher policy the lane prints may tag an instance only when it creates it: a Deny refuses
`lightsail:TagResource` on an existing instance, so the tag condition cannot be used to take
over another instance. The lane row says each host is billed for the instance and for every
Run Command and session (`billing`). A removal deletes the instance only while it is still
the one this launch created (its recorded EC2 id), deregisters the node and deletes the
activation and the source object; a removal that cannot confirm all of it is not done.

## Why
An app's pods need a host that costs less than an EC2 instance of the same size and needs no
VPC of the owner's. Lightsail opens ports on every new instance and its tag conditions are
the only scoping it offers, so the lane closes the ports itself and keeps tagging to the
create call.

## Evidence
The maintainer's statement on the pull request that adds this entry:
https://github.com/kirodotdev/KiroCrew/pull/57516#issuecomment-7986076292. An AI agent posted it
from the maintainer's account on the maintainer's instruction; the maintainer did not type it.
Implementation: `cloud/lightsail_engine.py`, `cloud/lightsail.py`, `cloud/iam_lightsail.py`,
`cloud/lightsail_userdata.py`, `cloud/ssm_hybrid.py`.
