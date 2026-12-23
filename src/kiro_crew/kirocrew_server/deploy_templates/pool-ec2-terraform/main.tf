# A Kiro Crew Server runner pool on EC2 Auto Scaling: an Auto Scaling group
# of runner instances, each running the runner image with Docker in Docker, and
# a one-instance scaler group that sets the runner group's desired capacity from
# the pool's demand and protects busy instances from scale-in.
#
#   export TF_VAR_enrollment_token=pcs_pool_... TF_VAR_scale_token=pcs_scale_...
#   terraform init
#   terraform apply -var vpc_id=vpc-... -var 'subnet_ids=["subnet-a","subnet-b"]'
#
# Set max_runners to the pool's autoscale maximum. The subnets need a route out
# to the server and to the image registry (a NAT gateway, or public subnets with
# assign_public_ip = true). Nothing reaches the instances: their security group
# has no inbound rule; use Session Manager to get a shell.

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

variable "pool_id" {
  description = "The pool's id (p-...), from the Runners page."
  type        = string
  default     = "p-REPLACE-WITH-POOL-ID"
}

variable "enrollment_token" {
  description = "The pool's enrollment token (pcs_pool_...)."
  type        = string
  sensitive   = true
  validation {
    condition     = startswith(var.enrollment_token, "pcs_pool_")
    error_message = "enrollment_token must be a pool enrollment token (pcs_pool_...)."
  }
}

variable "scale_token" {
  description = "The pool's scale token (pcs_scale_...)."
  type        = string
  sensitive   = true
  validation {
    condition     = startswith(var.scale_token, "pcs_scale_")
    error_message = "scale_token must be a pool scale token (pcs_scale_...)."
  }
}

variable "vpc_id" {
  type = string
}

variable "subnet_ids" {
  type = list(string)
}

variable "assign_public_ip" {
  type    = bool
  default = false
}

variable "max_runners" {
  description = "The most runner instances; match the pool's autoscale maximum."
  type        = number
  default     = 10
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

variable "scaler_instance_type" {
  type    = string
  default = "t3.micro"
}

variable "runner_image" {
  type    = string
  default = "ghcr.io/kirodotdev/kirocrew-runner:stable"
}

variable "name" {
  description = "Prefix for the resources this makes."
  type        = string
  default     = "kirocrew-runner-pool"
}

data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

locals {
  region       = split(":", aws_secretsmanager_secret.enrollment.arn)[3]
  account      = split(":", aws_secretsmanager_secret.enrollment.arn)[4]
  partition    = split(":", aws_secretsmanager_secret.enrollment.arn)[1]
  runner_group = "${var.name}-runners"
}

resource "aws_secretsmanager_secret" "enrollment" {
  name_prefix             = "${var.name}-enrollment-"
  description             = "The runner pool's enrollment token."
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "enrollment" {
  secret_id     = aws_secretsmanager_secret.enrollment.id
  secret_string = var.enrollment_token
}

resource "aws_secretsmanager_secret" "scale" {
  name_prefix             = "${var.name}-scale-"
  description             = "The runner pool's scale token."
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "scale" {
  secret_id     = aws_secretsmanager_secret.scale.id
  secret_string = var.scale_token
}

data "aws_iam_policy_document" "ec2" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "runner" {
  name_prefix        = "${var.name}-runner-"
  assume_role_policy = data.aws_iam_policy_document.ec2.json
}

resource "aws_iam_role_policy_attachment" "runner_ssm" {
  role       = aws_iam_role.runner.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "read_enrollment" {
  name = "read-enrollment-token"
  role = aws_iam_role.runner.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = aws_secretsmanager_secret.enrollment.arn
    }]
  })
}

resource "aws_iam_instance_profile" "runner" {
  name_prefix = "${var.name}-runner-"
  role        = aws_iam_role.runner.name
}

resource "aws_iam_role" "scaler" {
  name_prefix        = "${var.name}-scaler-"
  assume_role_policy = data.aws_iam_policy_document.ec2.json
}

resource "aws_iam_role_policy_attachment" "scaler_ssm" {
  role       = aws_iam_role.scaler.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "scale_runner_group" {
  name = "scale-runner-group"
  role = aws_iam_role.scaler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = aws_secretsmanager_secret.scale.arn
      },
      {
        Effect   = "Allow"
        Action   = [
          "autoscaling:SetDesiredCapacity",
          "autoscaling:SetInstanceProtection",
          "autoscaling:TerminateInstanceInAutoScalingGroup",
        ]
        Resource = "arn:${local.partition}:autoscaling:${local.region}:${local.account}:autoScalingGroup:*:autoScalingGroupName/${local.runner_group}"
      },
    ]
  })
}

resource "aws_iam_instance_profile" "scaler" {
  name_prefix = "${var.name}-scaler-"
  role        = aws_iam_role.scaler.name
}

resource "aws_security_group" "pool" {
  name_prefix = "${var.name}-"
  description = "Kiro Crew runner pool (outbound only)"
  vpc_id      = var.vpc_id
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_launch_template" "runner" {
  name_prefix   = "${var.name}-runner-"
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
    security_groups             = [aws_security_group.pool.id]
    associate_public_ip_address = var.assign_public_ip
  }
  tag_specifications {
    resource_type = "instance"
    tags          = { Name = "kirocrew-runner" }
  }
  # Each instance starts one runner, named for its instance id so the scaler can
  # protect the instances whose runners hold a lease. The token goes in through
  # the environment, never the command line, so it is not in the process list.
  user_data = base64encode(<<-EOT
    #!/bin/bash
    set -euo pipefail
    dnf install -y docker
    systemctl enable --now docker
    IMDS=http://169.254.169.254/latest
    T=$(curl -sS -X PUT "$IMDS/api/token" -H 'X-aws-ec2-metadata-token-ttl-seconds: 300')
    INSTANCE_ID=$(curl -sS -H "X-aws-ec2-metadata-token: $T" "$IMDS/meta-data/instance-id")
    ENROLL=$(aws secretsmanager get-secret-value --region ${local.region} \
      --secret-id ${aws_secretsmanager_secret.enrollment.arn} --query SecretString --output text)
    KIROCREW_SERVER_ENROLLMENT_TOKEN="$ENROLL" docker run -d \
      --name kirocrew-runner --restart unless-stopped --privileged \
      -e KIROCREW_SERVER_ENROLLMENT_TOKEN \
      -v kirocrew-runner:/home/kirocrew \
      -v kirocrew-engine:/var/lib/kirocrew-engine \
      ${var.runner_image} \
      --server ${var.server_url} --name "$INSTANCE_ID" --lease-image ${var.runner_image}
  EOT
  )
}

resource "aws_autoscaling_group" "runners" {
  name                = local.runner_group
  min_size            = 0
  max_size            = var.max_runners
  vpc_zone_identifier = var.subnet_ids
  launch_template {
    id      = aws_launch_template.runner.id
    version = aws_launch_template.runner.latest_version
  }
  # The scaler owns the desired capacity and each instance's scale-in protection.
  lifecycle {
    ignore_changes = [desired_capacity]
  }
  depends_on = [aws_secretsmanager_secret_version.enrollment]
}

resource "aws_launch_template" "scaler" {
  name_prefix   = "${var.name}-scaler-"
  image_id      = data.aws_ssm_parameter.al2023.value
  instance_type = var.scaler_instance_type
  iam_instance_profile {
    arn = aws_iam_instance_profile.scaler.arn
  }
  # 2 hops, so the scaler's container reaches the instance's credentials.
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }
  network_interfaces {
    device_index                = 0
    security_groups             = [aws_security_group.pool.id]
    associate_public_ip_address = var.assign_public_ip
  }
  tag_specifications {
    resource_type = "instance"
    tags          = { Name = "kirocrew-runner-scaler" }
  }
  user_data = base64encode(<<-EOT
    #!/bin/bash
    set -euo pipefail
    dnf install -y docker
    systemctl enable --now docker
    SCALE=$(aws secretsmanager get-secret-value --region ${local.region} \
      --secret-id ${aws_secretsmanager_secret.scale.arn} --query SecretString --output text)
    KIROCREW_SERVER_SCALE_TOKEN="$SCALE" docker run -d \
      --name kirocrew-scaler --restart unless-stopped --init --user 1000 \
      -e KIROCREW_SERVER_SCALE_TOKEN -e AWS_REGION=${local.region} \
      --entrypoint kirocrew ${var.runner_image} \
      server scaler --server ${var.server_url} --pool ${var.pool_id} \
      --asg ${local.runner_group}
  EOT
  )
}

resource "aws_autoscaling_group" "scaler" {
  name_prefix         = "${var.name}-scaler-"
  min_size            = 1
  max_size            = 1
  vpc_zone_identifier = var.subnet_ids
  launch_template {
    id      = aws_launch_template.scaler.id
    version = aws_launch_template.scaler.latest_version
  }
  depends_on = [aws_autoscaling_group.runners, aws_secretsmanager_secret_version.scale]
}

output "runner_group" {
  description = "The scaler sets this group's desired capacity from the pool's demand."
  value       = aws_autoscaling_group.runners.name
}

output "runner_launch_template_id" {
  value = aws_launch_template.runner.id
}
