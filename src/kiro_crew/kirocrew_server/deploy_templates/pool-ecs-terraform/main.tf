# A Kiro Crew Server runner pool on ECS Fargate: an ECS cluster whose runner
# service the pool's scaler sizes to the pool's demand. Each runner task serves
# one lease and exits, and the service starts a fresh one in its place.
#
#   export TF_VAR_enrollment_token=pcs_pool_... TF_VAR_scale_token=pcs_scale_...
#   terraform init
#   terraform apply -var vpc_id=vpc-... -var 'subnet_ids=["subnet-a","subnet-b"]'
#
# Fargate allows no nested containers, so the runners run lease commands as
# their own user (--engine none) and are ephemeral: make the pool with isolation
# "ephemeral". A busy task protects itself from scale-in while it holds its lease.
# The subnets need a route out to the server and to the image registry (a NAT
# gateway, or public subnets with assign_public_ip = true).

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

variable "runner_image" {
  type    = string
  default = "ghcr.io/kirodotdev/kirocrew-runner:stable"
}

variable "runner_cpu" {
  description = "CPU units per runner task (1024 = 1 vCPU)."
  type        = number
  default     = 4096
}

variable "runner_memory" {
  description = "Memory per runner task in MiB."
  type        = number
  default     = 16384
}

variable "runner_storage" {
  description = "Ephemeral storage per runner task in GiB (21 to 200)."
  type        = number
  default     = 200
}

variable "cpu_architecture" {
  type    = string
  default = "X86_64"
}

variable "name" {
  description = "Prefix for the resources this makes."
  type        = string
  default     = "kirocrew-runner-pool"
}

locals {
  region       = split(":", aws_ecs_cluster.pool.arn)[3]
  account      = split(":", aws_ecs_cluster.pool.arn)[4]
  partition    = split(":", aws_ecs_cluster.pool.arn)[1]
  service_name = "kirocrew-runner"
  network = {
    subnets          = var.subnet_ids
    security_groups  = [aws_security_group.pool.id]
    assign_public_ip = var.assign_public_ip
  }
}

resource "aws_ecs_cluster" "pool" {
  name = var.name
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_cloudwatch_log_group" "pool" {
  name              = "/kirocrew/${var.name}"
  retention_in_days = 30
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

data "aws_iam_policy_document" "ecs_tasks" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name_prefix        = "${var.name}-exec-"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "read_tokens" {
  name = "read-pool-tokens"
  role = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = [aws_secretsmanager_secret.enrollment.arn, aws_secretsmanager_secret.scale.arn]
    }]
  })
}

resource "aws_iam_role" "runner" {
  name_prefix        = "${var.name}-runner-"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks.json
}

resource "aws_iam_role_policy" "protect_own_task" {
  name = "protect-own-task"
  role = aws_iam_role.runner.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["ecs:UpdateTaskProtection", "ecs:GetTaskProtection"]
      Resource = "arn:${local.partition}:ecs:${local.region}:${local.account}:task/${aws_ecs_cluster.pool.name}/*"
    }]
  })
}

resource "aws_iam_role" "scaler" {
  name_prefix        = "${var.name}-scaler-"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks.json
}

resource "aws_iam_role_policy" "set_runner_count" {
  name = "set-runner-count"
  role = aws_iam_role.scaler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "ecs:UpdateService"
      Resource = "arn:${local.partition}:ecs:${local.region}:${local.account}:service/${aws_ecs_cluster.pool.name}/${local.service_name}"
    }]
  })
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

resource "aws_ecs_task_definition" "runner" {
  family                   = "${var.name}-runner"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.runner_cpu
  memory                   = var.runner_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.runner.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = var.cpu_architecture
  }
  ephemeral_storage {
    size_in_gib = var.runner_storage
  }
  container_definitions = jsonencode([{
    name       = "runner"
    image      = var.runner_image
    essential  = true
    user       = "1000"
    entryPoint = ["tini", "--", "kirocrew", "server", "runner"]
    command = [
      "--server=${var.server_url}",
      "--engine=none",
      "--ephemeral",
      "--protect=ecs",
      "--state-dir=/home/kirocrew/runner",
    ]
    secrets = [{
      name      = "KIROCREW_SERVER_ENROLLMENT_TOKEN"
      valueFrom = aws_secretsmanager_secret.enrollment.arn
    }]
    stopTimeout     = 120
    linuxParameters = { capabilities = { drop = ["ALL"] } }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.pool.name
        awslogs-region        = local.region
        awslogs-stream-prefix = "runner"
      }
    }
  }])
}

resource "aws_ecs_service" "runner" {
  name            = local.service_name
  cluster         = aws_ecs_cluster.pool.id
  launch_type     = "FARGATE"
  task_definition = aws_ecs_task_definition.runner.arn
  desired_count   = 0
  network_configuration {
    subnets          = local.network.subnets
    security_groups  = local.network.security_groups
    assign_public_ip = local.network.assign_public_ip
  }
  # The scaler owns the count.
  lifecycle {
    ignore_changes = [desired_count]
  }
}

resource "aws_ecs_task_definition" "scaler" {
  family                   = "${var.name}-scaler"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.scaler.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = var.cpu_architecture
  }
  container_definitions = jsonencode([{
    name       = "scaler"
    image      = var.runner_image
    essential  = true
    user       = "1000"
    entryPoint = ["tini", "--", "kirocrew", "server", "scaler"]
    command = [
      "--server=${var.server_url}",
      "--pool=${var.pool_id}",
      "--ecs-cluster=${aws_ecs_cluster.pool.name}",
      "--ecs-service=${local.service_name}",
    ]
    secrets = [{
      name      = "KIROCREW_SERVER_SCALE_TOKEN"
      valueFrom = aws_secretsmanager_secret.scale.arn
    }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.pool.name
        awslogs-region        = local.region
        awslogs-stream-prefix = "scaler"
      }
    }
  }])
}

resource "aws_ecs_service" "scaler" {
  name            = "${local.service_name}-scaler"
  cluster         = aws_ecs_cluster.pool.id
  launch_type     = "FARGATE"
  task_definition = aws_ecs_task_definition.scaler.arn
  desired_count   = 1
  network_configuration {
    subnets          = local.network.subnets
    security_groups  = local.network.security_groups
    assign_public_ip = local.network.assign_public_ip
  }
  depends_on = [aws_ecs_service.runner, aws_secretsmanager_secret_version.scale]
}

output "cluster" {
  value = aws_ecs_cluster.pool.name
}

output "runner_service" {
  description = "The scaler sets this service's desired count from the pool's demand."
  value       = aws_ecs_service.runner.name
}

output "logs" {
  value = aws_cloudwatch_log_group.pool.name
}
