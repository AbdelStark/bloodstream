# terraform test, without an AWS account: the provider is a mock.
mock_provider "aws" {
  mock_data "aws_subnet" {
    defaults = {
      vpc_id            = "vpc-1"
      availability_zone = "eu-west-3a"
    }
  }
  mock_data "aws_region" { defaults = { region = "eu-west-3" } }
  mock_data "aws_partition" { defaults = { partition = "aws" } }
  mock_data "aws_caller_identity" { defaults = { account_id = "123456789012" } }
  mock_data "aws_ssm_parameter" { defaults = { value = "ami-0123456789abcdef0" } }
  mock_data "aws_iam_policy_document" { defaults = { json = "{}" } }
  mock_resource "aws_network_interface" { defaults = { private_ip = "10.0.0.9" } }
  mock_resource "aws_iam_role" { defaults = { arn = "arn:aws:iam::123456789012:role/x" } }
  mock_resource "aws_ebs_volume" { defaults = { id = "vol-0abc" } }
}

variables {
  members = { a = "subnet-a", b = "subnet-b", c = "subnet-c" }
  release = {
    url    = "https://example.com/bloodstream.tar.gz"
    sha256 = "0000000000000000000000000000000000000000000000000000000000000000"
  }
  token_parameters = { tokens = "/bloodstream/tokens", follow = "/bloodstream/follow" }
}

run "creates_three_members" {
  assert {
    condition     = length(aws_instance.member) == 3 && length(aws_ebs_volume.member) == 3
    error_message = "every member has an instance and a volume"
  }
  assert {
    condition     = output.servers == "10.0.0.9:7433,10.0.0.9:7433,10.0.0.9:7433"
    error_message = output.servers
  }
  assert {
    condition     = strcontains(aws_instance.member["b"].user_data, "export NODE='b'") && strcontains(aws_instance.member["b"].user_data, "Elastic_Block_Store_vol0abc'")
    error_message = "the setup script knows its member and its volume"
  }
  assert {
    condition     = strcontains(aws_instance.member["a"].user_data, "export MAX_BYTES='42949672960'")
    error_message = "the limit is 80 % of 50 GiB"
  }
  assert {
    condition     = alltrue([for i in aws_instance.member : i.metadata_options[0].http_tokens == "required" && i.root_block_device[0].encrypted]) && alltrue([for v in aws_ebs_volume.member : v.encrypted])
    error_message = "encrypted disks, and no metadata without a token"
  }
  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.clients) + length(aws_vpc_security_group_ingress_rule.networks) + length(aws_vpc_security_group_ingress_rule.metrics) == 0
    error_message = "nobody gets in by default"
  }
}

run "snapshots" {
  command = plan
  assert {
    condition     = aws_dlm_lifecycle_policy.snapshots[0].policy_details[0].schedule[0].retain_rule[0].count == 7 && alltrue([for v in aws_ebs_volume.member : v.tags["bloodstream:snapshots"] == "bloodstream"])
    error_message = "every volume gets a snapshot a day, and a week of them stays"
  }
}

run "no_snapshots" {
  command = plan
  variables {
    snapshots = null
  }
  assert {
    condition     = length(aws_dlm_lifecycle_policy.snapshots) == 0
    error_message = "none if nobody wants them"
  }
}

# A new version must not touch running members by itself.
run "a_new_version_waits" {
  command = plan
  variables {
    instance_type = "c7i.xlarge"
    release = {
      url    = "https://example.com/new.tar.gz"
      sha256 = "1111111111111111111111111111111111111111111111111111111111111111"
    }
  }
  assert {
    condition     = !strcontains(aws_instance.member["a"].user_data, "new.tar.gz") && aws_instance.member["a"].instance_type == "c7i.large"
    error_message = "the instances would all change at once"
  }
}

# The member that is replaced takes it, and the others stay.
run "one_by_one" {
  variables {
    release = {
      url    = "https://example.com/new.tar.gz"
      sha256 = "1111111111111111111111111111111111111111111111111111111111111111"
    }
  }
  plan_options {
    replace = [aws_instance.member["a"]]
  }
  assert {
    condition     = strcontains(aws_instance.member["a"].user_data, "new.tar.gz")
    error_message = "the new instance has the old version"
  }
  assert {
    condition     = !strcontains(aws_instance.member["b"].user_data, "new.tar.gz") && aws_instance.member["b"].id == run.creates_three_members.instance_ids["b"]
    error_message = "another member changed too"
  }
}

run "four_members_are_refused" {
  command = plan
  variables {
    members = { a = "subnet-a", b = "subnet-b", c = "subnet-c", d = "subnet-d" }
  }
  expect_failures = [var.members]
}

run "the_internet_is_refused" {
  command = plan
  variables {
    client_cidr_blocks = ["0.0.0.0/0"]
  }
  expect_failures = [var.client_cidr_blocks]
}

run "a_release_needs_its_hash" {
  command = plan
  variables {
    release = { url = "https://example.com/x.tar.gz", sha256 = "" }
  }
  expect_failures = [var.release]
}
