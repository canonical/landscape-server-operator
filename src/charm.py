#!/usr/bin/env python3
# Copyright 2025-2026 Canonical Ltd
# See LICENSE file for licensing details.
#
# Learn more at: https://juju.is/docs/sdk

"""Charm the service.

Refer to the following post for a quick-start guide that will help you
develop a new k8s charm using the Operator Framework:

    https://discourse.charmhub.io/t/4208
"""

from base64 import b64decode, b64encode, binascii
from dataclasses import asdict
from functools import cached_property
import json
import os
from pathlib import Path
import shutil
import subprocess
from subprocess import CalledProcessError, check_call
import time
from typing import List
from urllib.parse import urlparse

from charmlibs import apt, snap
from charmlibs.apt import PackageError, PackageNotFoundError
from charmlibs.interfaces.tls_certificates import (
    CertificateRequestAttributes,
    Mode,
    TLSCertificatesRequiresV4,
)
from charmlibs.passwd import group_exists, user_exists
from charmlibs.systemd import (
    service_pause,
    service_reload,
    service_restart,
    service_resume,
    service_running,
    SystemdError,
)
from charms.data_platform_libs.v0.data_interfaces import (
    DatabaseCreatedEvent,
    DatabaseEndpointsChangedEvent,
    DatabaseRequires,
)
from charms.grafana_agent.v0.cos_agent import COSAgentProvider
from charms.haproxy.v2.haproxy_route import HaproxyRouteRequirer
from charms.smtp_integrator.v0.smtp import (
    SmtpDataAvailableEvent,
    SmtpRequires,
    TransportSecurity,
)
from ops import main, Port
from ops.charm import (
    ActionEvent,
    CharmBase,
    InstallEvent,
    LeaderElectedEvent,
    LeaderSettingsChangedEvent,
    RelationChangedEvent,
    RelationDepartedEvent,
    RelationJoinedEvent,
    UpdateStatusEvent,
    UpgradeCharmEvent,
)
from ops.framework import StoredState
from ops.model import (
    ActiveStatus,
    BlockedStatus,
    MaintenanceStatus,
    ModelError,
    Relation,
    SecretNotFoundError,
    WaitingStatus,
)
from pydantic import ValidationError
import validators
import yaml

from config import DEFAULT_CONFIGURATION, LandscapeCharmConfiguration
from database import (
    DatabaseConnectionContext,
    fetch_postgres_relation_data,
    grant_role,
    PgHbaNotReadyError,
)
from haproxy import (
    create_grpc_service,
    create_http_service,
    create_https_service,
    create_ubuntu_installer_attach_service,
    ERROR_FILES,
    get_haproxy_error_files,
    GRPC_SERVICE,
    HTTP_SERVICE,
    HTTPS_SERVICE,
    PORTS,
    SERVER_OPTIONS,
    UBUNTU_INSTALLER_ATTACH_SERVICE,
)
from helpers import (
    get_landscape_command,
    get_landscape_python,
    get_modified_env_vars,
    logger,
    migrate_service_conf,
)
from settings_files import (
    AMQP_USERNAME,
    configure_for_deployment_mode,
    DEFAULT_POSTGRES_PORT,
    enable_landscape_hosted_cron_jobs,
    generate_cookie_encryption_key,
    generate_secret_token,
    get_landscape_host_path,
    get_postgres_roles,
    grpc_server_tls_settings,
    HOSTAGENT_SERVER_SECTION,
    merge_service_conf,
    prepend_default_settings,
    read_service_conf,
    remove_hostagent_messenger_tls,
    remove_ubuntu_installer_attach_tls,
    ServiceConfMissing,
    set_active_install_source,
    SSLCertReadException,
    UBUNTU_INSTALLER_ATTACH_SECTION,
    update_db_conf,
    update_default_settings,
    update_service_conf,
    VHOSTS,
    write_analytics_id_systemd_override,
    write_deployment_mode_systemd_override,
    write_hostagent_messenger_tls,
    write_license_file,
    write_ssl_cert,
    write_ubuntu_installer_attach_tls,
)
from snap_revisions import get_snap_revision, SnapRevisionError

DEBCONF_SET_SELECTIONS = "/usr/bin/debconf-set-selections"
DPKG_RECONFIGURE = "/usr/sbin/dpkg-reconfigure"
LSCTL = "/usr/bin/lsctl"
NRPE_D_DIR = "/etc/nagios/nrpe.d"
POSTFIX_CF = "/etc/postfix/main.cf"
POSTFIX_SASL_PASSWD = "/etc/postfix/sasl_passwd"
SCHEMA_SCRIPT = "/usr/bin/landscape-schema"
BOOTSTRAP_ACCOUNT_SCRIPT = "/opt/canonical/landscape/bootstrap-account"
AUTOREGISTRATION_SCRIPT = os.path.join(os.path.dirname(__file__), "autoregistration.py")
CHECK_ACCOUNT_SCRIPT = os.path.join(os.path.dirname(__file__), "check_account.py")
LANDSCAPE_SCRIPT_TIMEOUT = 60  # seconds; for scripts run with the landscape python
HASH_ID_DATABASES = "/opt/canonical/landscape/hash-id-databases-ignore-maintenance"
UPDATE_WSL_DISTRIBUTIONS_SCRIPT = "/opt/canonical/landscape/update-wsl-distributions"

GPG_HOME_DIR_DEFAULT = "/var/lib/landscape-server/gnupg"

GPG_SERVICE_CONF_SECTIONS = (
    "api",
    "appserver",
)

LANDSCAPE_SERVER = "landscape-server"
LANDSCAPE_SNAP = "landscape-server"
LANDSCAPE_SNAP_WITH_HASH_IDS = f"{LANDSCAPE_SNAP}+hash-id-databases"
LANDSCAPE_SNAP_UPGRADE_SCHEMA = "/snap/bin/landscape-server.upgrade-schema"
SNAP_HOST_APT_PACKAGES = ("postfix",)
DEB_MIGRATION_CONFIG_BACKUP = "/var/lib/juju/landscape-snap-migration-backup"
DEB_CRON_FILES = (
    "/etc/cron.d/landscape-server",
    "/etc/cron.d/landscape-hosted",
)
DEB_TO_SNAP_MIGRATION_PATHS = (
    ("/etc/landscape", "/var/snap/landscape-server/current/etc/landscape"),
    (
        "/etc/default/landscape-server",
        "/var/snap/landscape-server/current/etc/default/landscape-server",
    ),
    ("/var/lib/landscape", "/var/snap/landscape-server/current/var/lib/landscape"),
    (
        "/var/lib/landscape-server",
        "/var/snap/landscape-server/current/var/lib/landscape-server",
    ),
    (
        "/var/log/landscape-server",
        "/var/snap/landscape-server/current/var/log/landscape-server",
    ),
)
LANDSCAPE_HASH_IDS = "landscape-hashids"
LANDSCAPE_HOSTED = "landscape-hosted"
LANDSCAPE_PACKAGES = (
    LANDSCAPE_SERVER,
    "landscape-client",
    "landscape-common",
)
LANDSCAPE_OUTBOX_SNAP = "landscape-outbox"
# The snap's daemon unit is namespaced; `systemctl` resolves the bare snap name
# to a nonexistent landscape-outbox.service, so always use the full unit name.
LANDSCAPE_OUTBOX_SERVICE = "snap.landscape-outbox.outbox.service"
# A restart bound and a polling window: `snap restart` only reports that
# systemd accepted the job, so the charm has to watch the service itself.
OUTBOX_RESTART_TIMEOUT_SECONDS = 120
OUTBOX_RESTART_GRACE_SECONDS = 10
OUTBOX_POLL_INTERVAL_SECONDS = 1
OUTBOX_STABLE_POLLS = 2
OUTBOX_SYSTEMCTL_TIMEOUT_SECONDS = 10
OUTBOX_MAX_START_ATTEMPTS = 5
DEFAULT_OUTBOX_SNAP_CHANNEL = "latest/stable"
LANDSCAPE_UBUNTU_INSTALLER_ATTACH = "landscape-ubuntu-installer-attach"
UBUNTU_INSTALLER_ATTACH_EXTERNAL_PORT = 50051
LANDSCAPE_HOSTAGENT_MESSENGER = "landscape-hostagent-messenger"
HOSTAGENT_MESSENGER_EXTERNAL_PORT = 6554
HOSTAGENT_MESSENGER_ROUTE_RELATION = "hostagent-messenger-haproxy-route"

TASK_HANDLER_RELATION = "task-handler"
CERTIFICATES_RELATION = "certificates"
OUTBOX_GRPC_CERTS_DIR = Path("/var/snap/landscape-outbox/common/grpc-certs")
DEFAULT_STORE_NAMES = {
    "main": "landscape-standalone-main",
    "account_1": "landscape-standalone-account-1",
    "resource_1": "landscape-standalone-resource-1",
}

DEFAULT_SERVICES = (
    "landscape-api",
    "landscape-appserver",
    "landscape-async-frontend",
    "landscape-job-handler",
    "landscape-msgserver",
    "landscape-pingserver",
    "landscape-hostagent-messenger",
    "landscape-hostagent-consumer",
)
LEADER_SERVICES = (
    "landscape-package-search",
    "landscape-package-upload",
)

SNAP_CORE_SERVICES = (
    "api",
    "appserver",
    "async-frontend",
    "health-check",
    "hostagent-consumer",
    "job-handler",
    "message-server",
    "pingserver",
    "secrets-service",
)
SNAP_TIMER_SERVICES = (
    "maintenance",
    "security-db-update",
    "alerts",
    "upgrade-profiles",
    "scheduled-profiles",
    "script-profiles",
    "usg-profiles",
    "cancel-expired-activities",
    "hash-id-databases",
    "meta-releases",
    "package-change-plans",
)
SNAP_DAEMON_NAMES = {
    "landscape-api": "api",
    "landscape-appserver": "appserver",
    "landscape-async-frontend": "async-frontend",
    "landscape-hostagent-consumer": "hostagent-consumer",
    "landscape-hostagent-messenger": "hostagent-messenger",
    "landscape-job-handler": "job-handler",
    "landscape-msgserver": "message-server",
    "landscape-package-search": "package-search",
    "landscape-package-upload": "package-upload",
    "landscape-pingserver": "pingserver",
    LANDSCAPE_UBUNTU_INSTALLER_ATTACH: "ubuntu-installer-attach-messenger",
}

OPENID_CONFIG_VALS = (
    "openid_provider_url",
    "openid_logout_url",
)
OIDC_CONFIG_VALS = (
    "oidc_issuer",
    "oidc_client_id",
    "oidc_client_secret",
    "oidc_logout_url",
)

PROXY_ENV_MAPPING = {
    "JUJU_CHARM_HTTP_PROXY": "--with-http-proxy",
    "JUJU_CHARM_HTTPS_PROXY": "--with-https-proxy",
    "JUJU_CHARM_NO_PROXY": "--with-no-proxy",
}

DEMO_SCHEMA_ARGS = [
    "--with-computers",
    "--with-free-disk-space",
    "--with-free-memory-and-swap",
    "--with-load-averages",
    "--with-temperatures",
    "--with-network-traffic",
    "--with-active-processes",
    "--with-hardware",
    "--with-packages",
    "--with-package-activities",
    "--with-script-activities",
    "--with-users-and-groups",
    "--with-cpu-usage",
    "--with-ceph-usage",
    "--with-compute-usage",
    "--with-swift-usage",
    "--with-user-and-group-activities",
    "--with-custom-graph",
    "--with-scripts",
]

METRIC_INSTRUMENTED_SERVICE_PORTS = [
    ("appserver", 8080),
    ("pingserver", 8070),
    ("message-server", 8090),
    ("api", 9080),
    ("package-upload", 9100),
    ("package-search", 9099),
]
"""
Default ports for Landscape services in a self-hosted deployment.

Currently this var is only used for metrics configuration, so it only includes the
applicable services.

TODO all service configuration should be configurable through Juju and passed to the
Landscape server configuration file.
"""

METRICS_RULES_DIR = os.path.join(os.path.dirname(__file__), "prometheus_alert_rules")
"""The location of Prometheus metrics alerts rules for the COS relation."""


def get_args_with_secrets_removed(args, arg_names):
    """
    We log args passed in the command line. But we want to remove secrets.

    Returns a copy of the args passed in with secrets associated with arg_names
    redacted.
    """
    args = args.copy()
    for arg_name in arg_names:
        dash_arg_name = "--" + arg_name
        if dash_arg_name in args:
            idx = args.index(dash_arg_name) + 1
            if idx < len(args):
                args[idx] = "REDACTED"
    return args


def _get_ssl_cert(ssl_cert, ssl_key):
    """
    Create an SSL certificate from the `ssl_cert` and `ssl_key` configuration
    options.
    """
    if ssl_cert != "DEFAULT" and ssl_key == "":
        # We have a cert but no key, this is an error.
        raise SSLConfigurationError("`ssl_cert` is specified but `ssl_key` is missing")

    if ssl_cert != "DEFAULT":
        try:
            ssl_cert = b64decode(ssl_cert)
            ssl_key = b64decode(ssl_key)
            ssl_cert = b64encode(ssl_cert + b"\n" + ssl_key).decode()
        except binascii.Error:
            raise SSLConfigurationError(
                "Unable to decode `ssl_cert` or `ssl_key` - must be b64-encoded"
            )
    return ssl_cert


class InvalidRedirectHTTPS(Exception):
    """
    Raised when an invalid `redirect_https` configuration is provided.
    """


class SSLConfigurationError(Exception):
    """
    Invalid SSL configuration.
    """


class LandscapeServerCharm(CharmBase):
    """Charm the service."""

    _stored = StoredState()

    def __init__(self, *args):
        super().__init__(*args)

        # Lifecycle
        self.framework.observe(self.on.config_changed, self._on_config_changed)
        self.framework.observe(self.on.install, self._on_install)
        self.framework.observe(self.on.start, self._update_status)
        self.framework.observe(self.on.update_status, self._update_status)
        self.framework.observe(self.on.upgrade_charm, self._on_upgrade_charm)

        # Modern Postgres relation
        if self.model.get_relation("database") is not None:
            self.database = DatabaseRequires(
                self,
                relation_name="database",
                database_name="database",
                extra_user_roles="SUPERUSER",
            )
            self.framework.observe(
                self.database.on.database_created, self._database_relation_changed
            )
            self.framework.observe(
                self.database.on.endpoints_changed, self._database_relation_changed
            )

        # Legacy Postgres relation
        elif self.model.get_relation("db") is not None:
            logger.warning(
                "The legacy `db` endpoint is deprecated and support will be "
                "dropped in a future release. Please rename the relation "
                "endpoint to 'database'."
            )
            self.framework.observe(
                self.on.db_relation_joined, self._db_relation_changed
            )
            self.framework.observe(
                self.on.db_relation_changed, self._db_relation_changed
            )

        # Inbound vhost
        self.framework.observe(
            self.on.inbound_amqp_relation_joined, self._amqp_relation_joined
        )
        self.framework.observe(
            self.on.inbound_amqp_relation_changed, self._amqp_relation_changed
        )

        # Outbound
        self.framework.observe(
            self.on.outbound_amqp_relation_joined, self._amqp_relation_joined
        )
        self.framework.observe(
            self.on.outbound_amqp_relation_changed, self._amqp_relation_changed
        )

        self.framework.observe(
            self.on.website_relation_joined, self._website_relation_joined
        )
        self.framework.observe(
            self.on.website_relation_changed, self._website_relation_changed
        )
        self.framework.observe(
            self.on.website_relation_departed, self._website_relation_departed
        )

        self.framework.observe(
            self.on.nrpe_external_master_relation_joined,
            self._nrpe_external_master_relation_joined,
        )
        self.framework.observe(
            self.on.application_dashboard_relation_joined,
            self._application_dashboard_relation_joined,
        )
        self.framework.observe(
            self.on.debarchive_relation_joined,
            self._update_debarchive_relations,
        )
        self.framework.observe(
            self.on.debarchive_relation_changed,
            self._update_debarchive_relations,
        )

        # Task handler (interface: landscape-task-handler)
        self.framework.observe(
            self.on.task_handler_relation_joined,
            self._on_task_handler_relation_changed,
        )
        self.framework.observe(
            self.on.task_handler_relation_changed,
            self._on_task_handler_relation_changed,
        )

        # Leadership/peering
        self.framework.observe(self.on.leader_elected, self._leader_elected)
        self.framework.observe(
            self.on.leader_settings_changed, self._leader_settings_changed
        )
        self.framework.observe(
            self.on.replicas_relation_joined, self._on_replicas_relation_joined
        )
        self.framework.observe(
            self.on.replicas_relation_changed, self._on_replicas_relation_changed
        )
        # Actions
        self.framework.observe(self.on.pause_action, self._pause)
        self.framework.observe(self.on.resume_action, self._resume)
        self.framework.observe(self.on.upgrade_action, self._upgrade)
        self.framework.observe(self.on.migrate_schema_action, self._migrate_schema)
        self.framework.observe(
            self.on.hash_id_databases_action, self._hash_id_databases
        )
        self.framework.observe(
            self.on.migrate_service_conf_action, self._migrate_service_conf
        )
        self.framework.observe(
            self.on.get_service_conf_action, self._on_get_service_conf_action
        )

        # Secrets
        self.framework.observe(self.on.secret_changed, self._on_secret_changed)
        # SMTP
        self.smtp = SmtpRequires(self)
        self.framework.observe(
            self.smtp.on.smtp_data_available, self._on_smtp_data_available
        )
        self.framework.observe(
            self.on.smtp_relation_broken, self._on_smtp_relation_broken
        )

        # State
        self._stored.set_default(
            ready={
                "db": False,
                "inbound-amqp": False,
                "outbound-amqp": False,
            }
        )
        self._stored.set_default(leader_ip="")
        self._stored.set_default(running=False)
        self._stored.set_default(paused=False)
        self._stored.set_default(outbox_start_attempts=0)

        self._stored.set_default(account_bootstrapped=False)
        self._stored.set_default(secret_token=None)
        self._stored.set_default(cookie_encryption_key=None)
        self._stored.set_default(enable_ubuntu_installer_attach=False)
        self._stored.set_default(install_source=None)
        self._stored.set_default(demo_data_created=False)

        self.root_gid = group_exists("root").gr_gid

        self._grafana_agent = COSAgentProvider(
            self,
            scrape_configs=self._generate_scrape_configs,
            metrics_rules_dir=METRICS_RULES_DIR,
            refresh_events=[
                self.on.config_changed,
                self.on.upgrade_charm,
            ],
        )
        try:
            self.charm_config = LandscapeCharmConfiguration.model_validate(
                self.model.config
            )
        except ValidationError as e:
            logger.error(f"Invalid configuration: {e.errors()}")
            self.charm_config = DEFAULT_CONFIGURATION
            self.unit.status = BlockedStatus(
                "Invalid configuration. See `juju debug-log`."
            )

        set_active_install_source(
            self._stored.install_source or self.charm_config.landscape_install_source
        )

        self.appserver_haproxy_route = HaproxyRouteRequirer(
            self, relation_name="appserver-haproxy-route"
        )
        self.pingserver_haproxy_route = HaproxyRouteRequirer(
            self, relation_name="pingserver-haproxy-route"
        )
        self.message_server_haproxy_route = HaproxyRouteRequirer(
            self, relation_name="message-server-haproxy-route"
        )
        self.api_haproxy_route = HaproxyRouteRequirer(
            self, relation_name="api-haproxy-route"
        )
        self.package_upload_haproxy_route = HaproxyRouteRequirer(
            self, relation_name="package-upload-haproxy-route"
        )
        self.repository_haproxy_route = HaproxyRouteRequirer(
            self, relation_name="repository-haproxy-route"
        )
        # The gRPC backends serve TLS with the certificate from `certificates`,
        # so they use HTTPS routes, whose frontends negotiate ALPN h2 (required
        # by grpc-go >= 1.67 clients).
        self.hostagent_messenger_haproxy_route = HaproxyRouteRequirer(
            self, relation_name=HOSTAGENT_MESSENGER_ROUTE_RELATION
        )
        self.ubuntu_installer_attach_haproxy_route = HaproxyRouteRequirer(
            self, relation_name="ubuntu-installer-attach-haproxy-route"
        )
        self.certificates = TLSCertificatesRequiresV4(
            self,
            relationship_name=CERTIFICATES_RELATION,
            certificate_requests=self._get_certificate_requests,
            mode=Mode.UNIT,
            refresh_events=[self.on.config_changed],
        )
        self.framework.observe(
            self.certificates.on.certificate_available,
            self._on_certificate_available,
        )
        self.framework.observe(
            self.on[CERTIFICATES_RELATION].relation_broken,
            self._on_certificates_relation_broken,
        )

        for relation_name in (
            "appserver_haproxy_route",
            "pingserver_haproxy_route",
            "message_server_haproxy_route",
            "api_haproxy_route",
            "package_upload_haproxy_route",
            "hostagent_messenger_haproxy_route",
            "ubuntu_installer_attach_haproxy_route",
            "repository_haproxy_route",
        ):
            self.framework.observe(
                getattr(self.on, f"{relation_name}_relation_joined"),
                self._on_haproxy_route_relation_joined,
            )
            self.framework.observe(
                getattr(self.on, f"{relation_name}_relation_changed"),
                self._on_haproxy_route_relation_joined,
            )

    @property
    def unit_ip(self) -> str | None:
        network_binding = self.model.get_binding("replicas")
        if network_binding is None:
            return None

        try:
            bind_address = network_binding.network.bind_address
        except ModelError as e:
            logger.warning(f"No bind address found for `replicas`: {str(e)}")
            return None

        return str(bind_address) if bind_address else None

    @property
    def _install_source_is_snap(self) -> bool:
        """Return True if the installed Landscape source is the snap."""
        source = (
            self._stored.install_source or self.charm_config.landscape_install_source
        )
        return source == "snap"

    @property
    def _landscape_uid(self) -> int:
        """Return the UID of the landscape user (deb) or root (snap)."""
        if self._install_source_is_snap:
            return 0  # snap services run as root inside the snap namespace
        return user_exists("landscape").pw_uid

    @property
    def _landscape_gid(self) -> int:
        """Return the GID for landscape-owned files."""
        if self._install_source_is_snap:
            return 0
        return user_exists("landscape").pw_gid

    def _generate_scrape_configs(self) -> list[dict]:
        """
        Return a scrape config for every metric-instrumented Landscape service.
        """
        return [
            {
                "scrape_interval": self.charm_config.prometheus_scrape_interval,
                "metrics_path": "/metrics",
                "static_configs": [
                    {
                        "targets": [f"localhost:{port}"],
                        "labels": {"landscape_service": f"{service}"},
                    },
                ],
            }
            for service, port in METRIC_INSTRUMENTED_SERVICE_PORTS
            if (
                not self._install_source_is_snap
                or service != "package-upload"
                or self._snap_daemon_name("landscape-package-upload") is not None
            )
        ]

    def _on_config_changed(self, _) -> None:
        """
        Handle configuration changes.
        """
        try:
            self.charm_config = LandscapeCharmConfiguration.model_validate(
                self.model.config
            )
            set_active_install_source(
                self._stored.install_source
                or self.charm_config.landscape_install_source
            )
            self.unit.status = WaitingStatus("Configuration validated...")
        except ValidationError as e:
            logger.error(f"Invalid configuration: {e.errors()}")
            self.unit.status = BlockedStatus(
                "Invalid configuration. See `juju debug-log`."
            )
            return

        if (
            self._stored.install_source
            and self._stored.install_source
            != self.charm_config.landscape_install_source
        ):
            if (
                self._stored.install_source == "deb"
                and self.charm_config.landscape_install_source == "snap"
            ):
                if not self._migrate_deb_to_snap():
                    return
            else:
                self.unit.status = BlockedStatus(
                    "Changing landscape_install_source after installation "
                    "is only supported from deb to snap"
                )
                return

        try:
            snap.ensure(
                LANDSCAPE_OUTBOX_SNAP,
                snap.SnapState.Latest.value,
                channel=self.charm_config.outbox_snap_channel,
            )
        except snap.SnapError as e:
            self.unit.status = MaintenanceStatus(
                "Failed to refresh landscape-outbox snap."
            )
            logger.exception(e)
            return

        self._configure_outbox_config()

        try:
            self._configure_ubuntu_installer_attach(
                self.charm_config.enable_ubuntu_installer_attach
            )
        except (PackageError, snap.SnapError) as e:
            # TODO Should be "blocked" eventually, but this causes the charm to be
            # stuck in the "blocked" state permanently.
            self.unit.status = MaintenanceStatus(
                "Failed to enable `landscape-ubuntu-installer-attach`. "
                "See `juju debug-log`."
            )
            logger.exception(e)
            return

        self._set_ports()

        # Update additional configuration
        update_service_conf(
            {"global": {"deployment-mode": self.charm_config.deployment_mode}}
        )
        configure_for_deployment_mode(self.charm_config.deployment_mode)
        write_deployment_mode_systemd_override(self.charm_config.deployment_mode)
        write_analytics_id_systemd_override(self.charm_config.analytics_id)

        service_conf_updates = {
            service: {"workers": str(self.charm_config.worker_counts)}
            for service in ("landscape", "api", "message-server", "pingserver")
        }

        if root_url := self.charm_config.root_url:
            service_conf_updates["global"] = {"root-url": root_url}
            service_conf_updates["api"]["root-url"] = root_url
            service_conf_updates["package-upload"] = {"root-url": root_url}

        service_conf_updates["landscape"]["base_port"] = str(
            self.charm_config.appserver_base_port
        )
        service_conf_updates["pingserver"]["base_port"] = str(
            self.charm_config.pingserver_base_port
        )
        service_conf_updates["message-server"]["base_port"] = str(
            self.charm_config.message_server_base_port
        )
        service_conf_updates["api"]["base_port"] = str(self.charm_config.api_base_port)
        service_conf_updates.setdefault("package-upload", {})["base_port"] = str(
            self.charm_config.package_upload_base_port
        )
        service_conf_updates[HOSTAGENT_SERVER_SECTION] = {
            "base_port": str(self.charm_config.hostagent_server_base_port)
        }
        service_conf_updates[UBUNTU_INSTALLER_ATTACH_SECTION] = {
            "base_port": str(self.charm_config.ubuntu_installer_attach_base_port)
        }
        service_conf_updates["landscape"].update(self._openid_service_conf())
        service_conf_updates["landscape"].update(self._oidc_service_conf())

        update_service_conf(service_conf_updates)

        if self.charm_config.additional_service_config:
            merge_service_conf(self.charm_config.additional_service_config)

        self._sync_grpc_tls()

        if self.charm_config.license_file:
            self.unit.status = MaintenanceStatus("Writing Landscape license file")
            write_license_file(
                self.charm_config.license_file,
                self._landscape_uid,
                self.root_gid,
            )
            self.unit.status = WaitingStatus("Waiting on relations")

        db_kwargs = {}
        demo_data = False
        if config_host := self.charm_config.db_host:
            db_kwargs["host"] = config_host
        if schema_password := self.charm_config.db_schema_password:
            db_kwargs["schema_password"] = schema_password
        if config_port := self.charm_config.db_port:
            db_kwargs["port"] = config_port
        if config_user := self.charm_config.db_schema_user:
            db_kwargs["user"] = config_user
        if landscape_password := self.charm_config.db_landscape_password:
            db_kwargs["password"] = landscape_password

        if self.charm_config.demo_data:
            demo_data = True

        if db_kwargs:
            update_db_conf(**db_kwargs)
            if self._migrate_schema_bootstrap(demo_data=demo_data):
                if demo_data and self.charm_config.deployment_mode == "standalone":
                    if not self._update_wsl_distributions():
                        return
                self.unit.status = WaitingStatus("Waiting on relations")
                self._stored.ready["db"] = True
            else:
                return

        self._bootstrap_account()
        self._set_autoregistration()

        secret_token = self._get_secret_token()
        cookie_encryption_key = self._get_cookie_encryption_key()
        if self.unit.is_leader():
            if not secret_token:
                # If the secret token wasn't in the config, and we don't have one
                # in the peer relation data, then the leader needs to generate one
                # for all of the units to use.
                logger.info("Generating new random secret token")
                secret_token = generate_secret_token()
                peer_relation = self.model.get_relation("replicas")
                peer_relation.data[self.app].update({"secret-token": secret_token})

            if not cookie_encryption_key:
                logger.info("Generating new random cookie encryption key")
                cookie_encryption_key = generate_cookie_encryption_key()
                peer_relation = self.model.get_relation("replicas")
                peer_relation.data[self.app].update(
                    {"cookie-encryption-key": cookie_encryption_key}
                )

        secret_token_changed = (
            secret_token and secret_token != self._stored.secret_token
        )
        if secret_token_changed:
            self._write_secret_token(secret_token)
            self._stored.secret_token = secret_token

        if (cookie_encryption_key) and (
            cookie_encryption_key != self._stored.cookie_encryption_key
        ):
            self._write_cookie_encryption_key(cookie_encryption_key)
            self._stored.cookie_encryption_key = cookie_encryption_key

        self._configure_gpg()

        self._update_ready_status(restart_services=True)
        self._provide_all_haproxy_route_requirements()
        self._update_debarchive_relations(
            notify_secret_token_changed=bool(secret_token_changed)
        )
        self._update_task_handler_relations()

    def _set_ports(self):
        worker_counts = self.charm_config.worker_counts
        ports = []

        for i in range(worker_counts):
            ports += [
                Port("tcp", self.charm_config.pingserver_base_port + i),
                Port("tcp", self.charm_config.appserver_base_port + i),
                Port("tcp", self.charm_config.message_server_base_port + i),
                Port("tcp", self.charm_config.api_base_port + i),
            ]

        if self.unit.is_leader() and (
            not self._install_source_is_snap
            or self._snap_daemon_name("landscape-package-upload") is not None
        ):
            ports.append(Port("tcp", self.charm_config.package_upload_base_port))

        if self.charm_config.enable_hostagent_messenger:
            ports.append(Port("tcp", self.charm_config.hostagent_server_base_port))

        if self.charm_config.enable_ubuntu_installer_attach:
            ports.append(
                Port("tcp", self.charm_config.ubuntu_installer_attach_base_port)
            )

        self.unit.set_ports(*ports)

    def _get_secret_token(self) -> str | None:
        """
        Get the `secret-token` config from either the juju config for this unit, or from
        app data in the replica relation.

        If set on neither, return `None`.
        """
        secret_token = self.charm_config.secret_token
        if not secret_token:
            peer_relation = self.model.get_relation("replicas")
            if peer_relation is not None:
                secret_token = peer_relation.data[self.app].get("secret-token", None)
            else:
                secret_token = None
        return secret_token

    def _get_cookie_encryption_key(self):
        cookie_encryption_key = self.charm_config.cookie_encryption_key
        if not cookie_encryption_key:
            peer_relation = self.model.get_relation("replicas")
            if peer_relation is not None:
                cookie_encryption_key = peer_relation.data[self.app].get(
                    "cookie-encryption-key", None
                )
            else:
                cookie_encryption_key = None
        return cookie_encryption_key

    def _write_secret_token(self, secret_token):
        logger.info("Writing secret token")
        update_service_conf({"landscape": {"secret-token": secret_token}})

    def _write_cookie_encryption_key(self, cookie_encryption_key):
        logger.info("Writing cookie encryption key")
        update_service_conf({"api": {"cookie-encryption-key": cookie_encryption_key}})

    def _configure_gpg(self) -> bool:
        """Write GPG credentials from the configured Juju secret.

        Reads gpg_home_dir from service.conf [system] section, writes the
        passphrase file there, imports the private key into that directory,
        and updates service.conf so all services point to the correct paths.
        Returns True on success, False when no secret is configured or on
        error. Sets BlockedStatus on error.
        """
        secret_id = self.charm_config.gpg_secret_id
        if not secret_id:
            logger.debug("gpg_secret_id not configured, skipping GPG setup")
            return False

        self.unit.status = MaintenanceStatus("Configuring GPG credentials")

        try:
            secret = self.model.get_secret(id=secret_id)
            content = secret.get_content(refresh=True)
        except (SecretNotFoundError, ModelError):
            logger.warning("GPG secret '%s' not found or not accessible", secret_id)
            self.unit.status = BlockedStatus("GPG secret not found or not accessible")
            return False

        passphrase = content.get("gpg-passphrase")
        private_key = content.get("gpg-private-key")

        if not passphrase or not private_key:
            logger.warning(
                "GPG secret is missing required fields: "
                "'gpg-passphrase' and/or 'gpg-private-key'"
            )
            self.unit.status = BlockedStatus("GPG secret missing required fields")
            return False

        service_conf = read_service_conf()
        gpg_home_dir = service_conf.get("system", {}).get(
            "gpg_home_dir", GPG_HOME_DIR_DEFAULT
        )
        gpg_passphrase_file = os.path.join(gpg_home_dir, "gpg-passphrase.txt")

        landscape_uid = self._landscape_uid
        landscape_gid = self._landscape_gid
        host_gpg_home_dir = get_landscape_host_path(gpg_home_dir)
        host_gpg_passphrase_file = get_landscape_host_path(gpg_passphrase_file)

        os.makedirs(host_gpg_home_dir, mode=0o700, exist_ok=True)
        # Enforce 0700 explicitly — makedirs is subject to umask
        os.chmod(host_gpg_home_dir, 0o700)
        os.chown(host_gpg_home_dir, landscape_uid, landscape_gid)

        # Set umask to 0o177 so open() creates the file with 0o600 immediately,
        # avoiding a window where it could be world-readable
        old_umask = os.umask(0o177)
        try:
            with open(host_gpg_passphrase_file, "w") as fp:
                fp.write(passphrase)
        finally:
            os.umask(old_umask)
        os.chown(host_gpg_passphrase_file, landscape_uid, landscape_gid)

        try:
            subprocess.run(
                self._landscape_command(
                    [
                        "gpg",
                        "--homedir",
                        gpg_home_dir,
                        "--batch",
                        "--passphrase-file",
                        gpg_passphrase_file,
                        "--import",
                    ]
                ),
                input=private_key,
                check=True,
                text=True,
                capture_output=True,
            )
        except subprocess.CalledProcessError as e:
            logger.error("Failed to import GPG private key: %s", e.stderr)
            self.unit.status = BlockedStatus("Failed to import GPG key")
            return False

        gpg_service_conf_updates = {
            section: {
                "gpg-home-path": gpg_home_dir,
                "gpg-passphrase-path": gpg_passphrase_file,
            }
            for section in GPG_SERVICE_CONF_SECTIONS
        }
        update_service_conf(gpg_service_conf_updates)

        logger.info("GPG credentials configured successfully")
        self.unit.status = WaitingStatus("Waiting on relations")
        return True

    def _on_secret_changed(self, event) -> None:
        """Handle secret-changed for any secret this charm tracks."""
        if event.secret.id == self.charm_config.gpg_secret_id:
            if self._configure_gpg():
                self._update_ready_status(restart_services=True)

    def _on_upgrade_charm(self, _: UpgradeCharmEvent) -> None:
        # Mark Postfix manually installed so apt autoremove keeps it.
        if self._install_source_is_snap:
            apt.add_package(list(SNAP_HOST_APT_PACKAGES), update_cache=True)
            try:
                self._ensure_landscape_snap(refresh=True)
                self._install_hash_id_component()
            except (snap.SnapError, SnapRevisionError) as e:
                logger.error("Failed to refresh landscape-server snap: %s", e)
                self.unit.status = BlockedStatus(
                    "Failed to refresh landscape-server snap"
                )
                return
        self._provide_all_haproxy_route_requirements()

    def _landscape_command(self, command: list[str]) -> list[str]:
        """Wrap an administrative command for the active install source."""
        source = "snap" if self._install_source_is_snap else "deb"
        return get_landscape_command(command, source)

    def _landscape_env(self) -> dict | None:
        """Return the deb subprocess environment, or None for snap run."""
        return None if self._install_source_is_snap else get_modified_env_vars()

    def _stage_snap_script(self, source: str, filename: str) -> str:
        """Copy a charm helper into writable storage visible to the snap."""
        snap_path = f"/var/lib/landscape/{filename}"
        host_path = get_landscape_host_path(snap_path)
        shutil.copyfile(source, host_path)
        os.chmod(host_path, 0o600)
        return snap_path

    def _schema_command(self, args: list[str]) -> list[str]:
        """Run schema with the deb script or the snap's upgrade-schema app."""
        if self._install_source_is_snap:
            return [LANDSCAPE_SNAP_UPGRADE_SCHEMA, *args]
        return [SCHEMA_SCRIPT, *args]

    @property
    def _bootstrap_account_script(self) -> str:
        if self._install_source_is_snap:
            return "/opt/canonical/landscape/bootstrap-account"
        return BOOTSTRAP_ACCOUNT_SCRIPT

    @property
    def _hash_id_databases_script(self) -> str:
        if self._install_source_is_snap:
            return "/opt/canonical/landscape/hash-id-databases-ignore-maintenance"
        return HASH_ID_DATABASES

    @property
    def _update_wsl_distributions_script(self) -> str:
        if self._install_source_is_snap:
            return "/opt/canonical/landscape/update-wsl-distributions"
        return UPDATE_WSL_DISTRIBUTIONS_SCRIPT

    def _install_debian_packages_with_recommends(
        self, package_names: list[str]
    ) -> None:
        """
        Installs a Debian package via apt with `--install-recommends`.
        """

        # Explicitly ensure cache is up-to-date after adding the PPA.
        try:
            apt.add_package(package_names, update_cache=True)
        except PackageError as e:
            logger.error("Failed to install packages: %s", str(e))
            raise e

    def _hold_debian_packages(self, package_names: list[str]) -> None:
        for p in package_names:
            try:
                check_call(["apt-mark", "hold", p])
            except CalledProcessError as e:
                logger.error("Error trying to hold %s: %s", p, str(e))
                raise e

    def _configure_outbox_config(self) -> None:
        """Connect outbox to the snap's landscape-conf interface."""
        if not self._install_source_is_snap:
            return

        check_call(
            [
                "snap",
                "connect",
                "landscape-outbox:landscape-conf",
                "landscape-server:landscape-conf",
            ]
        )

    def _copy_migration_path(self, source: str, destination: str) -> None:
        """Copy deb data into the snap and make it writable by snap services."""
        if not os.path.exists(source):
            return
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        if os.path.isdir(source):
            check_call(["cp", "-a", f"{source}/.", f"{destination}/"])
        else:
            check_call(["cp", "-a", source, destination])
        check_call(["chown", "-R", "root:root", destination])

    def _backup_deb_config(self) -> None:
        """Back up the small config files that migration may replace."""
        os.makedirs(DEB_MIGRATION_CONFIG_BACKUP, exist_ok=True)
        for source in ("/etc/landscape", "/etc/default/landscape-server"):
            if os.path.exists(source):
                check_call(["cp", "-a", source, f"{DEB_MIGRATION_CONFIG_BACKUP}/"])

    def _restore_deb_config_backup(self) -> None:
        """Restore the deb config backup, if one exists."""
        for source in ("/etc/landscape", "/etc/default/landscape-server"):
            backup = os.path.join(DEB_MIGRATION_CONFIG_BACKUP, os.path.basename(source))
            if not os.path.exists(backup):
                continue
            if os.path.isdir(backup):
                check_call(["cp", "-a", f"{backup}/.", f"{source}/"])
            else:
                check_call(["cp", "-a", backup, source])

    def _restore_deb_after_failed_migration(self, running: bool) -> None:
        """Restore deb operation after a failed migration."""
        set_active_install_source("deb")
        try:
            self._restore_deb_config_backup()
            self._restore_deb_cron_jobs()
        except (CalledProcessError, OSError) as e:
            logger.error("Failed to restore deb configuration: %s", e)
        try:
            snap.SnapCache()[LANDSCAPE_SNAP].stop()
        except snap.SnapError as e:
            logger.warning("Failed to stop snap during migration rollback: %s", e)
        if running:
            try:
                check_call([LSCTL, "start"], env=get_modified_env_vars())
            except CalledProcessError as e:
                logger.error(
                    "Failed to restart deb services after migration failure: %s", e
                )
        self._stored.running = running

    def _disable_deb_cron_jobs(self) -> None:
        """Disable deb cron files while preserving them for rollback."""
        for path in DEB_CRON_FILES:
            if os.path.exists(path):
                os.replace(path, f"{path}.deb")

    def _restore_deb_cron_jobs(self) -> None:
        """Restore deb cron files disabled during migration."""
        for path in DEB_CRON_FILES:
            disabled = f"{path}.deb"
            if os.path.exists(disabled):
                os.replace(disabled, path)

    def _migrate_deb_to_snap(self) -> bool:
        """Migrate deb to snap, preserving the deb installation for rollback."""
        was_running = self._stored.running
        self.unit.status = MaintenanceStatus("Migrating Landscape from deb to snap")
        try:
            self._backup_deb_config()
            check_call([LSCTL, "stop"], env=get_modified_env_vars())
            self._disable_deb_cron_jobs()
            set_active_install_source("snap")
            self._install_snap()

            for source, destination in DEB_TO_SNAP_MIGRATION_PATHS:
                self._copy_migration_path(source, destination)

            # Move the deb defaults out of the confined snap's view.
            if os.path.exists("/etc/default/landscape-server"):
                os.replace(
                    "/etc/default/landscape-server",
                    "/etc/default/landscape-server.deb",
                )

            migrate_service_conf("snap")
            if self.unit.is_leader():
                # Apply pending patches before bootstrapping the existing database.
                check_call(
                    [LANDSCAPE_SNAP_UPGRADE_SCHEMA, "--allow-connections"],
                    env=None,
                )
                check_call(
                    [
                        LANDSCAPE_SNAP_UPGRADE_SCHEMA,
                        "--bootstrap",
                        "--allow-connections",
                    ],
                    env=None,
                )

            self._configure_outbox_config()
        except (
            CalledProcessError,
            OSError,
            PackageError,
            PgHbaNotReadyError,
            RuntimeError,
            ServiceConfMissing,
            snap.SnapError,
        ) as e:
            logger.error("Deb-to-snap migration failed: %s", e)
            self._restore_deb_after_failed_migration(was_running)
            self.unit.status = BlockedStatus(
                "Deb-to-snap migration failed; deb services restored"
            )
            return False

        self._stored.install_source = "snap"
        self._stored.running = False
        return True

    def _on_install(self, event: InstallEvent) -> None:
        """Handle the install event."""
        # Create FUSE mount-helper symlinks required by snapd on resolute.
        for helper in ["mount.fuse", "mount.fuse3"]:
            src = Path(f"/usr/sbin/{helper}")
            dst = Path(f"/sbin/{helper}")
            if src.exists() and not dst.exists():
                dst.symlink_to(src)

        if self._install_source_is_snap:
            self._install_snap()
        else:
            self._install_deb()

        self.unit.status = MaintenanceStatus("Installing landscape-outbox snap")
        try:
            snap.add(
                LANDSCAPE_OUTBOX_SNAP,
                channel=self.charm_config.outbox_snap_channel,
            )
        except snap.SnapError as exc:
            logger.error("Failed to install landscape-outbox snap")
            raise exc

        self._configure_outbox_config()

        license_file = self.charm_config.license_file
        if license_file:
            self.unit.status = MaintenanceStatus("Writing Landscape license file")
            write_license_file(license_file, self._landscape_uid, self.root_gid)
            self.unit.status = WaitingStatus("Waiting on relations")

        prepend_default_settings({"DEPLOYED_FROM": "charm"})

        self._configure_gpg()

        self._stored.install_source = self.charm_config.landscape_install_source
        self._update_ready_status()

    @cached_property
    def _landscape_snap_revision(self) -> str:
        """Return the Landscape snap revision pinned for this architecture."""
        return get_snap_revision(LANDSCAPE_SNAP)

    def _ensure_landscape_snap(self, refresh: bool = False) -> None:
        """Install or refresh Landscape Server to the charm's pinned revision."""
        landscape_snap = snap.SnapCache()[LANDSCAPE_SNAP]
        if not landscape_snap.present or refresh:
            if refresh and landscape_snap.held:
                landscape_snap.unhold()
            landscape_snap.ensure(
                snap.SnapState.Latest,
                channel=self.charm_config.landscape_snap_channel,
                revision=self._landscape_snap_revision,
            )

        # Hold the snap except while applying the charm-pinned revision.
        landscape_snap.hold()

    def _install_hash_id_component(self) -> None:
        """Install the hash-id component associated with the pinned snap."""
        if self.charm_config.min_install:
            return

        # Missing components must not block the base snap installation.
        try:
            check_call(
                [
                    "snap",
                    "install",
                    LANDSCAPE_SNAP_WITH_HASH_IDS,
                    "--channel",
                    self.charm_config.landscape_snap_channel,
                    "--revision",
                    self._landscape_snap_revision,
                ]
            )
        except CalledProcessError:
            logger.warning(
                "The hash-id-databases component is unavailable for "
                "landscape-server revision %s; continuing without pre-canned "
                "hash-id databases",
                self._landscape_snap_revision,
            )

    def _install_snap(self) -> None:
        """Install Landscape Server from the snap."""
        self.unit.status = MaintenanceStatus("Installing landscape-server snap")
        try:
            # needrestart can hang package installation.
            apt.remove_package(["needrestart"])
        except (PackageNotFoundError, PackageError) as e:
            logger.error("Failed to remove needrestart package: %s", str(e))
            raise e

        # Install the host MTA required by SMTP handling.
        try:
            apt.add_package(list(SNAP_HOST_APT_PACKAGES), update_cache=True)
        except PackageError as e:
            logger.error("Failed to install postfix: %s", str(e))
            raise e

        try:
            self._ensure_landscape_snap()
        except (snap.SnapError, SnapRevisionError) as exc:
            logger.error("Failed to install landscape-server snap")
            raise exc

        self._install_hash_id_component()

        self.unit.status = WaitingStatus("Waiting on relations")

    def _install_deb(self) -> None:
        """Install Landscape Server from the deb PPA."""
        self.unit.status = MaintenanceStatus("Installing apt packages")

        landscape_ppa_key = self.charm_config.landscape_ppa_key
        if landscape_ppa_key != "":
            try:
                landscape_key_file = apt.import_key(landscape_ppa_key)
                logger.info(f"Imported Landscape PPA key at {landscape_key_file}")
            except apt.GPGKeyError:
                logger.error("Failed to import Landscape PPA key")

        try:
            # This package is responsible for the hanging installs and ignores env vars
            apt.remove_package(["needrestart"])
        except (PackageNotFoundError, PackageError) as e:
            logger.error("Failed to remove needrestart package: %s", str(e))
            raise e  # This will trigger juju's exponential retry

        # Add the Landscape Server PPA and install via apt.
        # add-apt-repository doesn't use the proxy configuration from apt or juju
        # let's make sure to use the http(s) proxy settings from the charm or at
        # least any juju_proxy setting, add the classic http(s)_proxy to the env
        # that will be used only for add-apt-repository call
        add_apt_repository_env = self._build_add_apt_repository_env()
        for ppa in self.charm_config.landscape_ppas:
            try:
                check_call(
                    ["add-apt-repository", "-y", ppa], env=add_apt_repository_env
                )
            except CalledProcessError as e:
                logger.error("Failed to add PPA '%s': %s", ppa, str(e))
                raise e

        if self.charm_config.min_install:
            try:
                check_call(
                    [
                        "apt-get",
                        "install",
                        "--no-install-recommends",
                        "-y",
                        LANDSCAPE_SERVER,
                    ]
                )
            except CalledProcessError as e:
                logger.error("Failed to install %s: %s", LANDSCAPE_SERVER, str(e))
                raise e
            self._hold_debian_packages([LANDSCAPE_SERVER])
        else:
            pkg_list = [LANDSCAPE_SERVER, LANDSCAPE_HASH_IDS]
            if self.charm_config.deployment_mode != "standalone":
                pkg_list.append(LANDSCAPE_HOSTED)
            self._install_debian_packages_with_recommends(pkg_list)
            self._hold_debian_packages(pkg_list)

        # Enable landscape-hosted cron jobs in SaaS mode
        if self.charm_config.deployment_mode != "standalone":
            self.unit.status = MaintenanceStatus("Enabling landscape-hosted cron jobs")
            enable_landscape_hosted_cron_jobs()

    def _update_status(self, event: UpdateStatusEvent) -> None:
        """Called at regular intervals by juju."""
        self._update_ready_status()

    def _update_ready_status(self, restart_services=False) -> None:
        """If all relations are prepared, updates unit status to Active."""
        if isinstance(self.unit.status, (BlockedStatus, MaintenanceStatus)):
            return

        if not all(self._stored.ready.values()):
            waiting_on = [rel for rel, ready in self._stored.ready.items() if not ready]
            self.unit.status = WaitingStatus(
                "Waiting on relations: {}".format(", ".join(waiting_on))
            )
            return

        if self._stored.running and not restart_services:
            self.unit.status = ActiveStatus("Unit is ready")
            return

        if self._stored.paused:
            self.unit.status = MaintenanceStatus("Services stopped")
            return

        self._stored.running = self._start_services()

    def _start_services(self) -> bool:
        """Start all Landscape Server services, returning True on success."""
        self.unit.status = MaintenanceStatus("Starting services")
        is_leader = self.unit.is_leader()
        deployment_mode = self.charm_config.deployment_mode
        is_standalone = deployment_mode == "standalone"

        update_default_settings(
            {
                "RUN_ALL": "no",
                "RUN_APISERVER": str(self.charm_config.worker_counts),
                "RUN_ASYNC_FRONTEND": "yes",
                "RUN_JOBHANDLER": "yes",
                "RUN_APPSERVER": str(self.charm_config.worker_counts),
                "RUN_MSGSERVER": str(self.charm_config.worker_counts),
                "RUN_PINGSERVER": str(self.charm_config.worker_counts),
                "RUN_CRON": "yes" if is_leader else "no",
                "RUN_PACKAGESEARCH": "yes" if is_leader else "no",
                "RUN_PACKAGEUPLOADSERVER": (
                    "yes" if is_leader and is_standalone else "no"
                ),
                "RUN_PPPA_PROXY": "no",
            }
        )

        logger.info("Starting services")

        try:
            if self._install_source_is_snap:
                self._start_snap_services()
            else:
                check_call([LSCTL, "restart"], env=get_modified_env_vars())
        except (CalledProcessError, snap.SnapError) as e:
            logger.error("Starting services failed: %s", e)
            self.unit.status = BlockedStatus("Failed to start services")
            return False

        if not self._start_outbox():
            return False

        self.unit.status = ActiveStatus("Unit is ready")
        return True

    def _start_outbox(self) -> bool:
        """Restart the outbox snap and wait for its service to stay up.

        A successful restart only means systemd accepted the job: the unit is
        ``Type=simple``, so there is no readiness signal, and a service that
        exits a second later still looks active at that moment. Poll the
        service instead, which also turns a slow start into a wait rather than
        a failure.

        Returns True only once the service has been observed running across
        several consecutive polls.
        """
        restart_ok = True
        try:
            check_call(
                ["snap", "restart", LANDSCAPE_OUTBOX_SNAP],
                timeout=OUTBOX_RESTART_TIMEOUT_SECONDS,
            )
        except (
            CalledProcessError,
            snap.SnapError,
            subprocess.TimeoutExpired,
        ) as e:
            # Not judged on its own: systemd's Restart=always may still be
            # bringing the service up, so fall through to the poll.
            logger.warning("Restarting %s failed: %s", LANDSCAPE_OUTBOX_SNAP, e)
            restart_ok = False

        timeout = (
            OUTBOX_RESTART_TIMEOUT_SECONDS
            if restart_ok
            else OUTBOX_RESTART_GRACE_SECONDS
        )
        if self._wait_for_outbox(timeout):
            self._stored.outbox_start_attempts = 0
            logger.info("%s is running", LANDSCAPE_OUTBOX_SNAP)
            return True

        self._stored.outbox_start_attempts += 1
        attempts = self._stored.outbox_start_attempts
        evidence = self._outbox_failure_evidence()
        logger.error(
            "%s is not running after start attempt %s (%s)",
            LANDSCAPE_OUTBOX_SNAP,
            attempts,
            evidence,
        )
        # Deliberately not BlockedStatus: _update_ready_status() returns early
        # for blocked units, which would stop the charm ever retrying this.
        if attempts >= OUTBOX_MAX_START_ATTEMPTS:
            self.unit.status = BlockedStatus(
                f"{LANDSCAPE_OUTBOX_SNAP} failed to start after {attempts} "
                f"attempts ({evidence})"
            )
        else:
            self.unit.status = WaitingStatus(
                f"Waiting for {LANDSCAPE_OUTBOX_SNAP} to start ({evidence}, "
                f"attempt {attempts})"
            )
        return False

    def _wait_for_outbox(self, timeout: float) -> bool:
        """Return True once the outbox service stays running for a few polls."""
        deadline = time.monotonic() + timeout
        consecutive = 0
        while time.monotonic() < deadline:
            if service_running(LANDSCAPE_OUTBOX_SERVICE):
                consecutive += 1
                if consecutive >= OUTBOX_STABLE_POLLS:
                    return True
            else:
                consecutive = 0
            time.sleep(OUTBOX_POLL_INTERVAL_SECONDS)
        return False

    @staticmethod
    def _outbox_failure_evidence() -> str:
        """Summarise the outbox service state, for the status message and logs."""
        try:
            out = subprocess.run(
                [
                    "systemctl",
                    "show",
                    "-p",
                    "ActiveState",
                    "-p",
                    "Result",
                    "-p",
                    "ExecMainStatus",
                    LANDSCAPE_OUTBOX_SERVICE,
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=OUTBOX_SYSTEMCTL_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "state unknown"

        values = {}
        for line in out.stdout.splitlines():
            key, _, value = line.partition("=")
            values[key] = value.strip()

        details = [values.get("ActiveState") or "unknown"]
        result = values.get("Result", "")
        if result and result != "success":
            details.append(result)
        exit_status = values.get("ExecMainStatus", "")
        if exit_status and exit_status != "0":
            details.append(f"exit status {exit_status}")
        return ", ".join(details)

    def _start_snap_services(self) -> None:
        """Enable the snap daemons appropriate for this unit."""
        landscape_snap = snap.SnapCache()[LANDSCAPE_SNAP]
        available = landscape_snap.services
        enabled = list(SNAP_CORE_SERVICES)
        disabled = []

        if self.unit.is_leader():
            enabled.append("package-search")
            enabled.extend(
                service for service in SNAP_TIMER_SERVICES if service in available
            )
            if "package-upload" in available:
                enabled.append("package-upload")
            else:
                logger.warning(
                    "The landscape-server snap does not provide package-upload; "
                    "the /upload endpoint will be unavailable"
                )
        else:
            disabled.extend(
                [
                    daemon
                    for daemon in ("package-search", "package-upload")
                    if daemon in available
                ]
            )
            disabled.extend(SNAP_TIMER_SERVICES)

        if self.charm_config.enable_hostagent_messenger:
            enabled.append("hostagent-messenger")
        else:
            disabled.append("hostagent-messenger")

        if self._stored.enable_ubuntu_installer_attach:
            enabled.append("ubuntu-installer-attach-messenger")
        else:
            disabled.append("ubuntu-installer-attach-messenger")

        if enabled:
            landscape_snap.start(enabled, enable=True)
        if disabled:
            landscape_snap.stop(disabled, disable=True)

    def _snap_daemon_name(self, service: str) -> str | None:
        """Map a deb service name to an installed snap daemon, if present."""
        daemon = SNAP_DAEMON_NAMES.get(service)
        if daemon is None:
            return None
        if daemon not in snap.SnapCache()[LANDSCAPE_SNAP].services:
            return None
        return daemon

    def _service_running(self, service: str) -> bool:
        """Return whether a Landscape service is running, snap or deb."""
        if self._install_source_is_snap:
            daemon = self._snap_daemon_name(service)
            if daemon is None:
                return False
            services = snap.SnapCache()[LANDSCAPE_SNAP].services
            return bool(services.get(daemon, {}).get("active"))
        return service_running(service)

    def _service_resume(self, service: str) -> None:
        """Resume (start) a Landscape service, snap or deb."""
        if self._install_source_is_snap:
            daemon = self._snap_daemon_name(service)
            if daemon is None:
                logger.warning("The landscape-server snap does not provide %s", service)
                return
            snap.SnapCache()[LANDSCAPE_SNAP].start([daemon], enable=True)
            return
        service_resume(service)

    def _service_pause(self, service: str) -> None:
        """Pause (stop) a Landscape service, snap or deb."""
        if self._install_source_is_snap:
            daemon = self._snap_daemon_name(service)
            if daemon is None:
                return
            snap.SnapCache()[LANDSCAPE_SNAP].stop([daemon], disable=True)
            return
        service_pause(service)

    def _service_restart(self, service: str) -> None:
        """Restart a Landscape service, snap or deb."""
        if self._install_source_is_snap:
            daemon = self._snap_daemon_name(service)
            if daemon is None:
                logger.warning("The landscape-server snap does not provide %s", service)
                return
            snap.SnapCache()[LANDSCAPE_SNAP].restart([daemon])
            return
        service_restart(service)

    def _db_relation_changed(self, event: RelationChangedEvent) -> None:
        unit_data = event.relation.data[event.unit]

        required_relation_data = ["master", "allowed-units", "port", "user"]
        missing_relation_data = [
            i for i in required_relation_data if i not in unit_data
        ]
        if missing_relation_data:
            logger.info(
                "db relation not yet ready. Missing keys: {}".format(
                    missing_relation_data
                )
            )
            self.unit.status = ActiveStatus("Unit is ready")
            self._update_ready_status()
            return

        allowed_units = unit_data["allowed-units"].split()
        if self.unit.name not in allowed_units:
            logger.info(f"{self.unit.name} not in allowed_units")
            self.unit.status = ActiveStatus("Unit is ready")
            self._update_ready_status()
            return

        self._stored.ready["db"] = False
        self.unit.status = MaintenanceStatus("Setting up databases")

        # We can't use unit_data["host"] because it can return the IP of the secondary
        master = dict(s.split("=", 1) for s in unit_data["master"].split(" "))

        # Override db config if manually set in juju
        config_host = self.charm_config.db_host
        if config_host:
            host = config_host
        else:
            host = master["host"]

        landscape_password = self.charm_config.db_landscape_password
        if landscape_password:
            password = landscape_password
        else:
            password = master["password"]

        schema_password = self.charm_config.db_schema_password

        config_port = self.charm_config.db_port
        if config_port:
            port = config_port
        else:
            port = unit_data["port"]
        if not port:
            port = DEFAULT_POSTGRES_PORT  # Fall back to postgres default port

        config_user = self.charm_config.db_schema_user
        if config_user:
            user = config_user
        else:
            user = unit_data["user"]

        update_db_conf(
            host=host,
            port=port,
            user=user,
            password=password,
            schema_password=schema_password,
        )

        self._update_task_handler_relations()

        if not self._migrate_schema_bootstrap(demo_data=self.charm_config.demo_data):
            return

        if not self._update_wsl_distributions():
            return

        self._stored.ready["db"] = True
        self.unit.status = ActiveStatus("Unit is ready")
        self._update_ready_status(restart_services=True)

    def _grant_role(self, **kwargs) -> None:
        """Grant a PostgreSQL role using the active install source."""
        if self._install_source_is_snap:
            kwargs["install_source"] = "snap"
        grant_role(**kwargs)

    def _database_relation_changed(
        self, _: DatabaseCreatedEvent | DatabaseEndpointsChangedEvent
    ) -> None:
        """
        Handle the modern Postgres charm interface (`database` relation).
        """
        db_ctx: DatabaseConnectionContext = fetch_postgres_relation_data(
            db_manager=self.database
        )

        required_fields = ["username", "password", "port", "host"]
        missing_fields = [f for f in required_fields if not asdict(db_ctx).get(f)]
        if missing_fields:
            logger.info(
                f"Missing required database fields: {', '.join(missing_fields)}"
            )

            self._stored.ready["db"] = False
            self.unit.status = ActiveStatus("Unit is ready")
            self._update_ready_status()
            return

        self._stored.ready["db"] = False
        self.unit.status = MaintenanceStatus("Setting up databases")

        relation_username = db_ctx.username
        relation_password = db_ctx.password

        config_host = self.model.config.get("db_host")
        if config_host:
            host = config_host
            logger.debug("Using the host from the config: %s", host)
        else:
            host = db_ctx.host
            logger.debug("Using the `host` from the `database` relation: %s", host)

        landscape_password = self.model.config.get("db_landscape_password")
        if landscape_password:
            password = landscape_password
            logger.debug("Using the password from the config.")
        else:
            password = db_ctx.password
            logger.debug("Using the password from the `database` relation.")

        schema_password = self.model.config.get("db_schema_password")

        config_port = self.model.config.get("db_port")
        if config_port:
            port = config_port
            logger.debug("Using the port provided in the config: %s", port)
        else:
            port = db_ctx.port
            logger.debug("Using the port provided by the `database` relation: %s", port)
        if not port:
            port = DEFAULT_POSTGRES_PORT  # Fall back to postgres default port
            logger.info("Using the default Postgres port: %d", DEFAULT_POSTGRES_PORT)

        config_user = self.model.config.get("db_schema_user")
        if config_user:
            user = config_user
            logger.debug("Using the username provided in the config.")
        else:
            user = db_ctx.username
            logger.debug("Using the username provided by the relation.")

        logger.debug("Updating the `stores` and `schema` sections in `service.conf`...")

        update_db_conf(
            host=host,
            port=port,
            user=user,
            password=password,
            schema_password=schema_password,
        )

        self._update_task_handler_relations()

        if not self.unit.is_leader():
            self._stored.ready["db"] = True
            self.unit.status = ActiveStatus("Unit is ready")
            self._update_ready_status(restart_services=True)
            return

        roles = get_postgres_roles(db_ctx.version)

        if not self._migrate_schema_bootstrap(
            roles.owner, demo_data=self.charm_config.demo_data
        ):
            logger.error(
                "Migrating schema failed trying to update the `database` relation!"
            )
            return

        supports_charmed_roles = roles.owner == "charmed_dba"

        if supports_charmed_roles:
            self._grant_role(
                host=host,
                port=port,
                relation_user=relation_username,
                relation_password=relation_password,
                role="charmed_dml",
                user=roles.application,
            )

            if roles.superuser:
                self._grant_role(
                    host=host,
                    port=port,
                    relation_user=relation_username,
                    relation_password=relation_password,
                    role="charmed_dba",
                    user=roles.superuser,
                )

        if not self._update_wsl_distributions():
            logger.info(
                "Updating WSL distributions failed trying to update the `database` "
                "relation!"
            )
            return

        logger.info("Set up complete!")
        self._stored.ready["db"] = True
        self.unit.status = ActiveStatus("Unit is ready")

        self._update_ready_status(restart_services=True)

    @cached_property
    def _proxy_settings(self) -> List[str]:
        """Determines the current proxy settings from the juju-related environment
        variables.

        :returns: A list of proxy settings arguments suitable for passing to
            `SCHEMA_SCRIPT`.
        """
        settings = []

        for juju_env_var, schema_arg_name in PROXY_ENV_MAPPING.items():
            value = os.environ.get(juju_env_var)

            if value:
                settings.append(schema_arg_name)
                settings.append(value)

        return settings

    def _schema_supports_flag(self, flag: str) -> bool:
        """Returns True if the installed schema script accepts the given flag."""
        try:
            result = subprocess.run(
                self._schema_command(["--help"]),
                capture_output=True,
                text=True,
                env=self._landscape_env(),
            )
            return flag in result.stdout or flag in result.stderr
        except OSError:
            return False

    def _migrate_schema_bootstrap(
        self,
        owner_role: str | None = None,
        demo_data: bool = False,
    ):
        """
        Migrates schema along with the bootstrap command which ensures that the
        databases and the landscape user exists, and that proxy settings are set.
        In addition, creates admin and demo data if configured.

        :param owner_role: The Postgres role to own the database.
        :param demo_data: Create demo data.

        :returns: True on success.
        """
        call = ["--bootstrap"]

        if owner_role and self._schema_supports_flag("--db-owner-role"):
            call.extend(["--db-owner-role", owner_role])

        if self._proxy_settings:
            call.extend(self._proxy_settings)

        create_demo_data = demo_data and not self._stored.demo_data_created
        if create_demo_data:
            call.extend(self._demo_schema_args())

        call.extend(self.charm_config.bootstrap_schema_override_args_list)

        try:
            check_call(self._schema_command(call), env=self._landscape_env())
        except CalledProcessError as e:
            logger.error(
                "Landscape Server schema update failed with return code %d",
                e.returncode,
            )
            self.unit.status = BlockedStatus("Failed to update database schema")
            return False

        if create_demo_data:
            self._stored.demo_data_created = True

        self._bootstrap_account()
        self._set_autoregistration()
        return True

    def _demo_schema_args(self) -> list[str]:
        args = DEMO_SCHEMA_ARGS.copy()
        account_password = self.charm_config.registration_key or "foo"
        args.extend(["--with-account-password", account_password])
        if self.charm_config.root_url:
            args.extend(["--with-root-url", self.charm_config.root_url])
        if self.charm_config.system_email:
            args.extend(["--with-system-email", self.charm_config.system_email])
        return args

    def _update_wsl_distributions(self) -> bool | None:
        logger.info("Updating WSL distributions...")

        try:
            check_call(
                self._landscape_command([self._update_wsl_distributions_script]),
                env=self._landscape_env(),
            )
            return True
        except FileNotFoundError:
            logger.warning(
                "WSL distributions script not found at '%s'; "
                "Landscape may not be installed yet.",
                self._update_wsl_distributions_script,
            )
            return True
        except CalledProcessError as e:
            logger.error(
                "Failed to update WSL distributions with return code %d", e.returncode
            )
            logger.info(
                "Try updating the stock WSL distributions again later by running '%s'.",
                self._update_wsl_distributions_script,
            )

    def _amqp_relation_joined(self, event: RelationJoinedEvent) -> None:
        relation_name = event.relation.name
        self._stored.ready[relation_name] = False
        self.unit.status = MaintenanceStatus(f"Setting up {relation_name} connection")

        event.relation.data[self.unit].update(
            {
                "username": AMQP_USERNAME,
                "vhost": VHOSTS[relation_name],
            }
        )

    def _amqp_relation_changed(self, event):
        unit_data = event.relation.data[event.unit]
        relation_name = event.relation.name

        if "password" not in unit_data:
            logger.info("rabbitmq-server has not sent password yet")
            return

        hostname = unit_data["hostname"]
        password = unit_data["password"]

        if isinstance(hostname, list):
            hostname = ",".join(hostname)

        self._stored.ready[relation_name] = True

        if not (
            self._stored.ready.get("inbound-amqp")
            and self._stored.ready.get("outbound-amqp")
        ):
            self.unit.status = MaintenanceStatus(
                "Waiting for inbound and outbound AMQP details..."
            )
            return

        update_service_conf(
            {
                "broker": {
                    "host": hostname,
                    "password": password,
                }
            }
        )

        self.unit.status = ActiveStatus("Unit is ready")
        self._update_ready_status()

    def _website_relation_joined(self, event: RelationJoinedEvent) -> None:
        self._update_haproxy_connection(event.relation)

        # Update root_url, if not provided.
        if not self.charm_config.root_url:
            url = f"https://{event.relation.data[event.unit]['public-address']}/"
            self._stored.default_root_url = url
            update_service_conf(
                {
                    "global": {"root-url": url},
                    "api": {"root-url": url},
                    "package-upload": {"root-url": url},
                }
            )

        self._update_ready_status()

    def _update_haproxy_connection(self, relation: Relation) -> None:
        if self._install_source_is_snap:
            self.unit.status = BlockedStatus(
                "The legacy `website` relation is not supported with the snap; "
                "use haproxy-route instead"
            )
            return

        logger.warning(
            "The legacy HAProxy charm integration (`website` relation) is deprecated "
            "and support will be dropped in Landscape 26.10. "
            "Please migrate to the `haproxy-route` endpoints."
        )
        self.unit.status = MaintenanceStatus("Setting up haproxy connection")

        # Check the SSL cert stuff first. No sense doing all the other
        # work just to fail here.
        try:
            ssl_cert = _get_ssl_cert(
                ssl_cert=self.charm_config.ssl_cert,
                ssl_key=self.charm_config.ssl_key,
            )
        except SSLConfigurationError as e:
            self.unit.status = BlockedStatus(str(e))
            return

        error_files = get_haproxy_error_files(ERROR_FILES)
        server_ip = relation.data[self.unit]["private-address"]
        unit_name = self.unit.name.replace("/", "-")

        http_service = create_http_service(
            http_service=asdict(HTTP_SERVICE),
            server_ip=server_ip,
            unit_name=unit_name,
            worker_counts=self.charm_config.worker_counts,
            is_leader=self.unit.is_leader(),
            error_files=error_files,
            service_ports=PORTS,
            server_options=SERVER_OPTIONS,
            redirect_https=self.charm_config.redirect_https,
        )

        https_service = create_https_service(
            https_service=asdict(HTTPS_SERVICE),
            ssl_cert=ssl_cert,
            server_ip=server_ip,
            unit_name=unit_name,
            worker_counts=self.charm_config.worker_counts,
            is_leader=self.unit.is_leader(),
            error_files=error_files,
            service_ports=PORTS,
            server_options=SERVER_OPTIONS,
        )

        services = [http_service, https_service]

        if self.charm_config.enable_hostagent_messenger:
            grpc_service = create_grpc_service(
                grpc_service=asdict(GRPC_SERVICE),
                ssl_cert=ssl_cert,
                server_ip=server_ip,
                unit_name=unit_name,
                error_files=error_files,
                service_ports=PORTS,
                server_options=SERVER_OPTIONS,
            )
            services.append(grpc_service)

        if self._stored.enable_ubuntu_installer_attach:
            services.append(
                create_ubuntu_installer_attach_service(
                    ubuntu_installer_attach_service=asdict(
                        UBUNTU_INSTALLER_ATTACH_SERVICE
                    ),
                    ssl_cert=ssl_cert,
                    server_ip=server_ip,
                    unit_name=unit_name,
                    error_files=error_files,
                    service_ports=PORTS,
                    server_options=SERVER_OPTIONS,
                )
            )

        relation.data[self.unit].update({"services": yaml.safe_dump(services)})
        self.unit.status = WaitingStatus("")

    def _website_relation_changed(self, event: RelationChangedEvent) -> None:
        """
        Writes the HAProxy-provided SSL certificate for
        Landscape Server, if config has not provided one.
        """
        config_ssl_cert = self.charm_config.ssl_cert

        if config_ssl_cert != "DEFAULT":
            # No-op: cert has been provided by config.
            return

        if "ssl_cert" not in event.relation.data[event.unit]:
            return

        self.unit.status = MaintenanceStatus("Configuring HAProxy")
        haproxy_ssl_cert = event.relation.data[event.unit]["ssl_cert"]

        # Sometimes the data has not been encoded properly in the HA charm
        if haproxy_ssl_cert.startswith("b'"):
            haproxy_ssl_cert = haproxy_ssl_cert[2:-1]

        if haproxy_ssl_cert != "DEFAULT":
            # If DEFAULT, cert is being managed by a third party,
            # possibly a subordinate charm.
            try:
                write_ssl_cert(haproxy_ssl_cert)
            except SSLCertReadException as e:
                self.unit.status = BlockedStatus(str(e))
                return

        self.unit.status = ActiveStatus("Unit is ready")
        self._update_haproxy_connection(event.relation)

        self._update_ready_status()

    def _website_relation_departed(self, event: RelationDepartedEvent) -> None:
        event.relation.data[self.unit].update({"services": ""})

    def _on_haproxy_route_relation_joined(
        self, event: RelationJoinedEvent | RelationChangedEvent
    ) -> None:
        self._provide_all_haproxy_route_requirements()

    def _provide_all_haproxy_route_requirements(self) -> None:
        unit_ip = self.unit_ip
        leader_ip = self._stored.leader_ip
        if not unit_ip or not leader_ip:
            return

        cfg = self.charm_config
        workers = cfg.worker_counts

        appserver_ports = [cfg.appserver_base_port + i for i in range(workers)]
        pingserver_ports = [cfg.pingserver_base_port + i for i in range(workers)]
        message_server_ports = [
            cfg.message_server_base_port + i for i in range(workers)
        ]
        api_ports = [cfg.api_base_port + i for i in range(workers)]

        forwarded_proto_https = [("X-Forwarded-Proto", "https")]
        redirect_https = cfg.redirect_https
        # "none" disables HTTPS redirects everywhere; "all" forces them everywhere
        # including routes that normally allow plain HTTP (ping, repository);
        # "default" uses per-route defaults.
        allow_http_default = redirect_https == "none"
        allow_http_always = redirect_https != "all"

        hostname = leader_ip
        if self.charm_config.root_url:
            parsed = urlparse(self.charm_config.root_url)
            if name := parsed.hostname:
                hostname = name

        # The `sni` and haproxy-route `hostname` fields are validated as domain
        # names, so they can't be set to `hostname` when that's still the
        # leader_ip fallback (i.e. root_url isn't configured with a real hostname).
        sni = hostname if validators.domain(hostname) else None
        # Extra hostnames (e.g. a wildcard for subdomain accounts) only make
        # sense alongside a primary hostname, so they're dropped without one.
        additional_hostnames = cfg.additional_hostnames if sni else []

        appserver_paths = ["/", "/hash-id-databases"]

        model_uuid = self.model.uuid

        self.appserver_haproxy_route.provide_haproxy_route_requirements(
            service=f"landscape-appserver-{model_uuid}",
            ports=appserver_ports,
            paths=appserver_paths,
            protocol="http",
            **cfg.haproxy_health_checks.appserver.route_kwargs(),
            **cfg.haproxy_timeouts.appserver.route_kwargs(),
            header_rewrite_expressions=forwarded_proto_https,
            allow_http=allow_http_default,
            unit_address=unit_ip,
            hostname=sni,
            additional_hostnames=additional_hostnames,
            # Because this route contains `/`
            # it will swallow the others so they
            # need to be denied to avoid a race.
            deny_paths=[
                "/ping",
                "/message-system",
                "/attachment",
                "/api",
                "/upload",
                "/repository",
                "/debarchive",
            ],
        )
        self.pingserver_haproxy_route.provide_haproxy_route_requirements(
            service=f"landscape-pingserver-{model_uuid}",
            ports=pingserver_ports,
            paths=["/ping"],
            protocol="http",
            **cfg.haproxy_health_checks.pingserver.route_kwargs(),
            **cfg.haproxy_timeouts.pingserver.route_kwargs(),
            header_rewrite_expressions=forwarded_proto_https,
            allow_http=allow_http_always,
            unit_address=unit_ip,
            hostname=sni,
            additional_hostnames=additional_hostnames,
        )
        self.message_server_haproxy_route.provide_haproxy_route_requirements(
            service=f"landscape-message-server-{model_uuid}",
            ports=message_server_ports,
            paths=["/message-system", "/attachment"],
            protocol="http",
            **cfg.haproxy_health_checks.message_server.route_kwargs(),
            **cfg.haproxy_timeouts.message_server.route_kwargs(),
            header_rewrite_expressions=forwarded_proto_https,
            allow_http=allow_http_default,
            unit_address=unit_ip,
            hostname=sni,
            additional_hostnames=additional_hostnames,
        )
        self.api_haproxy_route.provide_haproxy_route_requirements(
            service=f"landscape-api-{model_uuid}",
            ports=api_ports,
            paths=["/api"],
            protocol="http",
            **cfg.haproxy_health_checks.api.route_kwargs(),
            **cfg.haproxy_timeouts.api.route_kwargs(),
            header_rewrite_expressions=forwarded_proto_https,
            allow_http=allow_http_default,
            unit_address=unit_ip,
            hostname=sni,
            additional_hostnames=additional_hostnames,
        )
        if (
            self._install_source_is_snap
            and self._snap_daemon_name("landscape-package-upload") is None
        ):
            self._clear_route_relation_data("package-upload-haproxy-route")
        else:
            self.package_upload_haproxy_route.provide_haproxy_route_requirements(
                service=f"landscape-package-upload-{model_uuid}",
                ports=[cfg.package_upload_base_port],
                paths=["/upload"],
                protocol="http",
                **cfg.haproxy_health_checks.package_upload.route_kwargs(),
                **cfg.haproxy_timeouts.package_upload.route_kwargs(),
                header_rewrite_expressions=forwarded_proto_https,
                allow_http=allow_http_default,
                unit_address=unit_ip,
                hostname=sni,
                additional_hostnames=additional_hostnames,
            )
        # Repository uses appserver ports and allow_http=True because clients
        # (e.g. apt) call it over plain HTTP and cannot follow HTTPS redirects.
        # It has its own route rather than being merged with appserver because
        # it has different allow_http and deny_paths semantics.
        self.repository_haproxy_route.provide_haproxy_route_requirements(
            service=f"landscape-repository-{model_uuid}",
            ports=appserver_ports,
            paths=["/repository"],
            protocol="http",
            **cfg.haproxy_health_checks.repository.route_kwargs(),
            **cfg.haproxy_timeouts.repository.route_kwargs(),
            header_rewrite_expressions=forwarded_proto_https,
            allow_http=allow_http_always,
            unit_address=unit_ip,
            hostname=sni,
            additional_hostnames=additional_hostnames,
        )
        if self._hostagent_messenger_tls_serving():
            self.hostagent_messenger_haproxy_route.provide_haproxy_route_requirements(
                service=f"landscape-hostagent-messenger-{model_uuid}",
                ports=[cfg.hostagent_server_base_port],
                protocol="https",
                external_grpc_port=HOSTAGENT_MESSENGER_EXTERNAL_PORT,
                unit_address=unit_ip,
                hostname=sni,
            )
        else:
            self._clear_route_relation_data(HOSTAGENT_MESSENGER_ROUTE_RELATION)
        if self._ubuntu_installer_attach_tls_ready():
            self.ubuntu_installer_attach_haproxy_route.provide_haproxy_route_requirements(
                service=f"landscape-ubuntu-installer-attach-{model_uuid}",
                ports=[cfg.ubuntu_installer_attach_base_port],
                protocol="https",
                external_grpc_port=UBUNTU_INSTALLER_ATTACH_EXTERNAL_PORT,
                unit_address=unit_ip,
                hostname=sni,
            )
        else:
            self._clear_route_relation_data("ubuntu-installer-attach-haproxy-route")

    def _clear_route_relation_data(self, relation_name: str) -> None:
        """Withdraw the route this unit (and app, if leader) published."""
        for relation in self.model.relations.get(relation_name, []):
            relation.data[self.unit].clear()
            if self.unit.is_leader():
                relation.data[self.app].clear()

    def _get_certificate_requests(
        self, _capabilities=None
    ) -> list[CertificateRequestAttributes]:
        """
        Return the certificate request shared by the gRPC services that serve
        TLS, if any of them is enabled.
        """
        unit_ip = self.unit_ip
        grpc_service_enabled = (
            self._stored.enable_ubuntu_installer_attach
            or self.charm_config.enable_hostagent_messenger
        )
        if not grpc_service_enabled or not unit_ip:
            return []

        hostname = urlparse(self.charm_config.root_url or "").hostname
        if hostname and validators.domain(hostname):
            return [
                CertificateRequestAttributes(
                    common_name=hostname, sans_ip=[unit_ip], sans_dns=[hostname]
                )
            ]
        return [CertificateRequestAttributes(common_name=unit_ip, sans_ip=[unit_ip])]

    def _on_certificate_available(self, _) -> None:
        self._sync_grpc_tls()
        self._provide_all_haproxy_route_requirements()

    def _on_certificates_relation_broken(self, _) -> None:
        self._sync_grpc_tls()
        self._provide_all_haproxy_route_requirements()

    def _relation_active(self, relation_name: str) -> bool:
        return any(
            relation.active for relation in self.model.relations.get(relation_name, [])
        )

    def _ubuntu_installer_attach_tls_wanted(self) -> bool:
        return bool(
            self.charm_config.enable_ubuntu_installer_attach
            and self._relation_active(CERTIFICATES_RELATION)
        )

    def _hostagent_messenger_tls_wanted(self) -> bool:
        return bool(
            self.charm_config.enable_hostagent_messenger
            and self._relation_active(CERTIFICATES_RELATION)
        )

    def _ubuntu_installer_attach_tls_ready(self) -> bool:
        """Whether a certificate and key have been assigned for the service."""
        if not self._ubuntu_installer_attach_tls_wanted():
            return False
        requests = self._get_certificate_requests()
        if not requests:
            return False
        certificate, private_key = self.certificates.get_assigned_certificate(
            requests[0]
        )
        return bool(certificate and private_key)

    def _hostagent_messenger_tls_serving(self) -> bool:
        """
        Whether hostagent-messenger serves TLS, so haproxy can re-encrypt to it.
        False until a certificate is issued, or if the installed Landscape
        Server can't serve TLS (its service.conf migration drops the settings).
        """
        return bool(
            self._hostagent_messenger_tls_wanted()
            and grpc_server_tls_settings(HOSTAGENT_SERVER_SECTION)
        )

    def _sync_grpc_tls(self) -> None:
        """
        Make the gRPC services serve TLS with the certificate issued over the
        `certificates` relation, or plaintext when there is none.

        Until the first certificate is issued the services stay plaintext. A
        certificate being renewed keeps being served until its replacement arrives.
        """
        services = (
            (
                LANDSCAPE_UBUNTU_INSTALLER_ATTACH,
                UBUNTU_INSTALLER_ATTACH_SECTION,
                self._ubuntu_installer_attach_tls_wanted(),
                self._stored.enable_ubuntu_installer_attach,
                write_ubuntu_installer_attach_tls,
                remove_ubuntu_installer_attach_tls,
            ),
            (
                LANDSCAPE_HOSTAGENT_MESSENGER,
                HOSTAGENT_SERVER_SECTION,
                self._hostagent_messenger_tls_wanted(),
                self.charm_config.enable_hostagent_messenger,
                write_hostagent_messenger_tls,
                remove_hostagent_messenger_tls,
            ),
        )
        tls_material = None
        if any(wanted for _, _, wanted, *_ in services):
            tls_material = self._grpc_tls_material()

        for service, section, wanted, enabled, write_tls, remove_tls in services:
            try:
                if not wanted:
                    changed = remove_tls()
                elif tls_material is None:
                    logger.info("Waiting for a TLS certificate for `%s`", service)
                    continue
                else:
                    changed = write_tls(
                        *tls_material,
                        self._landscape_uid,
                        self.root_gid,
                    )
                    if not grpc_server_tls_settings(section):
                        logger.warning(
                            "The installed Landscape Server can't serve `%s` over TLS",
                            service,
                        )
            except (OSError, ServiceConfMissing) as e:
                logger.error("Failed to configure %s TLS: %s", service, e)
                self.unit.status = BlockedStatus(f"Failed to configure `{service}` TLS")
                continue

            if changed and enabled and not self._stored.paused:
                try:
                    self._service_restart(service)
                except (SystemdError, CalledProcessError, snap.SnapError) as e:
                    logger.error("Failed to restart %s: %s", service, e)

    def _grpc_tls_material(self) -> tuple[str, str] | None:
        """
        Return the issued certificate (leaf followed by its chain) and private
        key, or None if no certificate has been issued yet.
        """
        requests = self._get_certificate_requests()
        if not requests:
            return None
        certificate, private_key = self.certificates.get_assigned_certificate(
            requests[0]
        )
        if not certificate or not private_key:
            return None
        leaf = str(certificate.certificate)
        chain = "\n".join(
            [leaf] + [str(c) for c in certificate.chain if str(c) != leaf]
        )
        return chain, str(private_key)

    def _on_get_service_conf_action(self, event: ActionEvent) -> None:
        event.set_results({"config": json.dumps(read_service_conf())})

    def _nrpe_external_master_relation_joined(self, event: RelationJoinedEvent) -> None:
        self._update_nrpe_checks(event.relation)

    def _update_nrpe_checks(self, relation: Relation):
        logger.debug("Configuring NRPE checks")

        if self.unit.is_leader():
            services_to_add = DEFAULT_SERVICES + LEADER_SERVICES
            services_to_remove = ()
        else:
            services_to_add = DEFAULT_SERVICES
            services_to_remove = LEADER_SERVICES

        if self._install_source_is_snap:
            services_to_add = tuple(
                service
                for service in services_to_add
                if self._snap_daemon_name(service) is not None
            )

        monitors = {
            "monitors": {
                "remote": {
                    "nrpe": {s: {"command": f"check_{s}"} for s in services_to_add},
                },
            },
        }

        relation.data[self.unit].update(
            {
                "monitors": yaml.safe_dump(monitors),
            }
        )

        if not os.path.exists(NRPE_D_DIR):
            logger.debug("NRPE directories not ready")
            return

        for service in services_to_add:
            service_cfg = service.replace("-", "_")
            cfg_filename = os.path.join(NRPE_D_DIR, f"check_{service_cfg}.cfg")

            if os.path.exists(cfg_filename) and not self._install_source_is_snap:
                continue

            systemd_service = service
            if self._install_source_is_snap:
                daemon = self._snap_daemon_name(service)
                systemd_service = f"snap.{LANDSCAPE_SNAP}.{daemon}.service"

            with open(cfg_filename, "w") as cfg_fp:
                cfg_fp.write(
                    f"""# check {service}
# The following header was added by the landscape-server charm
# Modifying it will affect nagios monitoring and alerting
# servicegroups: juju
"""
                    f"command[check_{service}]=/usr/local/lib/nagios/plugins/"
                    f"check_systemd.py {systemd_service}\n"
                )

        for service in services_to_remove:
            service_cfg = service.replace("-", "_")
            cfg_filename = os.path.join(NRPE_D_DIR, f"check_{service_cfg}.cfg")

            if not os.path.exists(cfg_filename):
                continue

            os.remove(cfg_filename)

    def _application_dashboard_relation_joined(self, event: RelationJoinedEvent):
        if not self.unit.is_leader():
            return

        root_url = self.charm_config.root_url
        if not root_url:
            root_url = "https://" + str(
                self.model.get_binding(event.relation).network.bind_address
            )

        site_name = self.charm_config.site_name
        if site_name:
            subtitle = f"[{site_name}] Systems management"
            group = f"[{site_name}] LMA"
        else:
            subtitle = "Systems management"
            group = "LMA"

        icon_file = f"{self.charm_dir or ''}/icon.svg"
        if os.path.exists(icon_file):
            with open(icon_file) as fp:
                icon_data = fp.read()
        else:
            icon_data = None

        event.relation.data[self.app].update(
            {
                "name": "Landscape",
                "url": root_url,
                "subtitle": subtitle,
                "group": group,
                "icon": icon_data,
            }
        )

    def _update_debarchive_relations(
        self, notify_secret_token_changed: bool = False
    ) -> None:
        """Publish the Landscape root URL to all related debarchive charms."""
        if not self.unit.is_leader():
            return

        relations = self.model.relations.get("debarchive", [])
        if not relations:
            return

        leader_ip = self._stored.leader_ip
        if not leader_ip:
            # `_stored.leader_ip` is only populated from replicas-relation-changed,
            # which may not have fired yet (e.g. a single-unit deployment). Fall
            # back to resolving our own bind address so we can still publish.
            peer_relation = self.model.get_relation("replicas")
            if peer_relation is not None:
                binding = self.model.get_binding(peer_relation)
                if binding and binding.network.bind_address:
                    leader_ip = str(binding.network.bind_address)
                    self._stored.leader_ip = leader_ip

        secret_token = self._get_secret_token()
        if not secret_token:
            logger.warning(
                "Skipping debarchive relation update: secret token is not yet available"
            )
            return

        hostname = leader_ip
        if self.charm_config.root_url:
            parsed = urlparse(self.charm_config.root_url)
            if parsed.hostname:
                hostname = parsed.hostname

        for relation in relations:
            # Reuse the per-relation secret rather than creating (and leaking) a
            # new one on every hook invocation.
            existing_id = relation.data[self.app].get("secret-token-id")
            if existing_id:
                try:
                    secret = self.model.get_secret(id=existing_id)
                    if notify_secret_token_changed:
                        secret.set_content({"secret-token": secret_token})
                except (SecretNotFoundError, ModelError):
                    logger.warning(
                        "Debarchive relation has stale secret-token-id %s; "
                        "creating a new secret",
                        existing_id,
                    )
                    secret = self.app.add_secret({"secret-token": secret_token})
            else:
                secret = self.app.add_secret({"secret-token": secret_token})
            secret.grant(relation)
            relation.data[self.app]["hostname"] = hostname
            relation.data[self.app]["secret-token-id"] = secret.id
            if notify_secret_token_changed:
                revision = int(
                    relation.data[self.app].get("secret-token-revision", "0")
                )
                relation.data[self.app]["secret-token-revision"] = str(revision + 1)

    def _on_task_handler_relation_changed(
        self, event: RelationJoinedEvent | RelationChangedEvent
    ) -> None:
        """Handle both directions of the task-handler relation."""
        # Leader publishes the shared stores DB credentials to the task-handler.
        self._update_task_handler_relations()
        # Every unit consumes the outbox client certificates the task-handler
        # sends back, so the local outbox snap can reach the task-handler.
        self._consume_task_handler_certs(event.relation)

    def _landscape_hostname(self) -> str | None:
        """Return the external Landscape hostname (root_url host, else leader IP).

        Mirrors the hostname ``_update_debarchive_relations`` publishes: the
        configured ``root_url`` hostname when set, otherwise the leader IP (with
        a fallback to this unit's peer-binding address).
        """
        leader_ip = self._stored.leader_ip
        if not leader_ip:
            peer_relation = self.model.get_relation("replicas")
            if peer_relation is not None:
                binding = self.model.get_binding(peer_relation)
                if binding and binding.network.bind_address:
                    leader_ip = str(binding.network.bind_address)
                    self._stored.leader_ip = leader_ip

        hostname = leader_ip
        if self.charm_config.root_url:
            parsed = urlparse(self.charm_config.root_url)
            if parsed.hostname:
                hostname = parsed.hostname
        return hostname or None

    def _update_task_handler_relations(self) -> None:
        """Publish the task-handler relation data to related task-handler charms.

        Sends the shared store DB credentials (non-secret fields on the app
        databag, the store password through a granted Juju secret, mirroring
        ``_update_debarchive_relations``) plus the external Landscape hostname the
        task-handler uses to register its gRPC service with haproxy and as a
        server-certificate SAN.
        """
        if not self.unit.is_leader():
            return

        relations = self.model.relations.get(TASK_HANDLER_RELATION, [])
        if not relations:
            return

        stores = read_service_conf().get("stores", {})
        if not stores:
            logger.warning(
                "Skipping task-handler relation update: "
                "no [stores] section in service.conf"
            )
            return

        host, _, port = stores.get("host", "").partition(":")
        databag = {
            "host": host,
            "port": port or str(DEFAULT_POSTGRES_PORT),
            "user": stores.get("user", "landscape"),
            "main": stores.get("main", DEFAULT_STORE_NAMES["main"]),
            "account_1": stores.get("account_1", DEFAULT_STORE_NAMES["account_1"]),
            "resource_1": stores.get("resource_1", DEFAULT_STORE_NAMES["resource_1"]),
            "sslmode": stores.get("sslmode", "disable"),
        }
        for optional in ("sslrootcert", "sslcert", "sslkey"):
            value = stores.get(optional)
            if value:
                databag[optional] = value

        # Share the external Landscape hostname (as the landscape-debarchive
        # relation does) so the task-handler can register its gRPC service with
        # haproxy under that name and use it as a server-certificate SAN.
        hostname = self._landscape_hostname()
        if hostname:
            databag["hostname"] = hostname

        password = stores.get("password")
        if not password:
            logger.warning(
                "Skipping task-handler relation update: "
                "store password is not yet available"
            )
            return
        for relation in relations:
            existing_id = relation.data[self.app].get("secret-id")
            if existing_id:
                try:
                    secret = self.model.get_secret(id=existing_id)
                    if secret.get_content().get("password") != password:
                        secret.set_content({"password": password})
                except (SecretNotFoundError, ModelError):
                    logger.warning(
                        "task-handler relation has stale secret-id %s; "
                        "creating a new secret",
                        existing_id,
                    )
                    secret = self.app.add_secret({"password": password})
            else:
                secret = self.app.add_secret({"password": password})
            secret.grant(relation)
            relation.data[self.app].update(databag)
            relation.data[self.app]["secret-id"] = secret.id

    def _consume_task_handler_certs(self, relation: Relation) -> None:
        """Write the outbox client certs and configure the outbox snap.

        Runs on every unit (the outbox snap runs on every unit). Cert rotation
        rewrites the files in place; the gRPC address and certs dir are only set
        on the snap when they change, so a rotation does not restart the snap.
        """
        app_data = relation.data[relation.app] if relation.app else None
        if not app_data:
            return

        grpc_address = app_data.get("grpc-address")
        secret_id = app_data.get("certs-secret-id")
        if not grpc_address or not secret_id:
            logger.info("task-handler has not published its certs/grpc-address yet")
            return

        try:
            secret = self.model.get_secret(id=secret_id)
            content = secret.get_content(refresh=True)
        except (SecretNotFoundError, ModelError):
            logger.warning(
                "task-handler certs secret %s not found or inaccessible", secret_id
            )
            return

        ca = content.get("ca-cert")
        client_cert = content.get("client-cert")
        client_key = content.get("client-key")
        if not (ca and client_cert and client_key):
            logger.warning("task-handler certs secret is missing required fields")
            return

        try:
            self._write_outbox_certificates(ca, client_cert, client_key)
            self._configure_outbox_grpc(grpc_address, str(OUTBOX_GRPC_CERTS_DIR))
        except (snap.SnapError, OSError) as e:
            logger.error("Failed to configure outbox mTLS: %s", e)
            self.unit.status = BlockedStatus("Failed to configure outbox mTLS")

    @staticmethod
    def _write_outbox_certificates(ca: str, client_cert: str, client_key: str) -> None:
        """Atomically write the outbox client certificate material to disk."""
        OUTBOX_GRPC_CERTS_DIR.mkdir(parents=True, exist_ok=True)
        LandscapeServerCharm._atomic_write(OUTBOX_GRPC_CERTS_DIR / "ca.crt", ca, 0o644)
        LandscapeServerCharm._atomic_write(
            OUTBOX_GRPC_CERTS_DIR / "client.crt", client_cert, 0o644
        )
        LandscapeServerCharm._atomic_write(
            OUTBOX_GRPC_CERTS_DIR / "client.key", client_key, 0o600
        )

    @staticmethod
    def _atomic_write(path: Path, content: str, mode: int) -> None:
        """Atomically write ``content`` to ``path`` with the given permissions."""
        tmp_path = path.with_name(f".{path.name}.tmp")
        tmp_path.write_text(content)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)

    def _configure_outbox_grpc(self, grpc_address: str, certs_dir: str) -> None:
        """Point the outbox snap at the task-handler gRPC endpoint and cert dir.

        Only writes snap config (and restarts) when a value actually changes so
        that certificate rotation, which keeps the same address and directory,
        does not restart the outbox snap.
        """
        outbox = snap.SnapCache()[LANDSCAPE_OUTBOX_SNAP]
        desired = {
            "landscape.task-handler.grpc-address": grpc_address,
            "landscape.task-handler.grpc-certs-dir": certs_dir,
        }
        try:
            current = outbox.get(None, typed=True) or {}
        except snap.SnapError:
            current = {}

        changed = {
            key: value
            for key, value in desired.items()
            if self._nested_get(current, key) != value
        }
        if not changed:
            return

        outbox.set(changed)
        check_call(["snap", "restart", LANDSCAPE_OUTBOX_SNAP])

    @staticmethod
    def _nested_get(config: dict, dotted_key: str):
        """Return a value from a nested snap config dict addressed by a dotted key."""
        node = config
        for part in dotted_key.split("."):
            if not isinstance(node, dict):
                return None
            node = node.get(part)
        return node

    def _leader_elected(self, event: LeaderElectedEvent) -> None:
        # Just because we received this event does not mean we are
        # guaranteed to be the leader by the time we process it. See
        # https://juju.is/docs/sdk/leader-elected-event

        if self.unit.is_leader():
            # Update any nrpe checks.
            peer_relation = self.model.get_relation("replicas")
            ip = str(self.model.get_binding(peer_relation).network.bind_address)
            peer_relation.data[self.app].update({"leader-ip": ip})

            update_service_conf(
                {
                    "package-search": {
                        "host": "localhost",
                    },
                }
            )

            # Now that we (may) have a leader IP, refresh any debarchive
            # relations that depend on it for their root URL fallback.
            self._update_debarchive_relations()
            self._update_task_handler_relations()

        self._leader_changed()

    def _leader_settings_changed(self, event: LeaderSettingsChangedEvent) -> None:
        """
        Applies changes on non-leader units after a new leader is elected
        Deprecated call from Juju 3.x
        It is better to handler non-leader specific configuration by using
        the peer relation replicas_relation_changed contents
        """

        if not self.unit.is_leader():
            peer_relation = self.model.get_relation("replicas")
            leader_ip = peer_relation.data[self.app].get("leader-ip")

            if leader_ip:
                update_service_conf(
                    {
                        "package-search": {
                            "host": leader_ip,
                        },
                    }
                )

        self._leader_changed()

    def _leader_changed(self) -> None:
        """
        Generic updates that need to happen whenever leadership changes,
        in both leaders and non-leaders.
        """
        # Update any nrpe checks.
        nrpe_relations = self.model.relations.get("nrpe-external-master", [])

        for relation in nrpe_relations:
            self._update_nrpe_checks(relation)

        if self.unit.is_leader():
            # Enable leader services on this unit.
            paused_services = (
                s for s in LEADER_SERVICES if not self._service_running(s)
            )
            for service in paused_services:
                try:
                    self._service_resume(service)
                except (SystemdError, CalledProcessError, snap.SnapError) as e:
                    logger.warning(str(e))
        else:
            # Disable leader services on this unit. Requests will be directed to the
            # leader anyways.
            for service in LEADER_SERVICES:
                try:
                    self._service_pause(service)
                except (SystemdError, CalledProcessError, snap.SnapError) as e:
                    logger.warning(str(e))

        self._set_ports()

        self._provide_all_haproxy_route_requirements()
        self._update_ready_status(restart_services=True)

    def _on_replicas_relation_joined(self, event: RelationJoinedEvent) -> None:
        if self.unit.is_leader():
            ip = str(self.model.get_binding(event.relation).network.bind_address)
            event.relation.data[self.app].update({"leader-ip": ip})

        event.relation.data[self.unit].update({"unit-data": self.unit.name})

    def _on_replicas_relation_changed(self, event: RelationChangedEvent) -> None:
        leader_ip_value = event.relation.data[self.app].get("leader-ip")

        if leader_ip_value and leader_ip_value != self._stored.leader_ip:
            self._stored.leader_ip = leader_ip_value

        if not self.unit.is_leader():
            if leader_ip_value:
                update_service_conf(
                    {
                        "package-search": {
                            "host": leader_ip_value,
                        },
                    }
                )

        self._leader_changed()

        secret_token = self._get_secret_token()
        should_update = False
        if (secret_token) and (secret_token != self._stored.secret_token):
            self._write_secret_token(secret_token)
            self._stored.secret_token = secret_token
            should_update = True

        cookie_encryption_key = self._get_cookie_encryption_key()
        if (
            cookie_encryption_key
            and cookie_encryption_key != self._stored.cookie_encryption_key
        ):
            self._write_cookie_encryption_key(cookie_encryption_key)
            self._stored.cookie_encryption_key = cookie_encryption_key
            should_update = True

        if should_update:
            self._update_ready_status(restart_services=True)

    def _configure_smtp(
        self,
        relay_host: str,
        transport_security: TransportSecurity,
        has_credentials: bool,
    ) -> None:
        smtp_settings = {
            "relayhost": relay_host,
        }

        if has_credentials:
            smtp_settings.update(
                {
                    "smtp_sasl_auth_enable": "yes",
                    "smtp_sasl_password_maps": f"hash:{POSTFIX_SASL_PASSWD}",
                    "smtp_sasl_security_options": "noanonymous",
                }
            )

        if transport_security == TransportSecurity.STARTTLS:
            smtp_settings["smtp_tls_security_level"] = "encrypt"
        elif transport_security == TransportSecurity.TLS:
            smtp_settings["smtp_tls_security_level"] = "encrypt"
            smtp_settings["smtp_tls_wrappermode"] = "yes"

        # Rewrite postfix config.
        with open(POSTFIX_CF, "r") as postfix_config_file:
            new_lines = []
            for line in postfix_config_file:
                key = line.split("=")[0].strip() if "=" in line else None
                if key in smtp_settings:
                    new_line = f"{key} = {smtp_settings.pop(key)}"
                else:
                    new_line = line

                new_lines.append(new_line)

        for key, value in smtp_settings.items():
            new_lines.append(f"{key} = {value}")

        with open(POSTFIX_CF, "w") as postfix_config_file:
            postfix_config_file.write("\n".join(new_lines))

        # Restart postfix.
        if not service_reload("postfix"):
            self.unit.status = BlockedStatus("postfix configuration failed")
        else:
            self.unit.status = WaitingStatus("Waiting on relations")

    def _on_smtp_data_available(self, event: SmtpDataAvailableEvent) -> None:
        relation_data = self.smtp.get_relation_data_from_relation(event.relation)
        if relation_data is None:
            logger.warning("smtp_data_available fired but relation data is empty")
            return

        host = relation_data.host
        # Bracket bare hostnames and IPv4 addresses; IPv6 literals are already bracketed
        if not host.startswith("["):
            host = f"[{host}]"
        relay_host = f"{host}:{relation_data.port}" if relation_data.port else host

        has_credentials = (
            relation_data.user is not None and relation_data.password is not None
        )

        logger.info("Configuring SMTP relay: %s", relay_host)
        self._configure_smtp(
            relay_host, relation_data.transport_security, has_credentials
        )
        self._write_sasl_passwd(relay_host, relation_data.user, relation_data.password)

    def _on_smtp_relation_broken(self, _) -> None:
        self._clear_sasl_passwd()

    def _write_sasl_passwd(
        self, relay_host: str, user: str | None, password: str | None
    ) -> None:
        if user is not None and password is not None:
            sasl_passwd_line = f"{relay_host} {user}:{password}\n"
            fd = os.open(
                POSTFIX_SASL_PASSWD, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
            )
            with os.fdopen(fd, "w") as f:
                f.write(sasl_passwd_line)
            check_call(["postmap", POSTFIX_SASL_PASSWD])
            os.chmod(f"{POSTFIX_SASL_PASSWD}.db", 0o600)
            logger.info("SMTP SASL credentials written to %s", POSTFIX_SASL_PASSWD)
        else:
            self._clear_sasl_passwd()

    def _clear_sasl_passwd(self) -> None:
        for path in (POSTFIX_SASL_PASSWD, f"{POSTFIX_SASL_PASSWD}.db"):
            try:
                os.unlink(path)
                logger.info("Removed stale SMTP SASL file %s", path)
            except FileNotFoundError:
                pass

    def _oidc_service_conf(self) -> dict[str, str]:
        """Return the OIDC settings to write to service.conf.

        When OIDC is not configured, empty values are returned so the server's
        service.conf migration removes any settings left behind by an earlier
        configuration.
        """
        if self.charm_config.oidc_issuer:
            return {
                "oidc-issuer": self.charm_config.oidc_issuer,
                "oidc-client-id": self.charm_config.oidc_client_id or "",
                "oidc-client-secret": self.charm_config.oidc_client_secret or "",
                "oidc-logout-url": self.charm_config.oidc_logout_url or "",
            }
        return {
            "oidc-issuer": "",
            "oidc-client-id": "",
            "oidc-client-secret": "",
            "oidc-logout-url": "",
        }

    def _openid_service_conf(self) -> dict[str, str]:
        """Return the OpenID settings to write to service.conf.

        When OpenID is not configured, empty values are returned so the
        server's service.conf migration removes any settings left behind by an
        earlier configuration.
        """
        if self.charm_config.openid_provider_url:
            return {
                "openid-provider-url": self.charm_config.openid_provider_url,
                "openid-logout-url": self.charm_config.openid_logout_url or "",
            }
        return {
            "openid-provider-url": "",
            "openid-logout-url": "",
        }

    def _check_account_exists(self) -> bool:
        """Checks whether the initial account exists in the database.

        The check script exits 0 if the account exists and 1 if it does not;
        any other failure is treated as "no account".
        """
        if self._stored.account_bootstrapped:
            return True

        logger.info("Checking whether the account has been bootstrapped...")
        if self._install_source_is_snap:
            script = self._stage_snap_script(CHECK_ACCOUNT_SCRIPT, "check_account.py")
            command = self._landscape_command(
                ["/opt/venvs/landscape/bin/python3", script]
            )
            env = self._landscape_env()
        else:
            command = [get_landscape_python(), CHECK_ACCOUNT_SCRIPT]
            env = get_modified_env_vars()
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                env=env,
                timeout=LANDSCAPE_SCRIPT_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            logger.error("Failed to run account check script: %s", e)
            return False
        if result.returncode == 1:
            return False
        if result.returncode:
            logger.error("Account check script failed: %s", result.stderr)
            return False

        self._stored.account_bootstrapped = True
        return True

    def _bootstrap_account(self):
        """If admin account details are provided, create admin"""
        if not self.unit.is_leader():
            return
        karg = {}  # Keyword args for command line
        karg["admin_email"] = self.charm_config.admin_email
        karg["admin_name"] = self.charm_config.admin_name
        karg["admin_password"] = self.charm_config.admin_password
        required_args = karg.values()
        if not any(required_args):  # Return since no args are specified
            return
        if self._check_account_exists():  # Admin already created
            return
        if not all(required_args):  # Some required args are missing
            logger.error(
                "Admin email, name, and password required for bootstrap account"
            )
            return
        karg["root_url"] = self.charm_config.root_url
        if not karg["root_url"] and self._stored.leader_ip:
            karg["root_url"] = "https://" + self._stored.leader_ip
        if not karg["root_url"]:
            logger.warning("Skipping bootstrap: root_url not yet available")
            return
        karg["registration_key"] = self.charm_config.registration_key
        karg["system_email"] = self.charm_config.system_email

        # Collect command line arguments
        args = [self._bootstrap_account_script]
        for key, value in karg.items():
            if not value:
                continue
            args.append("--" + key)
            args.append(value)

        secret_args = ["admin_password", "registration_key"]
        logged_args = get_args_with_secrets_removed(args, secret_args)
        logger.info(logged_args)

        try:
            result = subprocess.run(
                self._landscape_command(args),
                capture_output=True,
                text=True,
                env=self._landscape_env(),
            )
        except FileNotFoundError:
            logger.error("Bootstrap script not found!")
            logger.error(self._bootstrap_account_script)
            return
        logger.info(result.stdout)
        if result.returncode:
            if "DuplicateAccountError" in result.stderr:
                logger.error("Cannot bootstrap b/c account is already there!")
                self._stored.account_bootstrapped = True
            elif "no pg_hba.conf entry" in result.stderr:
                # Patroni regenerates pg_hba.conf asynchronously after the
                # landscape role is created by the schema script. Raise so
                # Juju retries the hook once Patroni has reloaded.
                raise PgHbaNotReadyError(result.stderr)
            else:
                logger.error(result.stderr)
        else:
            logger.info("Admin account successfully bootstrapped!")
            self._stored.account_bootstrapped = True

    def _set_autoregistration(self) -> None:
        """Turns autoregistration on or off.

        Only the leader does this to prevent unnecessary DB writes.
        We can only do this after the initial account is bootstrapped.
        """
        on = "on" if self.charm_config.autoregistration else "off"

        if not self.unit.is_leader():
            return

        if not self._check_account_exists():
            logger.error("Cannot modify autoregistration because no account exists.")
            return

        logger.info("Setting autoregistration...")
        command = ["python3", AUTOREGISTRATION_SCRIPT, on]
        if self._install_source_is_snap:
            # Stage the helper in SNAP_DATA for the confined snap.
            snap_script = self._stage_snap_script(
                AUTOREGISTRATION_SCRIPT, "autoregistration.py"
            )
            command = ["/opt/venvs/landscape/bin/python3", snap_script, on]

        if self._install_source_is_snap:
            command = self._landscape_command(command)
            env = self._landscape_env()
        else:
            command = [get_landscape_python(), AUTOREGISTRATION_SCRIPT, on]
            env = get_modified_env_vars()

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            env=env,
            timeout=LANDSCAPE_SCRIPT_TIMEOUT,
        )

        logger.info(result.stdout)

        if result.returncode:
            logger.error(result.stderr)

    def _pause(self, event: ActionEvent) -> None:
        self.unit.status = MaintenanceStatus("Stopping services")
        event.log("Stopping services")

        try:
            if self._install_source_is_snap:
                snap.SnapCache()[LANDSCAPE_SNAP].stop()
            else:
                check_call([LSCTL, "stop"], env=get_modified_env_vars())
        except (CalledProcessError, snap.SnapError) as e:
            logger.error("Stopping services failed: %s", e)
            self.unit.status = BlockedStatus("Failed to stop services")
            event.fail("Failed to stop services")
            return

        try:
            snap.SnapCache()[LANDSCAPE_OUTBOX_SNAP].stop()
        except snap.SnapError as e:
            logger.error("Failed to stop landscape-outbox snap: %s", e)
            self.unit.status = BlockedStatus("Failed to stop landscape-outbox snap")
            event.fail(f"Failed to stop landscape-outbox snap: {str(e)}")
            return

        self.unit.status = MaintenanceStatus("Services stopped")
        self._stored.running = False
        self._stored.paused = True

    def _resume(self, event: ActionEvent):
        self.unit.status = MaintenanceStatus("Starting services")
        event.log("Starting services")

        try:
            if self._install_source_is_snap:
                self._start_snap_services()
            else:
                start_result = subprocess.run(
                    [LSCTL, "start"],
                    capture_output=True,
                    text=True,
                    env=get_modified_env_vars(),
                )
                check_call([LSCTL, "status"], env=get_modified_env_vars())
        except (CalledProcessError, snap.SnapError) as e:
            logger.error("Starting services failed: %s", e)
            self.unit.status = MaintenanceStatus("Stopping services")
            if self._install_source_is_snap:
                snap.SnapCache()[LANDSCAPE_SNAP].stop()
                event.fail(f"Failed to start services: {e}")
            else:
                logger.error("lsctl start output: %s", start_result.stdout)
                subprocess.run([LSCTL, "stop"], env=get_modified_env_vars())
                event.fail(f"Failed to start services: {start_result.stdout}")
            self.unit.status = BlockedStatus("Failed to start services")
            return

        try:
            snap.SnapCache()[LANDSCAPE_OUTBOX_SNAP].start()
        except snap.SnapError as e:
            logger.error("Failed to start landscape-outbox snap: %s", e)
            self.unit.status = BlockedStatus("Failed to start landscape-outbox snap")
            event.fail(f"Failed to start landscape-outbox snap: {str(e)}")
            return

        self._stored.running = True
        self._stored.paused = False
        self.unit.status = ActiveStatus("Unit is ready")
        self._update_ready_status()

    def _build_add_apt_repository_env(self) -> dict:
        env = os.environ.copy()
        for proxy_var, proxy_var_value in [
            ("http_proxy", self.charm_config.http_proxy),
            ("https_proxy", self.charm_config.https_proxy),
        ]:
            juju_proxy_var = f"JUJU_CHARM_{proxy_var.upper()}"

            # if the charm has a proxy conf configured, override juju_http(s)
            # configuration
            if proxy_var_value:
                env[proxy_var] = proxy_var_value
            elif juju_proxy_var in env:
                env[proxy_var] = env[juju_proxy_var]

            if proxy_var in env:
                logger.info(
                    f"add-apt-repository {proxy_var} variable set to : {env[proxy_var]}"
                )

        # juju_no_proxy is not perfectly compatible with Shell environment
        # let's handle only the no_proxy from the charm's configuration
        if self.charm_config.no_proxy:
            env["no_proxy"] = self.charm_config.no_proxy
            logger.info(
                f"add-apt-repository no_proxy variable set to: {env['no_proxy']}"
            )

        return env

    def _upgrade(self, event: ActionEvent) -> None:
        if self._stored.running:
            event.fail(
                "Cannot upgrade while running. Please run action "
                "'pause' prior to upgrade"
            )
            return

        prev_status = self.unit.status

        if self._install_source_is_snap:
            self.unit.status = MaintenanceStatus("Ensuring pinned snap revision")
            event.log("Ensuring the pinned landscape-server snap revision...")
            try:
                self._ensure_landscape_snap(refresh=True)
                self._install_hash_id_component()
            except (snap.SnapError, SnapRevisionError) as e:
                logger.error("Failed to refresh landscape-server snap: %s", e)
                event.fail(f"Failed to refresh landscape-server snap: {e}")
                self.unit.status = BlockedStatus("Failed to refresh snap")
                return
            self.unit.status = prev_status
            return

        self.unit.status = MaintenanceStatus("Upgrading packages")
        event.log("Upgrading Landscape packages...")

        try:
            for ppa in self.charm_config.landscape_ppas:
                check_call(
                    ["add-apt-repository", "-y", ppa],
                    env=self._build_add_apt_repository_env(),
                )
        except CalledProcessError as e:
            logger.error(
                "Failed to add APT repository %s during upgrade: %s",
                ppa,
                e,
            )
            event.fail(f"Failed to add APT repository {ppa}")
            self.unit.status = BlockedStatus("Failed to upgrade packages")
            return

        apt.update()

        packages = LANDSCAPE_PACKAGES
        if self._stored.enable_ubuntu_installer_attach:
            packages += (LANDSCAPE_UBUNTU_INSTALLER_ATTACH,)

        for package in packages:
            try:
                event.log(f"Upgrading {package}...")
                if package == LANDSCAPE_SERVER:
                    check_call(
                        ["apt-mark", "unhold", LANDSCAPE_SERVER, LANDSCAPE_HASH_IDS]
                    )
                pkg = apt.DebianPackage.from_apt_cache(package)
                pkg.ensure(state=apt.PackageState.Latest)
                installed = apt.DebianPackage.from_installed_package(package)
                event.log(f"Upgraded to {installed.version}...")
            except PackageNotFoundError as e:
                logger.error(
                    f"Could not upgrade package {package}. Reason: {e.message}"
                )
                event.fail(f"Could not upgrade package {package}. Reason: {e.message}")
                self.unit.status = BlockedStatus("Failed to upgrade packages")
                return
            finally:
                if package == LANDSCAPE_SERVER:
                    check_call(
                        ["apt-mark", "hold", LANDSCAPE_SERVER, LANDSCAPE_HASH_IDS]
                    )

        self.unit.status = prev_status

    def _migrate_schema(self, event: ActionEvent) -> None:
        allow_conn = event.params.get("allow-connections")

        if self._stored.running and not allow_conn:
            event.fail(
                "Cannot migrate schema while running. Please run action"
                " 'pause' prior to migration"
            )
            return

        prev_status = self.unit.status
        self.unit.status = MaintenanceStatus("Migrating schemas...")
        event.log("Running schema migration...")

        schema_args = []

        if allow_conn and self._schema_supports_flag("--allow-connections"):
            schema_args.append("--allow-connections")

        try:
            subprocess.run(
                self._schema_command(schema_args),
                check=True,
                text=True,
                env=self._landscape_env(),
            )
        except CalledProcessError as e:
            logger.error("Schema migration failed with error code %s", e.returncode)
            event.fail(f"Schema migration failed with error code {e.returncode}")
            self.unit.status = BlockedStatus("Failed schema migration")
        else:
            self.unit.status = prev_status

    def _hash_id_databases(self, event: ActionEvent) -> None:
        prev_status = self.unit.status
        self.unit.status = MaintenanceStatus("Hashing ID databases...")
        event.log("Running hash_id_databases")

        try:
            cmd = (
                [self._hash_id_databases_script]
                if self._install_source_is_snap
                else ["sudo", "-u", "landscape", self._hash_id_databases_script]
            )
            subprocess.run(
                self._landscape_command(cmd),
                check=True,
                text=True,
                env=self._landscape_env(),
            )
        except CalledProcessError as e:
            logger.error("Hashing ID databases failed with error code %s", e.returncode)
            event.fail(f"Hashing ID databases failed with error code {e.returncode}")
        finally:
            self.unit.status = prev_status

    def _migrate_service_conf(self, event: ActionEvent) -> None:
        source = "snap" if self._install_source_is_snap else "deb"
        migrate_service_conf(source)

    def _configure_ubuntu_installer_attach(self, enable: bool) -> None:
        """
        Install/uninstall the Ubuntu installer attach service. Do nothing if the
        configuration has not changed.

        In snap mode, the service is already present as a snap daemon; only
        start/stop is needed.
        """
        currently_enabled = self._stored.enable_ubuntu_installer_attach
        if currently_enabled and enable:
            return
        if not currently_enabled and enable:
            self.unit.status = MaintenanceStatus(
                "Enabling `landscape-ubuntu-installer-attach`"
            )
            if self._install_source_is_snap:
                try:
                    snap.SnapCache()[LANDSCAPE_SNAP].start(
                        ["ubuntu-installer-attach-messenger"], enable=True
                    )
                except snap.SnapError as e:
                    logger.error(
                        "Failed to start ubuntu-installer-attach-messenger: %s", e
                    )
                    raise e
                self._stored.enable_ubuntu_installer_attach = True
            else:
                try:
                    apt.add_package(
                        LANDSCAPE_UBUNTU_INSTALLER_ATTACH, update_cache=True
                    )
                    self._stored.enable_ubuntu_installer_attach = True
                except PackageError as e:
                    logger.error(
                        f"Failed to install ubuntu installer attach with error: {e}"
                    )
                    raise e
        elif currently_enabled and not enable:
            self.unit.status = MaintenanceStatus(
                "Disabling `landscape-ubuntu-installer-attach`"
            )
            if self._install_source_is_snap:
                try:
                    snap.SnapCache()[LANDSCAPE_SNAP].stop(
                        ["ubuntu-installer-attach-messenger"], disable=True
                    )
                except snap.SnapError as e:
                    logger.error(
                        "Failed to stop ubuntu-installer-attach-messenger: %s", e
                    )
                    raise e
                self._stored.enable_ubuntu_installer_attach = False
            else:
                try:
                    apt.remove_package(LANDSCAPE_UBUNTU_INSTALLER_ATTACH)
                    self._stored.enable_ubuntu_installer_attach = False
                except PackageError as e:
                    logger.error(
                        f"Failed to remove ubuntu installer attach with error: {e}"
                    )
                    raise e
        self.unit.status = WaitingStatus("Waiting on relations")


if __name__ == "__main__":  # pragma: no cover
    main(LandscapeServerCharm)
