# © 2026 Canonical Ltd.

mock_provider "juju" {
  mock_data "juju_charm" {
    defaults = {
      revision = 134
    }
  }
}

variables {
  model_uuid = uuid()
  landscape_server = {
    revision = 134
  }
  haproxy         = {}
  postgresql      = {}
  rabbitmq_server = {}
}

run "validate_all_modules_created" {
  command = plan

  assert {
    condition     = module.landscape_server != null
    error_message = "Landscape server module should be created"
  }

  assert {
    condition     = length(module.haproxy) == 1
    error_message = "HAProxy module should be created"
  }

  assert {
    condition     = length(module.postgresql) == 1
    error_message = "PostgreSQL module should be created"
  }

  assert {
    condition     = length(juju_application.rabbitmq_server) == 1
    error_message = "RabbitMQ application should be created"
  }
}

run "validate_legacy_integrations_created" {
  command = plan

  assert {
    condition     = length(juju_integration.landscape_server_haproxy) == 1
    error_message = "Landscape-HAProxy integration should be created"
  }

  assert {
    condition     = length(juju_integration.landscape_server_postgresql_legacy) == 1
    error_message = "Legacy Landscape-PostgreSQL integration should be created"
  }

  assert {
    condition     = length(juju_integration.landscape_server_rabbitmq_server) == 1
    error_message = "Legacy Landscape-RabbitMQ integration should be created"
  }
}

run "validate_legacy_haproxy_endpoints" {
  command = plan

  assert {
    condition     = sort([for a in juju_integration.landscape_server_haproxy[0].application : a.endpoint]) == sort(["website", "reverseproxy"])
    error_message = "The HAProxy integration should wire landscape-server website to haproxy reverseproxy"
  }
}

run "validate_legacy_postgresql_endpoints" {
  command = plan

  assert {
    condition     = sort([for a in juju_integration.landscape_server_postgresql_legacy[0].application : a.endpoint]) == sort(["db", "db-admin"])
    error_message = "The PostgreSQL integration should wire landscape-server db to postgresql db-admin"
  }
}

run "validate_haproxy_skipped_when_null" {
  command = plan

  variables {
    haproxy = null
  }

  assert {
    condition     = length(module.haproxy) == 0
    error_message = "HAProxy module should not be created when haproxy is null"
  }

  assert {
    condition     = length(juju_integration.landscape_server_haproxy) == 0
    error_message = "No haproxy integration should be created when haproxy is null"
  }
}

run "validate_postgresql_skipped_when_null" {
  command = plan

  variables {
    postgresql = null
  }

  assert {
    condition     = length(module.postgresql) == 0
    error_message = "PostgreSQL module should not be created when postgresql is null"
  }

  assert {
    condition     = length(juju_integration.landscape_server_postgresql_legacy) == 0
    error_message = "No postgresql integration should be created when postgresql is null"
  }
}

run "validate_rabbitmq_skipped_when_null" {
  command = plan

  variables {
    rabbitmq_server = null
  }

  assert {
    condition     = length(juju_application.rabbitmq_server) == 0
    error_message = "RabbitMQ application should not be created when rabbitmq_server is null"
  }

  assert {
    condition     = length(juju_integration.landscape_server_rabbitmq_server) == 0
    error_message = "No RabbitMQ integration should be created when rabbitmq_server is null"
  }
}
