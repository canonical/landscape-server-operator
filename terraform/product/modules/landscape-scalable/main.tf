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
  units       = var.landscape_server.machines == null ? var.landscape_server.units : null
  machines    = var.landscape_server.machines
}

module "haproxy" {
  source      = "git::https://github.com/canonical/haproxy-operator.git//terraform/charm/haproxy?ref=haproxy-rev555"
  model_uuid  = var.model_uuid
  config      = var.haproxy.config
  app_name    = var.haproxy.app_name
  channel     = var.haproxy.channel
  constraints = var.haproxy.constraints
  revision    = var.haproxy.revision
  base        = var.haproxy.base
  units       = var.haproxy.machines == null ? var.haproxy.units : null
  machines    = var.haproxy.machines

  count = var.haproxy != null && var.haproxy_route_offer_url == null ? 1 : 0
}

module "postgresql" {
  source      = "git::https://github.com/canonical/postgresql-operator.git//terraform?ref=v16/1.376.0"
  juju_model  = var.model_uuid
  config      = var.postgresql.config
  app_name    = var.postgresql.app_name
  channel     = var.postgresql.channel
  constraints = var.postgresql.constraints
  revision    = var.postgresql.revision
  base        = var.postgresql.base
  units       = var.postgresql.machines == null ? var.postgresql.units : null
  machines    = var.postgresql.machines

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

locals {
  has_modern_amqp_relations = try(module.landscape_server.requires.inbound_amqp, null) != null && try(module.landscape_server.requires.outbound_amqp, null) != null
}

resource "juju_integration" "landscape_server_inbound_amqp" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.inbound_amqp
  }

  application {
    name = juju_application.rabbitmq_server[0].name
  }

  depends_on = [module.landscape_server, juju_application.rabbitmq_server]

  count = var.rabbitmq_server != null && local.has_modern_amqp_relations ? 1 : 0
}

resource "juju_integration" "landscape_server_outbound_amqp" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.outbound_amqp
  }

  application {
    name = juju_application.rabbitmq_server[0].name
  }

  depends_on = [module.landscape_server, juju_application.rabbitmq_server]

  count = var.rabbitmq_server != null && local.has_modern_amqp_relations ? 1 : 0
}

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

  count = var.rabbitmq_server != null && !local.has_modern_amqp_relations ? 1 : 0
}

resource "juju_integration" "landscape_server_haproxy" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.provides.website
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].requires.reverseproxy.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && !local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_appserver_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.appserver_haproxy_route
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_pingserver_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.pingserver_haproxy_route
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_message_server_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.message_server_haproxy_route
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_api_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.api_haproxy_route
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_package_upload_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = try(module.landscape_server.requires.package_upload_haproxy_route, null)
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route && local.has_package_upload_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_repository_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = try(module.landscape_server.requires.repository_haproxy_route, null)
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route && local.has_repository_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_hostagent_messenger_haproxy_route_https_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.hostagent_messenger_haproxy_route
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && local.hostagent_messenger_https ? 1 : 0
}

resource "juju_integration" "landscape_server_hostagent_messenger_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.hostagent_messenger_haproxy_route
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = "haproxy-route-tcp"
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_tcp_offer_url == null && local.has_haproxy_route && local.enable_hostagent_messenger && !local.hostagent_messenger_route_https ? 1 : 0
}

resource "juju_integration" "landscape_server_ubuntu_installer_attach_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.ubuntu_installer_attach_haproxy_route
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_offer_url == null && local.installer_attach_https ? 1 : 0
}

resource "juju_integration" "landscape_server_ubuntu_installer_attach_haproxy_route_tcp_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.ubuntu_installer_attach_haproxy_route
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = "haproxy-route-tcp"
  }

  depends_on = [module.landscape_server, module.haproxy]

  count = var.haproxy != null && var.haproxy_route_tcp_offer_url == null && local.has_haproxy_route && local.installer_attach_tcp ? 1 : 0
}

# ubuntu-installer-attach and hostagent-messenger serve TLS themselves, so haproxy
# re-encrypts to them using the certificate issued to the unit through this relation
resource "juju_integration" "landscape_server_grpc_certificates" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.certificates
  }

  application {
    name = local.tls_certificates_provider_name
  }

  depends_on = [module.landscape_server, juju_application.tls_certificates]

  count = local.has_tls_certificate_provider && (local.installer_attach_https || local.hostagent_messenger_https) ? 1 : 0
}

moved {
  from = juju_integration.landscape_server_ubuntu_installer_attach_certificates
  to   = juju_integration.landscape_server_grpc_certificates
}

# A cross-model haproxy can't verify the gRPC backends' certificates unless it
# trusts the CA that issued them, so offer that CA for its receive-ca-certs endpoint
resource "juju_offer" "tls_certificates_send_ca_cert" {
  model_uuid       = var.model_uuid
  application_name = local.tls_certificates_provider_name
  endpoints        = ["send-ca-cert"]

  count = length(juju_integration.landscape_server_grpc_certificates) > 0 && var.haproxy_route_offer_url != null ? 1 : 0
}

resource "juju_integration" "landscape_server_appserver_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.appserver_haproxy_route
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [
    module.landscape_server,
    juju_integration.landscape_server_pingserver_haproxy_route_lbaas,
    juju_integration.landscape_server_message_server_haproxy_route_lbaas,
    juju_integration.landscape_server_api_haproxy_route_lbaas,
    juju_integration.landscape_server_package_upload_haproxy_route_lbaas,
    juju_integration.landscape_server_repository_haproxy_route_lbaas,
    juju_integration.landscape_server_hostagent_messenger_haproxy_route_https_lbaas,
    juju_integration.landscape_server_ubuntu_installer_attach_haproxy_route_lbaas,
  ]

  count = var.haproxy_route_offer_url != null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_pingserver_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.pingserver_haproxy_route
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_offer_url != null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_message_server_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.message_server_haproxy_route
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_offer_url != null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_api_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.api_haproxy_route
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_offer_url != null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_package_upload_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = try(module.landscape_server.requires.package_upload_haproxy_route, null)
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_offer_url != null && local.has_haproxy_route && local.has_package_upload_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_repository_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = try(module.landscape_server.requires.repository_haproxy_route, null)
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_offer_url != null && local.has_haproxy_route && local.has_repository_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_server_hostagent_messenger_haproxy_route_https_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.hostagent_messenger_haproxy_route
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_offer_url != null && local.hostagent_messenger_https ? 1 : 0
}

resource "juju_integration" "landscape_server_hostagent_messenger_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.hostagent_messenger_haproxy_route
  }

  application {
    offer_url = var.haproxy_route_tcp_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_tcp_offer_url != null && local.has_haproxy_route && local.enable_hostagent_messenger && !local.hostagent_messenger_route_https ? 1 : 0
}

resource "juju_integration" "landscape_server_ubuntu_installer_attach_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.ubuntu_installer_attach_haproxy_route
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_offer_url != null && local.installer_attach_https ? 1 : 0
}

resource "juju_integration" "landscape_server_ubuntu_installer_attach_haproxy_route_tcp_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.ubuntu_installer_attach_haproxy_route
  }

  application {
    offer_url = var.haproxy_route_tcp_offer_url
  }

  depends_on = [module.landscape_server]

  count = var.haproxy_route_tcp_offer_url != null && local.has_haproxy_route && local.installer_attach_tcp ? 1 : 0
}

locals {
  has_modern_pg_interface          = can(module.landscape_server.requires.database)
  has_haproxy_route                = coalesce(module.landscape_server.has_modern_haproxy_interface, false)
  has_package_upload_haproxy_route = try(module.landscape_server.requires.package_upload_haproxy_route, null) != null
  has_repository_haproxy_route     = try(module.landscape_server.requires.repository_haproxy_route, null) != null
  # The debarchive and task-handler relations were added to landscape-server
  # at different times (rev 357 and rev 447 respectively); skip the companion
  # charms when the deployed revision/channel predates its relation
  deploy_debarchive          = var.landscape_debarchive != null && module.landscape_server.has_debarchive_relation
  deploy_task_handler        = var.landscape_task_handler != null && module.landscape_server.has_task_handler_relation
  enable_hostagent_messenger = try(var.landscape_server.config["enable_hostagent_messenger"], "false") == "true"
  enable_ubuntu_installer    = try(var.landscape_server.config["enable_ubuntu_installer_attach"], "false") == "true"

  has_tls_certificate_provider   = var.tls_certificates != null || var.tls_certificates_app_name != null
  tls_certificates_provider_name = local.deploy_tls_certificates ? juju_application.tls_certificates[0].name : var.tls_certificates_app_name

  # ubuntu-installer-attach is served over HTTPS only when there is a certificate
  # provider to issue its certificate and the deployed revision supports it
  installer_attach_https = local.has_tls_certificate_provider && local.enable_ubuntu_installer && try(module.landscape_server.requires.certificates, null) != null

  # Newer revisions route hostagent-messenger over HTTPS (haproxy-route
  # interface); older ones route it over haproxy-route-tcp
  hostagent_messenger_route_https = module.landscape_server.has_hostagent_messenger_https
  hostagent_messenger_https       = local.has_tls_certificate_provider && local.enable_hostagent_messenger && local.hostagent_messenger_route_https

  # Revisions without a certificates endpoint expose the installer-attach endpoint
  # as haproxy-route-tcp; newer ones expose haproxy-route, which cannot connect to it
  installer_attach_tcp = local.has_haproxy_route && local.enable_ubuntu_installer && try(module.landscape_server.requires.certificates, null) == null

  # deploy the certificates app if haproxy, task-handler or a gRPC HTTPS route is present
  deploy_tls_certificates = var.tls_certificates != null && ((var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route) || local.deploy_task_handler || local.installer_attach_https || local.hostagent_messenger_https)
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

  count = var.postgresql != null && !local.has_modern_pg_interface ? 1 : 0

  depends_on = [module.landscape_server, module.postgresql]

}

resource "juju_integration" "landscape_server_postgresql_modern" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.database
  }

  application {
    name     = module.postgresql[0].application_name
    endpoint = module.postgresql[0].provides.database
  }

  depends_on = [module.landscape_server, module.postgresql]

  count = var.postgresql != null && local.has_modern_pg_interface && var.pgbouncer == null ? 1 : 0

}

resource "juju_application" "tls_certificates" {
  name        = var.tls_certificates.app_name
  model_uuid  = var.model_uuid
  units       = var.tls_certificates.machines == null ? 1 : null
  machines    = var.tls_certificates.machines
  constraints = var.tls_certificates.constraints

  charm {
    name     = var.tls_certificates.charm_name
    revision = var.tls_certificates.revision
    channel  = var.tls_certificates.channel
    base     = var.tls_certificates.base
  }

  count = local.deploy_tls_certificates ? 1 : 0
}

resource "juju_integration" "haproxy_certificates" {
  model_uuid = var.model_uuid

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].requires.certificates.endpoint
  }

  application {
    name = local.tls_certificates_provider_name
  }

  depends_on = [module.haproxy, juju_application.tls_certificates]

  count = local.has_tls_certificate_provider && var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "haproxy_receive_ca_certs" {
  model_uuid = var.model_uuid

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].requires.receive_ca_certs.endpoint
  }

  application {
    name = local.tls_certificates_provider_name
  }

  depends_on = [module.haproxy, juju_application.tls_certificates]

  count = local.has_tls_certificate_provider && var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route ? 1 : 0
}

resource "juju_application" "pgbouncer_debarchive" {
  name       = "${var.pgbouncer.app_name}-debarchive"
  model_uuid = var.model_uuid
  config     = var.pgbouncer.config

  charm {
    name     = "pgbouncer"
    revision = var.pgbouncer.revision
    channel  = var.pgbouncer.channel
    base     = var.pgbouncer.base
  }

  lifecycle {
    # It's a subordinate
    ignore_changes = [units]
  }

  count = var.pgbouncer != null && local.deploy_debarchive && local.has_modern_pg_interface ? 1 : 0
}

resource "juju_application" "pgbouncer_server" {
  name       = "${var.pgbouncer.app_name}-server"
  model_uuid = var.model_uuid
  config     = var.pgbouncer.config

  charm {
    name     = "pgbouncer"
    revision = var.pgbouncer.revision
    channel  = var.pgbouncer.channel
    base     = var.pgbouncer.base
  }

  lifecycle {
    # It's a subordinate
    ignore_changes = [units]
  }

  count = var.pgbouncer != null && local.has_modern_pg_interface ? 1 : 0
}

resource "juju_integration" "landscape_debarchive_pgbouncer" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_debarchive[0].name
    endpoint = "database"
  }

  application {
    name     = juju_application.pgbouncer_debarchive[0].name
    endpoint = "database"
  }

  depends_on = [juju_application.landscape_debarchive, juju_application.pgbouncer_debarchive]

  count = var.pgbouncer != null && local.deploy_debarchive && local.has_modern_pg_interface ? 1 : 0
}

resource "juju_integration" "landscape_server_pgbouncer" {
  model_uuid = var.model_uuid

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.requires.database
  }

  application {
    name     = juju_application.pgbouncer_server[0].name
    endpoint = "database"
  }

  depends_on = [module.landscape_server, juju_application.pgbouncer_server]

  count = var.pgbouncer != null && local.has_modern_pg_interface ? 1 : 0
}

resource "juju_integration" "pgbouncer_debarchive_postgresql" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.pgbouncer_debarchive[0].name
    endpoint = "backend-database"
  }

  application {
    name     = module.postgresql[0].application_name
    endpoint = module.postgresql[0].provides.database
  }

  depends_on = [juju_application.pgbouncer_debarchive, module.postgresql]

  count = var.pgbouncer != null && local.deploy_debarchive && var.postgresql != null && local.has_modern_pg_interface ? 1 : 0
}

resource "juju_integration" "pgbouncer_server_postgresql" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.pgbouncer_server[0].name
    endpoint = "backend-database"
  }

  application {
    name     = module.postgresql[0].application_name
    endpoint = module.postgresql[0].provides.database
  }

  depends_on = [juju_application.pgbouncer_server, module.postgresql]

  count = var.pgbouncer != null && var.postgresql != null && local.has_modern_pg_interface ? 1 : 0
}

resource "juju_application" "landscape_debarchive" {
  name        = var.landscape_debarchive.app_name
  model_uuid  = var.model_uuid
  units       = var.landscape_debarchive.machines == null ? var.landscape_debarchive.units : null
  machines    = var.landscape_debarchive.machines
  constraints = var.landscape_debarchive.constraints
  config      = var.landscape_debarchive.config

  expose {}

  charm {
    name     = var.landscape_debarchive.charm_name
    revision = var.landscape_debarchive.revision
    channel  = var.landscape_debarchive.channel
    base     = var.landscape_debarchive.base
  }

  count = local.deploy_debarchive ? 1 : 0
}

resource "juju_integration" "landscape_debarchive_landscape_server" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_debarchive[0].name
    endpoint = "landscape-server"
  }

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.provides.debarchive
  }

  depends_on = [juju_application.landscape_debarchive, module.landscape_server]

  count = local.deploy_debarchive ? 1 : 0
}

resource "juju_integration" "landscape_debarchive_postgresql" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_debarchive[0].name
    endpoint = "database"
  }

  application {
    name     = module.postgresql[0].application_name
    endpoint = module.postgresql[0].provides.database
  }

  depends_on = [juju_application.landscape_debarchive, module.postgresql]

  count = local.deploy_debarchive && var.postgresql != null ? 1 : 0
}

resource "juju_integration" "landscape_debarchive_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_debarchive[0].name
    endpoint = "debarchive-haproxy-route"
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = module.haproxy[0].provides.haproxy_route.endpoint
  }

  depends_on = [juju_application.landscape_debarchive, module.haproxy]

  count = local.deploy_debarchive && var.haproxy != null && var.haproxy_route_offer_url == null && local.has_haproxy_route ? 1 : 0
}

resource "juju_integration" "landscape_debarchive_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_debarchive[0].name
    endpoint = "debarchive-haproxy-route"
  }

  application {
    offer_url = var.haproxy_route_offer_url
  }

  depends_on = [juju_application.landscape_debarchive]

  count = local.deploy_debarchive && var.haproxy_route_offer_url != null && local.has_haproxy_route ? 1 : 0
}

resource "juju_application" "landscape_task_handler" {
  name        = var.landscape_task_handler.app_name
  model_uuid  = var.model_uuid
  units       = var.landscape_task_handler.machines == null ? var.landscape_task_handler.units : null
  machines    = var.landscape_task_handler.machines
  constraints = var.landscape_task_handler.constraints
  config      = var.landscape_task_handler.config

  expose {}

  charm {
    name     = var.landscape_task_handler.charm_name
    revision = var.landscape_task_handler.revision
    channel  = var.landscape_task_handler.channel
    base     = var.landscape_task_handler.base
  }

  count = local.deploy_task_handler ? 1 : 0
}

resource "juju_integration" "landscape_task_handler_landscape_server" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_task_handler[0].name
    endpoint = "landscape-server"
  }

  application {
    name     = module.landscape_server.app_name
    endpoint = module.landscape_server.provides.task_handler
  }

  depends_on = [juju_application.landscape_task_handler, module.landscape_server]

  count = local.deploy_task_handler ? 1 : 0
}

resource "juju_integration" "landscape_task_handler_postgresql" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_task_handler[0].name
    endpoint = "task-db"
  }

  application {
    name     = module.postgresql[0].application_name
    endpoint = module.postgresql[0].provides.database
  }

  depends_on = [juju_application.landscape_task_handler, module.postgresql]

  count = local.deploy_task_handler && var.postgresql != null ? 1 : 0
}

resource "juju_integration" "landscape_task_handler_certificates" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_task_handler[0].name
    endpoint = "certificates"
  }

  application {
    name = local.tls_certificates_provider_name
  }

  depends_on = [juju_application.landscape_task_handler, juju_application.tls_certificates]

  count = local.deploy_task_handler && local.has_tls_certificate_provider ? 1 : 0
}

resource "juju_integration" "landscape_task_handler_grpc_haproxy_route_in_model" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_task_handler[0].name
    endpoint = "grpc-haproxy-route"
  }

  application {
    name     = module.haproxy[0].app_name
    endpoint = "haproxy-route-tcp"
  }

  depends_on = [juju_application.landscape_task_handler, module.haproxy]

  count = local.deploy_task_handler && var.haproxy != null && var.haproxy_route_tcp_offer_url == null ? 1 : 0
}

resource "juju_integration" "landscape_task_handler_grpc_haproxy_route_lbaas" {
  model_uuid = var.model_uuid

  application {
    name     = juju_application.landscape_task_handler[0].name
    endpoint = "grpc-haproxy-route"
  }

  application {
    offer_url = var.haproxy_route_tcp_offer_url
  }

  depends_on = [juju_application.landscape_task_handler]

  count = local.deploy_task_handler && var.haproxy_route_tcp_offer_url != null ? 1 : 0
}
