# © 2026 Canonical Ltd.

variable "model_uuid" {
  description = "UUID of the Juju model to deploy Landscape Server to."
  type        = string
}

variable "landscape_server" {
  description = "Configuration for the Landscape Server charm."
  type = object({
    app_name   = optional(string, "landscape-server")
    channel    = optional(string, "26.04/stable")
    charm_name = optional(string, "landscape-server")
    config = optional(map(string), {
      landscape_ppa    = "ppa:landscape/self-hosted-26.04"
      root_url         = "https://landscape.local/"
      autoregistration = "true"
    })
    constraints = optional(string, "arch=amd64")
    resources   = optional(map(string), {})
    revision    = optional(number)
    base        = optional(string, "ubuntu@24.04")
    units       = optional(number, 1)
    machines    = optional(set(string))
  })

  default = {}
}

variable "postgresql" {
  description = "Configuration for the PostgreSQL charm. Set to null to skip deployment."
  type = object({
    app_name = optional(string, "postgresql")
    channel  = optional(string, "16/stable")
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
    base        = optional(string, "ubuntu@24.04")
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
    channel     = optional(string, "2.8/stable")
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

variable "haproxy_route_offer_url" {
  description = "Offer URL for the haproxy-route endpoint from a cross-model haproxy deployment (LBaaS). Set to null to skip."
  type        = string
  default     = null
  nullable    = true
}

variable "haproxy_route_tcp_offer_url" {
  description = "Offer URL for the haproxy-route-tcp endpoint from a cross-model haproxy deployment (LBaaS), used for the task-handler grpc backend, and for the hostagent-messenger and ubuntu-installer-attach backends on charm revisions that predate HTTPS support. Set to null to skip."
  type        = string
  default     = null
  nullable    = true
}

variable "rabbitmq_server" {
  description = "Configuration for the RabbitMQ charm. Set to null to skip deployment."
  type = object({
    app_name = optional(string, "rabbitmq-server")
    channel  = optional(string, "latest/edge")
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

variable "pgbouncer" {
  description = "Configuration for the PgBouncer charm. Set to null to skip deployment. PgBouncer is a subordinate charm and does not have its own units."
  type = object({
    app_name = optional(string, "pgbouncer")
    channel  = optional(string, "1/stable")
    config   = optional(map(string), {})
    revision = optional(number)
    base     = optional(string, "ubuntu@24.04")
  })

  default  = null
  nullable = true
}

variable "tls_certificates" {
  description = "Configuration for the certificates charm to deploy and integrate with Landscape Server, HAProxy, and the task handler. Set to null when using tls_certificates_app_name or to skip certificate integration."
  type = object({
    app_name    = optional(string, "tls-certificates")
    channel     = optional(string, "1/stable")
    charm_name  = optional(string, "self-signed-certificates")
    constraints = optional(string, "arch=amd64")
    revision    = optional(number)
    base        = optional(string, "ubuntu@24.04")
    machines    = optional(set(string))
  })

  default  = {}
  nullable = true
}

variable "tls_certificates_app_name" {
  description = "Name of an existing TLS certificates application in the same model. It must expose certificates and send-ca-cert endpoints. Set tls_certificates to null when using an existing application."
  type        = string
  default     = null
  nullable    = true

  validation {
    condition     = var.tls_certificates == null || var.tls_certificates_app_name == null
    error_message = "Set tls_certificates to null when using tls_certificates_app_name; the module cannot use two certificate providers."
  }
}

variable "landscape_debarchive" {
  description = "Configuration for the Landscape Debarchive charm. Set to null to skip deployment."
  type = object({
    app_name    = optional(string, "landscape-debarchive")
    channel     = optional(string, "latest/stable")
    charm_name  = optional(string, "landscape-debarchive")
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

variable "landscape_task_handler" {
  description = "Configuration for the Landscape Task Handler charm. Set to null to skip deployment."
  type = object({
    app_name    = optional(string, "landscape-task-handler")
    channel     = optional(string, "latest/stable")
    charm_name  = optional(string, "landscape-task-handler")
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
