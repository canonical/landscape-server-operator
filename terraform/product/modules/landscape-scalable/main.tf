# © 2026 Canonical Ltd.

module "landscape_server" {
  source      = "../../../charm"
  model_uuid  = var.model_uuid
  config      = var.landscape_server.config
  app_name    = var.landscape_server.app_name
  channel     = var.landscape_server.channel
  constraints = var.landscape_server.constraints
  revision    = var.landscape_server.revision
  base        = var.landscape_server.base
  charm_name  = var.landscape_server.charm_name
  units       = var.landscape_server.units
}

module "haproxy" {
  source      = "git::https://github.com/canonical/haproxy-operator.git//terraform/charm/haproxy?ref=haproxy-rev331"
  model_uuid  = var.model_uuid
  config      = var.haproxy.config
  app_name    = var.haproxy.app_name
  channel     = var.haproxy.channel
  constraints = var.haproxy.constraints
  revision    = var.haproxy.revision
  base        = var.haproxy.base
  units       = var.haproxy.units
  # machines is not supported by the external haproxy module (haproxy-rev331)

  count = var.haproxy != null ? 1 : 0
}

module "postgresql" {
  source        = "git::https://github.com/canonical/postgresql-operator.git//terraform?ref=v16/1.305.0"
  juju_model    = var.model_uuid
  config        = var.postgresql.config
  app_name      = var.postgresql.app_name
  channel       = var.postgresql.channel
  constraints   = var.postgresql.constraints
  revision      = var.postgresql.revision
  base          = var.postgresql.base
  units         = var.postgresql.units
  enable_expose = false
  # machines is not supported by the external postgresql module (v16/1.305.0)

  count = var.postgresql != null ? 1 : 0
}

# TODO: Replace with internal charm module if/when it's created
resource "juju_application" "rabbitmq_server" {
  name        = var.rabbitmq_server.app_name
  model_uuid  = var.model_uuid
  units       = var.rabbitmq_server.machines == null ? var.rabbitmq_server.units : null
  machines    = var.rabbitmq_server.machines
  constraints = var.rabbitmq_server.constraints
  config      = var.rabbitmq_server.config

  charm {
    name     = "rabbitmq-server"
    revision = var.rabbitmq_server.revision
    channel  = var.rabbitmq_server.channel
    base     = var.rabbitmq_server.base
  }

  count = var.rabbitmq_server != null ? 1 : 0
}

# Legacy (24.04) integrations: landscape-server uses the legacy pgsql db
# endpoint, the website/reverseproxy HAProxy interface, and a single amqp
# endpoint. The modern (26.04+) endpoints do not exist on 24.04 revisions.

# TODO: update when RMQ charm module exists
resource "juju_integration" "landscape_server_rabbitmq_server" {
  model_uuid = var.model_uuid

  application {
    name = module.landscape_server.app_name
  }

  application {
    name = juju_application.rabbitmq_server[0].name
  }

  depends_on = [module.landscape_server, juju_application.rabbitmq_server]

  count = var.rabbitmq_server != null ? 1 : 0
}

resource "juju_integration" "landscape_server_haproxy" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.provides.website
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].requires.reverseproxy
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null ? 1 : 0
}

resource "juju_integration" "landscape_server_postgresql_legacy" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.db
  }

  application {
    name     = module.postgresql[0].application_name
    endpoint = "db-admin"
  }

  depends_on = [module.landscape_server, module.postgresql]

  count = var.postgresql != null ? 1 : 0
}
