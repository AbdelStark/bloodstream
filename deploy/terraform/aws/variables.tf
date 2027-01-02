variable "name" {
  description = "Begins the names of everything that the module creates."
  type        = string
  default     = "bloodstream"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,30}$", var.name))
    error_message = "Small letters, digits and -, at most 31, beginning with a letter."
  }
}

variable "members" {
  description = <<-E
    The members of the cluster, 3, 5, 7 or 9 of them: a name for each and the id of its subnet. Put
    them into different availability zones. The names cannot be changed later, and no member can be
    added or removed. To grow, found a new cluster from a backup.
  E
  type        = map(string)
  validation {
    condition     = contains([3, 5, 7, 9], length(var.members))
    error_message = "A cluster has 3, 5, 7 or 9 members."
  }
  validation {
    condition     = alltrue([for n in keys(var.members) : can(regex("^[A-Za-z0-9_-]{1,64}$", n))])
    error_message = "Names of members are letters, digits, _ and -."
  }
}

variable "release" {
  description = "The Linux archive of a release, and its SHA-256 from SHA256SUMS. The instances download it at their first start."
  type = object({
    url    = string
    sha256 = string
  })
  validation {
    condition     = startswith(var.release.url, "https://") && can(regex("^[0-9a-f]{64}$", var.release.sha256))
    error_message = "An https address, and 64 small hexadecimal digits."
  }
}

variable "token_parameters" {
  description = <<-E
    Names of two SecureString parameters in the SSM Parameter Store, which you create yourself so that
    no secret gets into the state. "tokens" holds the file for --tokens. "follow" holds the token that
    the members use among themselves, whose entry has the role "replica". The instances read them again
    every five minutes.
  E
  type = object({
    tokens = string
    follow = string
  })
  validation {
    condition     = startswith(var.token_parameters.tokens, "/") && startswith(var.token_parameters.follow, "/")
    error_message = "Use names that begin with /."
  }
}

variable "token_kms_key_arn" {
  description = "The key of these parameters, if it is not the default one of SSM."
  type        = string
  default     = null
}

variable "client_security_group_ids" {
  description = "Security groups whose members may connect as clients."
  type        = map(string)
  default     = {}
}

variable "client_cidr_blocks" {
  description = "Networks that may connect as clients. The traffic is not encrypted, so never the internet."
  type        = set(string)
  default     = []
  validation {
    condition     = !contains(var.client_cidr_blocks, "0.0.0.0/0")
    error_message = "bloodstream has no TLS. Do not open it to the internet."
  }
}

variable "metrics_security_group_ids" {
  description = "Security groups that may read /metrics, for Prometheus. It asks for no token."
  type        = map(string)
  default     = {}
}

variable "instance_type" {
  description = "Any x86-64 type. One thread does most of the work, so a fast core counts more than many."
  type        = string
  default     = "c7i.large"
}

variable "ami_id" {
  description = "An Amazon Linux 2023 image for x86-64. The newest one if null."
  type        = string
  default     = null
}

variable "volume" {
  description = "The gp3 volume of each member. Every confirmed message waits for its flush."
  type = object({
    size       = optional(number, 50)
    iops       = optional(number, 3000)
    throughput = optional(number, 125)
  })
  default  = {}
  nullable = false
}

variable "volume_kms_key_arn" {
  description = "The key for the volumes, if it is not the default one of EBS. They are always encrypted."
  type        = string
  default     = null
}

variable "snapshots" {
  description = "Snapshots of every volume, made by the Data Lifecycle Manager: how often, and how many to keep for each volume. None if null."
  type = object({
    every_hours = optional(number, 24)
    keep        = optional(number, 7)
  })
  default = {}
  validation {
    condition     = var.snapshots == null ? true : contains([1, 2, 3, 4, 6, 8, 12, 24], var.snapshots.every_hours) && var.snapshots.keep >= 1 && var.snapshots.keep <= 1000
    error_message = "every_hours is 1, 2, 3, 4, 6, 8, 12 or 24, and keep is 1 to 1000."
  }
}

variable "election_ms" {
  description = "Silence of the primary, in milliseconds, before the others choose a new one."
  type        = number
  default     = 1000
}

variable "tags" {
  description = "Tags for everything."
  type        = map(string)
  default     = {}
}
