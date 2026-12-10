# © 2026 Canonical Ltd.

variable "model_uuid" {
  description = "UUID of the Juju model to deploy Landscape Server to."
  type        = string
}

variable "landscape_server" {
  description = "Configuration for the Landscape Server charm."
  type = object({
    app_name   = optional(string, "landscape-server")
    channel    = optional(string, "24.04/stable")
    charm_name = optional(string, "landscape-server")
    config = optional(map(string), {
      landscape_ppa    = "ppa:landscape/self-hosted-24.04"
      root_url         = "https://landscape.local/"
      autoregistration = "true"
    })
    constraints = optional(string, "arch=amd64")
    resources   = optional(map(string), {})
    revision    = optional(number)
    base        = optional(string, "ubuntu@24.04")
    units       = optional(number, 1)
  })

  default = {}
}

variable "postgresql" {
  description = "Configuration for the PostgreSQL charm. Set to null to skip deployment."
  type = object({
    app_name = optional(string, "postgresql")
    channel  = optional(string, "14/stable")
    config = optional(map(string), {
      plugin_plpython3u_enable     = "true"
      plugin_ltree_enable          = "true"
      plugin_intarray_enable       = "true"
      plugin_debversion_enable     = "true"
      plugin_pg_trgm_enable        = "true"
      experimental_max_connections = "500"
    })
    constraints = optional(string, "arch=amd64")
    resources   = optional(map(string), {})
    revision    = optional(number)
    base        = optional(string, "ubuntu@22.04")
    units       = optional(number, 1)
    machines    = optional(set(string))
  })

  default  = {}
  nullable = true

}

variable "haproxy" {
  description = "Configuration for the HAProxy charm. Set to null to skip deployment."
  type = object({
    app_name    = optional(string, "haproxy")
    channel     = optional(string, "latest/stable")
    config      = optional(map(string), {})
    constraints = optional(string, "arch=amd64")
    resources   = optional(map(string), {})
    revision    = optional(number)
    base        = optional(string, "ubuntu@24.04")
    units       = optional(number, 1)
    machines    = optional(set(string))
  })

  default  = {}
  nullable = true
}

variable "rabbitmq_server" {
  description = "Configuration for the RabbitMQ charm. Set to null to skip deployment."
  type = object({
    app_name = optional(string, "rabbitmq-server")
    channel  = optional(string, "3.12/stable")
    config = optional(map(string), {
      consumer-timeout = "259200000"
    })
    constraints = optional(string, "arch=amd64")
    resources   = optional(map(string), {})
    revision    = optional(number)
    base        = optional(string, "ubuntu@24.04")
    units       = optional(number, 1)
    machines    = optional(set(string))
  })

  default  = {}
  nullable = true
}
