# © 2026 Canonical Ltd.

# The following outputs are meant to conform with Canonical's standards for
# charm modules in a Terraform ecosystem (CC008).

output "app_name" {
  description = "Name of the deployed application."
  value       = juju_application.landscape_server.name
}

output "provides" {
  description = "Map of integration endpoints this charm provides."
  value = {
    cos_agent            = "cos-agent"
    data                 = "data"
    hosted               = "hosted"
    nrpe_external_master = "nrpe-external-master"
    website              = "website"
  }
}

output "requires" {
  description = "Map of integration endpoints this charm requires."
  value = {
    application_dashboard = "application-dashboard"
    smtp                  = "smtp"
    amqp                  = "amqp"
    db                    = "db"
    website               = "website"
  }
}
