"""The deploy templates the Runners page offers: files an admin copies to add runners.

Each :class:`Target` is one way to run runners, for a static runner (a
registration token) or a pool (an enrollment and a scale token): Docker, Docker
Compose, an EC2 launch template in CloudFormation or Terraform, a pool on ECS or
EC2 Auto Scaling in CloudFormation or Terraform, a Helm chart for Kubernetes, and
what builds a sandbox template on E2B or SPACE (:mod:`.cloud_sandboxes`).
The others' files live under ``kirocrew_server/deploy_templates/<target id>/`` and are
complete examples as they are, with ``https://crews.example.com``, the default
runner image and ``p-REPLACE-WITH-POOL-ID`` where this server's own values go.
:func:`catalog` serves them with those values filled in, so what an admin copies
names this server, its runner image and the pool they chose.

Tokens are never written into a file: a template takes each token as a
parameter (a ``NoEcho`` CloudFormation parameter, a sensitive Terraform
variable, a Helm value), and only the command that deploys it carries the
token's placeholder (:data:`TOKEN_PLACEHOLDERS`), which the portal replaces
with a token it has just minted.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from kiro_crew.kirocrew_server.pools import cloud_sandboxes, commands

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "deploy_templates"

#: What the shipped files say where this server's values go.
EXAMPLE_SERVER = "https://crews.example.com"
EXAMPLE_POOL = "p-REPLACE-WITH-POOL-ID"
EXAMPLE_IMAGE = commands.DEFAULT_RUNNER_IMAGE

#: The token each kind of target needs, as its deploy command spells it until
#: the portal fills it in.
REGISTRATION = "<REGISTRATION_TOKEN>"
ENROLLMENT = "<ENROLLMENT_TOKEN>"
SCALE = "<SCALE_TOKEN>"
TOKEN_PLACEHOLDERS = {"registration": REGISTRATION, "enrollment": ENROLLMENT, "scale": SCALE}


@dataclass(frozen=True)
class Target:
    id: str
    #: ``static`` (a registration token), ``pool`` (enrollment and scale tokens) or
    #: ``sandbox`` (no token: what builds the template a cloud sandbox pool starts).
    kind: str
    #: Where the runners run: docker, cli, ec2, ecs, kubernetes or e2b.
    platform: str
    #: What deploys it: docker, compose, kirocrew, cloudformation, terraform, helm or e2b.
    tool: str
    #: The command that deploys it, with this server's values and token placeholders.
    command: str = ""


TARGETS: tuple[Target, ...] = (
    Target("static-docker", "static", "docker", "docker"),
    Target(
        "static-compose",
        "static",
        "docker",
        "compose",
        f'RUNNER_TOKEN={REGISTRATION} RUNNER_NAME="$(hostname)" docker compose up -d',
    ),
    Target(
        "static-ec2-cloudformation",
        "static",
        "ec2",
        "cloudformation",
        "aws cloudformation deploy --stack-name kirocrew-runner \\\n"
        "  --template-file runner.yaml --capabilities CAPABILITY_IAM \\\n"
        "  --parameter-overrides VpcId=vpc-... SubnetId=subnet-... \\\n"
        f"    RegistrationToken={REGISTRATION}",
    ),
    Target(
        "static-ec2-terraform",
        "static",
        "ec2",
        "terraform",
        f"export TF_VAR_registration_token={REGISTRATION}\n"
        "terraform init\n"
        "terraform apply -var vpc_id=vpc-... -var subnet_id=subnet-...",
    ),
    Target("static-cli", "static", "cli", "kirocrew"),
    Target(
        "pool-ecs-cloudformation",
        "pool",
        "ecs",
        "cloudformation",
        "aws cloudformation deploy --stack-name kirocrew-runner-pool \\\n"
        "  --template-file runner-pool.yaml --capabilities CAPABILITY_IAM \\\n"
        "  --parameter-overrides VpcId=vpc-... SubnetIds=subnet-a,subnet-b \\\n"
        f"    EnrollmentToken={ENROLLMENT} ScaleToken={SCALE}",
    ),
    Target(
        "pool-ecs-terraform",
        "pool",
        "ecs",
        "terraform",
        f"export TF_VAR_enrollment_token={ENROLLMENT} TF_VAR_scale_token={SCALE}\n"
        "terraform init\n"
        'terraform apply -var vpc_id=vpc-... -var \'subnet_ids=["subnet-a","subnet-b"]\'',
    ),
    Target(
        "pool-ec2-cloudformation",
        "pool",
        "ec2",
        "cloudformation",
        "aws cloudformation deploy --stack-name kirocrew-runner-pool \\\n"
        "  --template-file runner-pool.yaml --capabilities CAPABILITY_IAM \\\n"
        "  --parameter-overrides VpcId=vpc-... SubnetIds=subnet-a,subnet-b \\\n"
        f"    EnrollmentToken={ENROLLMENT} ScaleToken={SCALE}",
    ),
    Target(
        "pool-ec2-terraform",
        "pool",
        "ec2",
        "terraform",
        f"export TF_VAR_enrollment_token={ENROLLMENT} TF_VAR_scale_token={SCALE}\n"
        "terraform init\n"
        'terraform apply -var vpc_id=vpc-... -var \'subnet_ids=["subnet-a","subnet-b"]\'',
    ),
    Target(
        "pool-eks-helm",
        "pool",
        "kubernetes",
        "helm",
        "helm install kirocrew-runners ./kirocrew-runner-pool \\\n"
        "  --namespace kirocrew-runners --create-namespace \\\n"
        f"  --set enrollmentToken={ENROLLMENT} \\\n"
        f"  --set scaleToken={SCALE}",
    ),
    Target("sandbox-e2b", "sandbox", "e2b", "e2b", cloud_sandboxes.template_command()),
)

_TOKENS = {"static": ["registration"], "pool": ["enrollment", "scale"], "sandbox": []}


def _files(target_id: str) -> tuple[tuple[str, str], ...]:
    """One target's files, as (path relative to its folder, text)."""
    if target_id == "sandbox-e2b":
        return (
            (cloud_sandboxes.TEMPLATE_FILE, cloud_sandboxes.template_dockerfile()),
            (cloud_sandboxes.TEMPLATE_BUILD_FILE, cloud_sandboxes.template_build_script()),
        )
    root = TEMPLATES_DIR / target_id
    if not root.is_dir():
        return ()
    paths = [path for path in root.rglob("*") if path.is_file()]
    # A chart's values come first: they are what an admin edits.
    paths.sort(key=lambda path: (path.name != "values.yaml", path.as_posix()))
    return tuple(
        (path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")) for path in paths
    )


def render(text: str, *, server: str, image: str, pool_id: Optional[str]) -> str:
    """``text`` with this server's values where the shipped examples have theirs."""
    out = text.replace(EXAMPLE_IMAGE, image).replace(EXAMPLE_SERVER, server.rstrip("/"))
    if pool_id:
        out = out.replace(EXAMPLE_POOL, pool_id)
    return out


def _command(target: Target, server: str, image: str) -> str:
    if target.id == "static-docker":
        return commands.docker_command(server, "--token", REGISTRATION, image=image)
    if target.id == "static-cli":
        return commands.cli_command(server, "--token", REGISTRATION, image=image)
    return target.command


def catalog(
    public_url: str, *, pool_id: Optional[str] = None, image: Optional[str] = None
) -> list[dict[str, Any]]:
    """Every target, its files and its deploy command, filled in for this server."""
    image = image or commands.runner_image()
    out: list[dict[str, Any]] = []
    for target in TARGETS:
        out.append(
            {
                "id": target.id,
                "kind": target.kind,
                "platform": target.platform,
                "tool": target.tool,
                "command": _command(target, public_url, image),
                "tokens": list(_TOKENS[target.kind]),
                "files": [
                    {
                        "path": path,
                        "content": render(text, server=public_url, image=image, pool_id=pool_id),
                    }
                    for path, text in _files(target.id)
                ],
            }
        )
    return out
