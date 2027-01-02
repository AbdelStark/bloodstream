output "servers" {
  description = "What clients pass with -s. They find the primary among them."
  value       = join(",", [for n in local.names : "${aws_network_interface.member[n].private_ip}:7433"])
}

output "metrics" {
  description = "Targets for Prometheus."
  value       = [for n in local.names : "${aws_network_interface.member[n].private_ip}:7434"]
}

output "instance_ids" {
  description = "The instance of each member, for aws ssm start-session."
  value       = { for n in local.names : n => aws_instance.member[n].id }
}

output "security_group_id" {
  description = "The security group of the members."
  value       = aws_security_group.this.id
}
