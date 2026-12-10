# © 2025 Canonical Ltd.

mock_provider "juju" {
  mock_data "juju_charm" {
    defaults = {
      revision = 529
    }
  }
}

run "modern_amqp_relations" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = 200
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.inbound_amqp == "inbound-amqp"
    error_message = "Modern revision should use inbound-amqp relation"
  }

  assert {
    condition     = output.requires.outbound_amqp == "outbound-amqp"
    error_message = "Modern revision should use outbound-amqp relation"
  }

  assert {
    condition     = try(output.requires.amqp, null) == null
    error_message = "Modern revision should not have legacy amqp relation"
  }
}

run "legacy_amqp_relations_by_revision" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = 141
    base       = "ubuntu@22.04"
  }

  assert {
    condition     = output.requires.amqp == "amqp"
    error_message = "Revision 141 should use legacy amqp relation"
  }

  assert {
    condition     = try(output.requires.inbound_amqp, null) == null
    error_message = "Legacy revision should not have inbound-amqp relation"
  }

  assert {
    condition     = try(output.requires.outbound_amqp, null) == null
    error_message = "Legacy revision should not have outbound-amqp relation"
  }
}

run "modern_amqp_relations_null_revision" {
  command = plan

  variables {
    model_uuid = uuid()
    revision   = null
  }

  assert {
    condition     = try(output.requires.amqp, null) == null
    error_message = "Null revision should not use legacy amqp relation"
  }

  assert {
    condition     = try(output.requires.inbound_amqp, null) != null
    error_message = "Null revision should have inbound-amqp relation"
  }

  assert {
    condition     = try(output.requires.outbound_amqp, null) != null
    error_message = "Null revision should have outbound-amqp relation"
  }
}

run "legacy_amqp_relations_by_channel" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "latest/stable"
    revision   = 200
    base       = "ubuntu@22.04"
  }

  assert {
    condition     = output.requires.amqp == "amqp"
    error_message = "Legacy channel should use legacy amqp relation"
  }

  assert {
    condition     = try(output.requires.inbound_amqp, null) == null
    error_message = "Legacy channel should not have inbound-amqp relation"
  }

  assert {
    condition     = try(output.requires.outbound_amqp, null) == null
    error_message = "Legacy channel should not have outbound-amqp relation"
  }
}

run "latest_stable_track_is_not_legacy_latest" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "latest-stable/stable"
    revision   = 643
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.inbound_amqp == "inbound-amqp" && output.requires.outbound_amqp == "outbound-amqp"
    error_message = "The latest-stable track is not the legacy latest track and must use the modern amqp relations"
  }

  assert {
    condition     = output.requires.database == "database"
    error_message = "The latest-stable track must use the modern postgres interface"
  }

  assert {
    condition     = output.has_modern_haproxy_interface == true
    error_message = "The latest-stable track must use the modern haproxy-route interface"
  }

  assert {
    condition     = output.has_debarchive_relation == true && output.has_task_handler_relation == true
    error_message = "The latest-stable track must provide the debarchive and task-handler relations"
  }
}

run "provides_relations" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 447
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
    condition     = output.provides.debarchive == "debarchive"
    error_message = "Should provide debarchive relation"
  }

  assert {
    condition     = output.provides.task_handler == "task-handler"
    error_message = "Should provide task-handler relation"
  }
}

run "application_dashboard_required" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "latest/stable"
    revision   = 100
    base       = "ubuntu@22.04"
  }

  assert {
    condition     = output.requires.application_dashboard == "application-dashboard"
    error_message = "Should always require application-dashboard relation"
  }

  assert {
    condition     = output.requires.smtp == "smtp"
    error_message = "Should always require smtp relation"
  }
}

run "amqp_threshold_edge_case" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = 142
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.inbound_amqp == "inbound-amqp"
    error_message = "Revision 142 should use modern amqp relations"
  }

  assert {
    condition     = output.requires.outbound_amqp == "outbound-amqp"
    error_message = "Revision 142 should use modern amqp relations"
  }
}

run "modern_postgres_relations" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = 213
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.database == "database"
    error_message = "Modern revision should have database relation"
  }

  assert {
    condition     = output.requires.db == "db"
    error_message = "Modern revision should have db relation"
  }
}

run "legacy_postgres_relations" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = 212
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.db == "db"
    error_message = "Legacy revision should have db relation"
  }

  assert {
    condition     = try(output.requires.database, null) == null
    error_message = "Legacy revision should not have database relation"
  }
}

run "modern_postgres_relations_null_revision" {
  command = plan

  variables {
    model_uuid = uuid()
    revision   = null
  }

  assert {
    condition     = output.requires.database == "database"
    error_message = "Null revision should have database relation"
  }

  assert {
    condition     = output.requires.db == "db"
    error_message = "Null revision should have db relation"
  }
}

run "in_model_haproxy_relations" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = 278
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.appserver_haproxy_route == "appserver-haproxy-route"
    error_message = "Rev 216+ should have appserver-haproxy-route relation"
  }

  assert {
    condition     = output.requires.pingserver_haproxy_route == "pingserver-haproxy-route"
    error_message = "Rev 216+ should have pingserver-haproxy-route relation"
  }

  assert {
    condition     = output.requires.message_server_haproxy_route == "message-server-haproxy-route"
    error_message = "Rev 216+ should have message-server-haproxy-route relation"
  }

  assert {
    condition     = output.requires.api_haproxy_route == "api-haproxy-route"
    error_message = "Rev 216+ should have api-haproxy-route relation"
  }

  assert {
    condition     = output.requires.package_upload_haproxy_route == "package-upload-haproxy-route"
    error_message = "Rev 216+ should have package-upload-haproxy-route relation"
  }

  assert {
    condition     = output.requires.repository_haproxy_route == "repository-haproxy-route"
    error_message = "Rev 216+ should have repository-haproxy-route relation"
  }

  assert {
    condition     = output.requires.hostagent_messenger_haproxy_route == "hostagent-messenger-haproxy-route"
    error_message = "Rev 216+ should have hostagent-messenger-haproxy-route relation"
  }

  assert {
    condition     = output.requires.ubuntu_installer_attach_haproxy_route == "ubuntu-installer-attach-haproxy-route"
    error_message = "Rev 216+ should have ubuntu-installer-attach-haproxy-route relation"
  }

  assert {
    condition     = try(output.requires.website, null) == null
    error_message = "Rev 216+ should not have legacy website relation"
  }
}

run "unused_route_relations_present_before_rev_711" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 710
    base       = "ubuntu@24.04"
  }

  assert {
    condition = (
      output.requires.package_upload_haproxy_route == "package-upload-haproxy-route" &&
      output.requires.repository_haproxy_route == "repository-haproxy-route"
    )
    error_message = "Revisions before 711 retain the package-upload and repository relations"
  }
}

run "unused_route_relations_removed_from_rev_711" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/edge"
    revision   = 711
    base       = "ubuntu@24.04"
  }

  assert {
    condition = (
      !contains(keys(output.requires), "package_upload_haproxy_route") &&
      !contains(keys(output.requires), "repository_haproxy_route")
    )
    error_message = "Revisions from 711 do not expose package-upload or repository relations"
  }

  assert {
    condition     = output.requires.api_haproxy_route == "api-haproxy-route"
    error_message = "Revisions from 711 retain the other haproxy-route relations"
  }
}

run "external_haproxy_relations" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = 277
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = try(output.requires.website, null) == "website"
    error_message = "Pre-216 should have legacy website relation"
  }

  assert {
    condition     = try(output.requires.load_balancer_certificates, null) == null
    error_message = "Pre-216 should not have load-balancer-certificates relation"
  }

  assert {
    condition     = try(output.requires.http_ingress, null) == null
    error_message = "Pre-216 should not have ingress relations"
  }
}

run "in_model_haproxy_null_revision" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = null
  }

  assert {
    condition     = can(output.requires.appserver_haproxy_route)
    error_message = "Null revision on 26.04/stable should have haproxy-route relations"
  }

  assert {
    condition     = !can(output.requires.website)
    error_message = "Null revision on 26.04/stable should not have legacy website relation"
  }
}

run "external_haproxy_null_revision" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "24.04/edge"
    revision   = null
  }

  assert {
    condition     = output.requires.website == "website"
    error_message = "Null revision on 24.04/edge should have legacy website relation"
  }

  assert {
    condition     = !can(output.requires.appserver_haproxy_route)
    error_message = "Null revision on 24.04/edge should not have haproxy-route relations"
  }
}


run "debarchive_relation_present_at_threshold" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 357
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_debarchive_relation == true
    error_message = "Rev 357 is the first published revision with the debarchive relation"
  }

  assert {
    condition     = output.provides.debarchive == "debarchive"
    error_message = "Rev 357 should provide the debarchive relation"
  }
}

run "debarchive_relation_absent_below_threshold" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 356
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_debarchive_relation == false
    error_message = "Rev 356 predates the debarchive relation"
  }

  assert {
    condition     = !can(output.provides.debarchive)
    error_message = "Rev 356 should not provide the debarchive relation"
  }
}

run "task_handler_relation_absent_between_debarchive_and_task_handler_thresholds" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 400
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_debarchive_relation == true
    error_message = "Rev 400 postdates the debarchive relation (added at 357)"
  }

  assert {
    condition     = output.has_task_handler_relation == false
    error_message = "Rev 400 predates the task-handler relation (added at 447), even though debarchive is present"
  }

  assert {
    condition     = output.provides.debarchive == "debarchive"
    error_message = "Rev 400 should provide the debarchive relation"
  }

  assert {
    condition     = !can(output.provides.task_handler)
    error_message = "Rev 400 should not provide the task-handler relation"
  }
}

run "task_handler_relation_present_at_threshold" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 447
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_task_handler_relation == true
    error_message = "Rev 447 is the first published revision with the task-handler relation"
  }

  assert {
    condition     = output.provides.task_handler == "task-handler"
    error_message = "Rev 447 should provide the task-handler relation"
  }
}

run "companion_relations_absent_for_legacy_channel" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "24.04/stable"
    revision   = 500
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_debarchive_relation == false
    error_message = "Legacy 24.04 channel should not have the debarchive relation regardless of revision"
  }

  assert {
    condition     = output.has_task_handler_relation == false
    error_message = "Legacy 24.04 channel should not have the task-handler relation regardless of revision"
  }

  assert {
    condition     = !can(output.provides.debarchive)
    error_message = "Legacy channels should not provide the debarchive relation"
  }

  assert {
    condition     = !can(output.provides.task_handler)
    error_message = "Legacy channels should not provide the task-handler relation"
  }
}

run "companion_relations_null_revision_modern_channel" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = null
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_debarchive_relation == true
    error_message = "Null revision on a modern channel should have the debarchive relation (latest will be deployed)"
  }

  assert {
    condition     = output.has_task_handler_relation == true
    error_message = "Null revision on a modern channel should have the task-handler relation (latest will be deployed)"
  }
}

run "has_modern_haproxy_interface_true_for_modern" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "25.10/edge"
    revision   = 278
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_modern_haproxy_interface == true
    error_message = "has_modern_haproxy_interface should be true for modern revisions"
  }
}

run "has_modern_haproxy_interface_false_for_legacy" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "24.04/edge"
    revision   = null
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_modern_haproxy_interface == false
    error_message = "has_modern_haproxy_interface should be false for legacy channels"
  }
}

run "has_modern_haproxy_interface_false_for_legacy_stable" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "24.04/stable"
    revision   = null
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.has_modern_haproxy_interface == false
    error_message = "has_modern_haproxy_interface should be false for legacy stable channels"
  }
}

run "grpc_https_before_rev_595" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 594
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = try(output.requires.certificates, null) == null && !output.has_hostagent_messenger_https
    error_message = "Revisions before 595 have no certificates relation or hostagent HTTPS route"
  }
}

run "installer_https_only_from_rev_595" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 598
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.certificates == "certificates" && !output.has_hostagent_messenger_https
    error_message = "Revisions 595 to 598 have the certificates relation but route hostagent-messenger over haproxy-route-tcp"
  }

  assert {
    condition     = length(data.juju_charm.landscape_server) == 0 && juju_application.landscape_server.charm[0].revision == 598
    error_message = "An explicit revision must be honored without resolving the channel"
  }
}

run "grpc_https_from_rev_599" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = 599
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = output.requires.certificates == "certificates" && output.has_hostagent_messenger_https
    error_message = "Revisions from 599 have the certificates relation and the hostagent HTTPS route, including on 26.04"
  }
}

run "grpc_https_on_unpinned_26_04_stable" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
    revision   = null
    base       = "ubuntu@24.04"
  }

  assert {
    condition     = try(output.requires.certificates, null) == null && !output.has_hostagent_messenger_https
    error_message = "An unpinned channel resolving to revision 529 must not assume gRPC HTTPS support"
  }

  assert {
    condition     = juju_application.landscape_server.charm[0].revision == 529
    error_message = "The application must deploy the same revision used for capability checks"
  }

  assert {
    condition = (
      data.juju_charm.landscape_server[0].charm == "landscape-server" &&
      data.juju_charm.landscape_server[0].channel == "26.04/stable" &&
      data.juju_charm.landscape_server[0].base == "ubuntu@24.04" &&
      data.juju_charm.landscape_server[0].architecture == "amd64"
    )
    error_message = "The lookup must use the selected charm, channel, base, and architecture"
  }
}

run "grpc_https_on_unpinned_modern_channel" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.10/candidate"
  }

  override_data {
    target = data.juju_charm.landscape_server[0]
    values = {
      revision = 625
    }
  }

  assert {
    condition     = output.requires.certificates == "certificates" && output.has_hostagent_messenger_https
    error_message = "An unpinned channel resolving to revision 625 must support both gRPC HTTPS routes"
  }

  assert {
    condition     = juju_application.landscape_server.charm[0].revision == 625
    error_message = "The application must use the resolved modern revision"
  }
}

run "unpinned_channel_respects_all_revision_gates" {
  command = plan

  variables {
    model_uuid = uuid()
    channel    = "26.04/stable"
  }

  override_data {
    target = data.juju_charm.landscape_server[0]
    values = {
      revision = 141
    }
  }

  assert {
    condition = (
      !output.has_debarchive_relation &&
      !output.has_task_handler_relation &&
      !output.has_modern_haproxy_interface &&
      !output.has_hostagent_messenger_https &&
      output.requires.amqp == "amqp" &&
      !can(output.requires.database) &&
      !can(output.requires.certificates)
    )
    error_message = "Every capability check must use the resolved revision, not assume all features for a null revision"
  }
}

run "channel_lookup_uses_selected_platform" {
  command = plan

  variables {
    model_uuid  = uuid()
    charm_name  = "landscape-server-alternative"
    channel     = "26.04/stable"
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
