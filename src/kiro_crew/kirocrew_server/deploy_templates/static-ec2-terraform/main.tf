# One static Kiro Crew Server runner on an EC2 instance, started from a
# launch template. The instance runs the runner image with Docker in Docker and
# registers with the server using a one-time registration token.
#
#   export TF_VAR_registration_token=pcreg_...
#   terraform init
#   terraform apply -var vpc_id=vpc-... -var subnet_id=subnet-...
#
# The subnet needs a route out to the server and to the image registry (a NAT
# gateway, or a public subnet with assign_public_ip = true). Nothing reaches the
# instance: its security group has no inbound rule; use Session Manager to get a
# shell. The registration token is spent on first start; the runner then keeps
# its own runner token on the instance, so a replaced instance needs a new one.

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0"
    }
  }
}

variable "server_url" {
  description = "The Kiro Crew Server's public https URL."
  type        = string
  default     = "https://crews.example.com"
}

variable "registration_token" {
  description = "A runner registration token (pcreg_...) from the portal's Runners page."
  type        = string
  sensitive   = true
  validation {
    condition     = startswith(var.registration_token, "pcreg_")
    error_message = "registration_token must be a runner registration token (pcreg_...)."
  }
}

variable "vpc_id" {
  type = string
}

variable "subnet_id" {
  type = string
}

variable "assign_public_ip" {
  type    = bool
  default = false
}

variable "instance_type" {
  description = "4 vCPU and 16 GiB serve about three chats at once."
  type        = string
  default     = "m7i.xlarge"
}

variable "volume_size" {
  description = "Root volume in GiB; lease workspaces and container images live here."
  type        = number
  default     = 200
}

variable "runner_image" {
  type    = string
  default = "ghcr.io/kirodotdev/kirocrew-runner:stable"
}

variable "name" {
  description = "Prefix for the resources this makes."
  type        = string
  default     = "kirocrew-runner"
}

data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "aws_secretsmanager_secret" "token" {
  name_prefix             = "${var.name}-registration-"
  description             = "The runner's one-time registration token."
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "token" {
  secret_id     = aws_secretsmanager_secret.token.id
  secret_string = var.registration_token
}

resource "aws_iam_role" "runner" {
  name_prefix = "${var.name}-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.runner.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "read_token" {
  name = "read-registration-token"
  role = aws_iam_role.runner.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = aws_secretsmanager_secret.token.arn
    }]
  })
}

resource "aws_iam_instance_profile" "runner" {
  name_prefix = "${var.name}-"
  role        = aws_iam_role.runner.name
}

resource "aws_security_group" "runner" {
  name_prefix = "${var.name}-"
  description = "Kiro Crew runner (outbound only)"
  vpc_id      = var.vpc_id
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_launch_template" "runner" {
  name_prefix   = "${var.name}-"
  image_id      = data.aws_ssm_parameter.al2023.value
  instance_type = var.instance_type
  iam_instance_profile {
    arn = aws_iam_instance_profile.runner.arn
  }
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_size = var.volume_size
      volume_type = "gp3"
      encrypted   = true
    }
  }
  network_interfaces {
    device_index                = 0
    subnet_id                   = var.subnet_id
    security_groups             = [aws_security_group.runner.id]
    associate_public_ip_address = var.assign_public_ip
  }
  tag_specifications {
    resource_type = "instance"
    tags          = { Name = var.name }
  }
  user_data = base64encode(<<-EOT
    #!/bin/bash
    set -euo pipefail
    dnf install -y docker
    systemctl enable --now docker
    IMDS=http://169.254.169.254/latest
    T=$(curl -sS -X PUT "$IMDS/api/token" -H 'X-aws-ec2-metadata-token-ttl-seconds: 300')
    INSTANCE_ID=$(curl -sS -H "X-aws-ec2-metadata-token: $T" "$IMDS/meta-data/instance-id")
    # The token goes in through the environment, never the command line, so it
    # is not in the instance's process list.
    RUNNER_TOKEN=$(aws secretsmanager get-secret-value --region ${split(":", aws_secretsmanager_secret.token.arn)[3]} \
      --secret-id ${aws_secretsmanager_secret.token.arn} --query SecretString --output text)
    KIROCREW_SERVER_RUNNER_TOKEN="$RUNNER_TOKEN" docker run -d \
      --name kirocrew-runner --restart unless-stopped --privileged \
      -e KIROCREW_SERVER_RUNNER_TOKEN \
      -v kirocrew-runner:/home/kirocrew \
      -v kirocrew-engine:/var/lib/kirocrew-engine \
      ${var.runner_image} \
      --server ${var.server_url} --name "$INSTANCE_ID" --lease-image ${var.runner_image}
  EOT
  )
}

resource "aws_instance" "runner" {
  launch_template {
    id      = aws_launch_template.runner.id
    version = aws_launch_template.runner.latest_version
  }
  # The token must be stored before the instance reads it at boot.
  depends_on = [aws_secretsmanager_secret_version.token]
}

output "instance_id" {
  description = "The runner is listed on the Runners page under this name."
  value       = aws_instance.runner.id
}

output "launch_template_id" {
  description = "The launch template the runner's instance starts from."
  value       = aws_launch_template.runner.id
}
