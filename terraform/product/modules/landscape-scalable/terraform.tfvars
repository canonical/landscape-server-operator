// Landscape 24.04 LTS deployment
// Revisions resolved for amd64 (the module's default constraint is arch=amd64).
//
// The config map replaces the module defaults (no merging): root_url falls back
// to the first HAProxy unit's address and autoregistration stays false.
// Set root_url to your own domain name before applying.
landscape_server = {
  channel  = "24.04/stable"
  revision = 134
  base     = "ubuntu@24.04"
  config = {
    landscape_ppa = "ppa:landscape/self-hosted-24.04"
  }
}

haproxy = {
  channel  = "latest/stable"
  revision = 147
  base     = "ubuntu@24.04"
  config = {
    default_timeouts            = "queue 60000, connect 5000, client 120000, server 120000"
    services                    = ""
    ssl_cert                    = "SELFSIGNED"
    global_default_bind_options = "no-tlsv10"
  }
}

postgresql = {
  channel  = "14/stable"
  revision = 1217
  base     = "ubuntu@22.04"
}

rabbitmq_server = {
  channel  = "3.12/stable"
  revision = 294
  base     = "ubuntu@24.04"
}
