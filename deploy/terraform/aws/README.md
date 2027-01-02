# bloodstream on AWS

A cluster on EC2 for Terraform 1.9 or OpenTofu 1.9 and later. Each member has an address and an encrypted volume that outlive its instance.

**Nobody has applied this module to a real account for a real service yet.** Its tests run against a mock of AWS. Its setup script is tested on three machines with Amazon Linux, as containers. Read the plan before you apply it. It costs money: three instances, three volumes and three alarms.

Create the two secrets yourself, so that they never get into the state of Terraform:

```sh
bloodstream token all --role admin                 # prints the token, and its entry for the file
aws ssm put-parameter --type SecureString --name /bloodstream/tokens --value file://tokens.json
aws ssm put-parameter --type SecureString --name /bloodstream/follow --value bs_…
```

```hcl
module "bloodstream" {
  source = "git::https://github.com/AbdelStark/bloodstream//deploy/terraform/aws?ref=v0.2.0"

  # One subnet in each availability zone.
  members = {
    a = "subnet-…"
    b = "subnet-…"
    c = "subnet-…"
  }
  release = {
    url    = "https://github.com/AbdelStark/bloodstream/releases/download/v0.2.0/bloodstream-0.2.0-x86_64-unknown-linux-musl.tar.gz"
    sha256 = "…" # from SHA256SUMS of the release
  }
  token_parameters = {
    tokens = "/bloodstream/tokens"
    follow = "/bloodstream/follow"
  }
  client_security_group_ids = { agents = "sg-…" }
}

output "servers" { value = module.bloodstream.servers }
```

The subnets need a way to the internet or to endpoints of S3 and SSM, for the release, the packages and the tokens. Nobody can connect until you name clients. There is no SSH: `aws ssm start-session --target INSTANCE` opens a shell.

The traffic is not encrypted by bloodstream. Most current instance types encrypt what goes between them inside a VPC, and the AWS documentation lists them. Across VPCs use a VPN or [HAProxy](../../haproxy.cfg).

## Snapshots

The Data Lifecycle Manager makes a snapshot of every volume each day and keeps seven of each. `snapshots = { every_hours = 6, keep = 28 }` changes that, and `snapshots = null` turns it off. A snapshot is what a loss of power would leave, and the server recovers from it in the same way.

To go back to one: create a volume from it, attach it to the first member and mount it. Stop `bloodstream` on all members and move what is in `/var/lib/bloodstream` of each away. Then, on the first one, `bloodstream restore /mnt/snapshot --dir /var/lib/bloodstream`, give the files to the user `bloodstream`, and start all members. Snapshots of different members can differ by the last moments. Every one has what was confirmed before it, except that of a member that was behind.

## Later

**Upgrade, or change a setting.** Change `release`, `instance_type` or whatever it is. A plan shows nothing for it, on purpose, because Terraform would change all members at once. Replace them one after the other:

```sh
terraform apply -replace='module.bloodstream.aws_instance.member["a"]'
curl -fs http://ADDRESS_OF_A:7434/readyz      # go on only when this answers "ready"
```

The new instance finds the volume and the address of the old one.

**New tokens.** Put them into the parameter. Every member reads it again within about five minutes, without a restart. A new token for the members themselves needs a restart of each.

**A larger volume.** Raise `volume.size`, apply, and on each member run `sudo resize2fs` on the device. The new limit for the logs, 80 % of the size, comes with the next replacement.

**Delete everything.** `terraform destroy` stops at the volumes, because they have `prevent_destroy`.
