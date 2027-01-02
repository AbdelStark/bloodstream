# A cluster of bloodstream on EC2. Each member has an address and a volume that outlive its instance,
# so an instance can be replaced at any time, one after the other. See README.md.

locals {
  names   = sort(keys(var.members))
  cluster = join(",", [for n in local.names : "${n}=${aws_network_interface.member[n].private_ip}:7433"])
  tags    = merge({ Name = var.name, "bloodstream:cluster" = var.name }, var.tags)
}

data "aws_partition" "this" {}
data "aws_region" "this" {}
data "aws_caller_identity" "this" {}

data "aws_subnet" "member" {
  for_each = var.members
  id       = each.value
}

data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

# Network

resource "aws_security_group" "this" {
  name_prefix = "${var.name}-"
  description = "Members of the bloodstream cluster ${var.name}"
  vpc_id      = values(data.aws_subnet.member)[0].vpc_id
  tags        = local.tags
  lifecycle {
    create_before_destroy = true
    precondition {
      condition     = length(distinct([for s in data.aws_subnet.member : s.vpc_id])) == 1
      error_message = "All subnets must be in the same VPC."
    }
  }
}

resource "aws_vpc_security_group_ingress_rule" "members" {
  security_group_id            = aws_security_group.this.id
  description                  = "the other members"
  referenced_security_group_id = aws_security_group.this.id
  ip_protocol                  = "tcp"
  from_port                    = 7433
  to_port                      = 7433
}

resource "aws_vpc_security_group_ingress_rule" "clients" {
  for_each                     = var.client_security_group_ids
  security_group_id            = aws_security_group.this.id
  description                  = "clients: ${each.key}"
  referenced_security_group_id = each.value
  ip_protocol                  = "tcp"
  from_port                    = 7433
  to_port                      = 7433
}

resource "aws_vpc_security_group_ingress_rule" "networks" {
  for_each          = var.client_cidr_blocks
  security_group_id = aws_security_group.this.id
  description       = "clients"
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = 7433
  to_port           = 7433
}

resource "aws_vpc_security_group_ingress_rule" "metrics" {
  for_each                     = var.metrics_security_group_ids
  security_group_id            = aws_security_group.this.id
  description                  = "metrics: ${each.key}"
  referenced_security_group_id = each.value
  ip_protocol                  = "tcp"
  from_port                    = 7434
  to_port                      = 7434
}

resource "aws_vpc_security_group_egress_rule" "members" {
  security_group_id            = aws_security_group.this.id
  description                  = "the other members"
  referenced_security_group_id = aws_security_group.this.id
  ip_protocol                  = "tcp"
  from_port                    = 7433
  to_port                      = 7433
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.this.id
  description       = "the release, updates of the system, and SSM"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_network_interface" "member" {
  for_each        = var.members
  subnet_id       = each.value
  security_groups = [aws_security_group.this.id]
  description     = "bloodstream ${var.name}, member ${each.key}"
  tags            = merge(local.tags, { Name = "${var.name}-${each.key}" })
}

# What the instances may do: read the two tokens, and be reached through the Session Manager.

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "tokens" {
  statement {
    actions = ["ssm:GetParameter"]
    resources = [for p in values(var.token_parameters) :
      "arn:${data.aws_partition.this.partition}:ssm:${data.aws_region.this.region}:${data.aws_caller_identity.this.account_id}:parameter${p}"
    ]
  }
  dynamic "statement" {
    for_each = var.token_kms_key_arn == null ? [] : [var.token_kms_key_arn]
    content {
      actions   = ["kms:Decrypt"]
      resources = [statement.value]
    }
  }
}

resource "aws_iam_role" "this" {
  name_prefix        = "${var.name}-"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = local.tags
}

resource "aws_iam_role_policy" "tokens" {
  name   = "tokens"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.tokens.json
}

resource "aws_iam_role_policy_attachment" "session_manager" {
  role       = aws_iam_role.this.name
  policy_arn = "arn:${data.aws_partition.this.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "this" {
  name_prefix = "${var.name}-"
  role        = aws_iam_role.this.name
  tags        = local.tags
}

# Members

resource "aws_ebs_volume" "member" {
  for_each          = var.members
  availability_zone = data.aws_subnet.member[each.key].availability_zone
  type              = "gp3"
  size              = var.volume.size
  iops              = var.volume.iops
  throughput        = var.volume.throughput
  encrypted         = true
  kms_key_id        = var.volume_kms_key_arn
  tags              = merge(local.tags, { Name = "${var.name}-${each.key}", "bloodstream:snapshots" = var.name })
  # The data. To delete it on purpose, remove this line in a copy of the module.
  lifecycle {
    prevent_destroy = true
  }
}

# A server that is started on a snapshot finds what it would find after a loss of power at that moment,
# and recovery is made for that.

data "aws_iam_policy_document" "assume_snapshots" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["dlm.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "snapshots" {
  count              = var.snapshots == null ? 0 : 1
  name_prefix        = "${var.name}-snapshots-"
  assume_role_policy = data.aws_iam_policy_document.assume_snapshots.json
  tags               = local.tags
}

resource "aws_iam_role_policy_attachment" "snapshots" {
  count      = var.snapshots == null ? 0 : 1
  role       = aws_iam_role.snapshots[0].name
  policy_arn = "arn:${data.aws_partition.this.partition}:iam::aws:policy/service-role/AWSDataLifecycleManagerServiceRole"
}

resource "aws_dlm_lifecycle_policy" "snapshots" {
  count              = var.snapshots == null ? 0 : 1
  description        = "Snapshots of bloodstream ${var.name}"
  execution_role_arn = aws_iam_role.snapshots[0].arn
  state              = "ENABLED"
  tags               = local.tags
  policy_details {
    resource_types = ["VOLUME"]
    target_tags    = { "bloodstream:snapshots" = var.name }
    schedule {
      name      = "${var.snapshots.keep} times every ${var.snapshots.every_hours} hours"
      copy_tags = true
      create_rule {
        interval = var.snapshots.every_hours
      }
      retain_rule {
        count = var.snapshots.keep
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.snapshots]
}

resource "aws_instance" "member" {
  for_each                = var.members
  ami                     = coalesce(var.ami_id, nonsensitive(data.aws_ssm_parameter.ami.value))
  instance_type           = var.instance_type
  iam_instance_profile    = aws_iam_instance_profile.this.name
  disable_api_termination = false
  ebs_optimized           = true
  tags                    = merge(local.tags, { Name = "${var.name}-${each.key}" })

  primary_network_interface {
    network_interface_id = aws_network_interface.member[each.key].id
  }
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  root_block_device {
    encrypted   = true
    volume_type = "gp3"
    tags        = local.tags
  }

  user_data = join("\n", [
    "#!/bin/bash",
    "export NODE='${each.key}'",
    "export CLUSTER='${local.cluster}'",
    "export ADDRESS='${aws_network_interface.member[each.key].private_ip}'",
    "export DEVICE='/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_${replace(aws_ebs_volume.member[each.key].id, "-", "")}'",
    "export RELEASE_URL='${var.release.url}'",
    "export RELEASE_SHA256='${var.release.sha256}'",
    "export TOKENS_PARAMETER='${var.token_parameters.tokens}'",
    "export FOLLOW_PARAMETER='${var.token_parameters.follow}'",
    "export AWS_REGION='${data.aws_region.this.region}'",
    "export ELECTION_MS='${var.election_ms}'",
    "export MAX_BYTES='${floor(var.volume.size * 1073741824 * 0.8)}'",
    file("${path.module}/setup.sh"),
  ])

  # A change here would replace or stop all members at once. They are replaced one by one instead, with
  # -replace, and then they take the new values.
  lifecycle {
    ignore_changes = [ami, instance_type, user_data]
  }
}

resource "aws_volume_attachment" "member" {
  for_each    = var.members
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.member[each.key].id
  instance_id = aws_instance.member[each.key].id
  # Ends the server and its file system in order before the volume leaves.
  stop_instance_before_detaching = true
}

# Moves an instance to other hardware if the hardware fails. The server comes back with its data.
resource "aws_cloudwatch_metric_alarm" "recover" {
  for_each            = var.members
  alarm_name          = "${var.name}-${each.key}-recover"
  alarm_description   = "Recovers the member ${each.key} when its host fails"
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed_System"
  dimensions          = { InstanceId = aws_instance.member[each.key].id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = ["arn:${data.aws_partition.this.partition}:automate:${data.aws_region.this.region}:ec2:recover"]
  tags                = local.tags
}
