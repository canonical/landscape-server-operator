# © 2026 Canonical Ltd.

mock_provider "juju" {
  mock_data "juju_charm" {
    defaults = {
      revision = 134
    }
  }
}

run "provides_relations" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "24.04/stable"
    revision   = 134
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.provides.cos_agent == "cos-agent"
    error_message = "Should provide cos-agent relation"
  }

  assert {
    condition     = output.provides.data == "data"
    error_message = "Should provide data relation"
  }

  assert {
    condition     = output.provides.hosted == "hosted"
    error_message = "Should provide hosted relation"
  }

  assert {
    condition     = output.provides.nrpe_external_master == "nrpe-external-master"
    error_message = "Should provide nrpe-external-master relation"
  }

  assert {
    condition     = output.provides.website == "website"
    error_message = "Should provide website relation"
  }

  assert {
    condition     = !can(output.provides.debarchive) && !can(output.provides.task_handler)
    error_message = "24.04 should not provide debarchive or task-handler relations"
  }
}

run "requires_relations" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "24.04/stable"
    revision   = 134
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.application_dashboard == "application-dashboard"
    error_message = "Should require application-dashboard relation"
  }

  assert {
    condition     = output.requires.smtp == "smtp"
    error_message = "Should require smtp relation"
  }

  assert {
    condition     = output.requires.amqp == "amqp"
    error_message = "Should require the legacy amqp relation"
  }

  assert {
    condition     = output.requires.db == "db"
    error_message = "Should require the legacy db relation"
  }

  assert {
    condition     = output.requires.website == "website"
    error_message = "Should require the legacy website relation"
  }

  assert {
    condition     = !can(output.requires.inbound_amqp) && !can(output.requires.outbound_amqp)
    error_message = "24.04 should not have modern amqp relations"
  }

  assert {
    condition     = !can(output.requires.database) && !can(output.requires.certificates)
    error_message = "24.04 should not have modern database or certificates relations"
  }
}

run "explicit_revision_honored_without_channel_resolution" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "24.04/stable"
    revision   = 134
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = length(data.juju_charm.landscape_server) == 0 && juju_application.landscape_server.charm[0].revision == 134
    error_message = "An explicit revision must be honored without resolving the channel"
  }
}

run "unpinned_channel_resolves_revision_for_deployment" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "24.04/stable"
    revision   = null
    base       = "ubuntu@24.04"
  }

  assert {
    condition = (
      data.juju_charm.landscape_server[0].charm == "landscape-server" &&
      data.juju_charm.landscape_server[0].channel == "24.04/stable" &&
      data.juju_charm.landscape_server[0].base == "ubuntu@24.04" &&
      data.juju_charm.landscape_server[0].architecture == "amd64"
    )
    error_message = "The lookup must use the selected charm, channel, base, and architecture"
  }

  assert {
    condition     = juju_application.landscape_server.charm[0].revision == 134
    error_message = "The application must deploy the resolved revision"
  }
}

run "channel_lookup_uses_selected_platform" {
  command = plan

  variables {
    model_uuid  = uuid()
    charm_name  = "landscape-server-alternative"
    channel     = "24.04/stable"
    base        = "ubuntu@22.04"
    constraints = "cores=2 arch=arm64 mem=4G"
  }

  assert {
    condition = (
      data.juju_charm.landscape_server[0].charm == "landscape-server-alternative" &&
      data.juju_charm.landscape_server[0].base == "ubuntu@22.04" &&
      data.juju_charm.landscape_server[0].architecture == "arm64"
    )
    error_message = "The channel lookup must respect a non-default charm, base, and architecture"
  }
}

run "channel_lookup_defaults_to_amd64_without_arch_constraint" {
  command = plan

  variables {
    model_uuid  = uuid()
    constraints = "cores=2 mem=4G"
  }

  assert {
    condition     = data.juju_charm.landscape_server[0].architecture == "amd64"
    error_message = "The channel lookup must default to amd64 when constraints do not specify an architecture"
  }
}
