# Copyright 2025-2026 Canonical Ltd
# See LICENSE file for licensing details.
#
# Learn more about testing at
# https://documentation.ubuntu.com/ops/latest/explanation/testing/

from grp import struct_group
import json
import lzma
import os
from pathlib import Path
from pwd import struct_passwd
import subprocess
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import (
    ANY,
    call,
    DEFAULT,
    Mock,
    mock_open,
    patch,
    PropertyMock,
)

from charmlibs import apt
from charmlibs.apt import PackageError, PackageNotFoundError
from charmlibs.snap import SnapError
from charmlibs.systemd import SystemdError
from charms.smtp_integrator.v0.smtp import TransportSecurity
from ops.charm import ActionEvent
from ops.model import ActiveStatus, BlockedStatus, WaitingStatus
from ops.testing import (
    ActionFailed,
    Context,
    Harness,
    MaintenanceStatus,
    PeerRelation,
    Relation,
    Secret,
    State,
    StoredState,
    SubordinateRelation,
    TCPPort,
)
import pytest
from scenario.errors import UncaughtCharmError
import yaml

from charm import (
    AUTOREGISTRATION_SCRIPT,
    BOOTSTRAP_ACCOUNT_SCRIPT,
    CHECK_ACCOUNT_SCRIPT,
    DEFAULT_OUTBOX_SNAP_CHANNEL,
    DEFAULT_SERVICES,
    get_modified_env_vars,
    GPG_HOME_DIR_DEFAULT,
    GPG_SERVICE_CONF_SECTIONS,
    HASH_ID_DATABASES,
    LANDSCAPE_OUTBOX_SNAP,
    LANDSCAPE_PACKAGES,
    LANDSCAPE_SCRIPT_TIMEOUT,
    LANDSCAPE_UBUNTU_INSTALLER_ATTACH,
    LandscapeServerCharm,
    LEADER_SERVICES,
    LSCTL,
    METRIC_INSTRUMENTED_SERVICE_PORTS,
    NRPE_D_DIR,
    SCHEMA_SCRIPT,
    UPDATE_WSL_DISTRIBUTIONS_SCRIPT,
)
from helpers import get_landscape_python, LANDSCAPE_VENV_PYTHON
from settings_files import AMQP_USERNAME, VHOSTS
from src.charm import LANDSCAPE_HASH_IDS, LANDSCAPE_HOSTED, LANDSCAPE_SERVER

IS_CI = os.getenv("GITHUB_ACTIONS", None) is not None
"""
GitHub actions will set `GITHUB_ACTIONS` during runs.
"""


class TestGrafanaMachineAgentRelation(unittest.TestCase):
    def _get_cos_agent_relation_config(self, state: State) -> dict:
        """
        Extract the cos-agent relation configuration.
        """
        for relation in state.relations:
            if relation.endpoint == "cos-agent":
                break
        else:
            raise ValueError("No cos-agent relation found.")

        return json.loads(relation.local_unit_data["config"])

    def test_relation(self):
        """
        Landscape provides configuration to the `cos-agent` relation when joined.

        Landscape provides metrics scrape jobs and metrics alert rules to the relation.
        """
        context = Context(LandscapeServerCharm)
        relation = Relation("cos-agent")
        state = State(relations=[relation])

        result = context.run(context.on.relation_joined(relation), state)
        config = self._get_cos_agent_relation_config(result)

        self.assertIn("metrics_scrape_jobs", config)
        self.assertIn("metrics_alert_rules", config)

    def test_landscape_alert_rules_included_in_relation(self):
        """Landscape publishes all service-specific alert rules over cos-agent."""
        context = Context(LandscapeServerCharm)
        relation = Relation("cos-agent")
        state = State(relations=[relation])

        result = context.run(context.on.relation_joined(relation), state)
        config = self._get_cos_agent_relation_config(result)

        alert_names = {
            rule["alert"]
            for group in config["metrics_alert_rules"]["groups"]
            for rule in group["rules"]
        }
        expected = {
            rule["alert"]
            for path in Path("src/prometheus_alert_rules").glob("*.yaml")
            for group in yaml.safe_load(path.read_text())["groups"]
            for rule in group["rules"]
        }
        self.assertEqual(expected - alert_names, set())

    def test_metrics_scrape_configs(self):
        """
        Landscape provides scrape configs for each instrumented Landscape service.
        """

        context = Context(LandscapeServerCharm)
        relation = Relation("cos-agent")
        state = State(relations=[relation])

        result = context.run(context.on.relation_joined(relation), state)
        config = self._get_cos_agent_relation_config(result)

        self.assertIn("metrics_scrape_jobs", config)
        scrape_jobs = config["metrics_scrape_jobs"]

        expected_static_configs = [
            {
                "targets": [f"localhost:{port}"],
                "labels": {"landscape_service": f"{service}"},
            }
            for service, port in METRIC_INSTRUMENTED_SERVICE_PORTS
        ]

        actual_static_configs = [scrape["static_configs"][0] for scrape in scrape_jobs]

        self.assertCountEqual(expected_static_configs, actual_static_configs)

    def test_scrape_interval(self):
        """
        Landscape exposes a Prometheus scrape interval configuration parameter
        and forwards it to the relation.
        """
        scrape_interval = "5m"
        context = Context(LandscapeServerCharm)
        relation = Relation("cos-agent")
        state = State(
            relations=[relation],
            config={"prometheus_scrape_interval": scrape_interval},
        )

        result = context.run(context.on.relation_joined(relation), state)
        config = self._get_cos_agent_relation_config(result)

        for scrape_job in config["metrics_scrape_jobs"]:
            self.assertEqual(scrape_interval, scrape_job["scrape_interval"])

    def test_dashboards_included_in_relation(self):
        """
        All Grafana dashboards from src/grafana_dashboards/ are included
        in the cos-agent relation data.
        """
        context = Context(LandscapeServerCharm)
        relation = Relation("cos-agent")
        state = State(relations=[relation])

        result = context.run(context.on.relation_joined(relation), state)
        config = self._get_cos_agent_relation_config(result)

        self.assertIn("dashboards", config)

        dashboard_dir = Path("src/grafana_dashboards")
        expected_count = len(list(dashboard_dir.glob("*.json")))
        self.assertEqual(len(config["dashboards"]), expected_count)

    def test_dashboards_are_valid_json(self):
        """
        Each dashboard in the relation data decompresses to valid JSON.
        """
        context = Context(LandscapeServerCharm)
        relation = Relation("cos-agent")
        state = State(relations=[relation])

        result = context.run(context.on.relation_joined(relation), state)
        config = self._get_cos_agent_relation_config(result)

        import base64

        for encoded in config["dashboards"]:
            raw = base64.b64decode(encoded)
            dashboard = json.loads(lzma.decompress(raw))
            self.assertIsInstance(dashboard, dict)
            self.assertIn("panels", dashboard)

    def test_dashboards_use_prometheusds_datasource(self):
        """
        All dashboard datasource references use ${prometheusds}.
        """
        dashboard_dir = Path("src/grafana_dashboards")
        for path in dashboard_dir.glob("*.json"):
            with open(path) as f:
                dashboard = json.load(f)
            for panel in dashboard.get("panels", []):
                ds = panel.get("datasource", {})
                if ds.get("type") == "prometheus":
                    self.assertEqual(
                        ds["uid"],
                        "${prometheusds}",
                        f"{path.name} panel"
                        f" '{panel.get('title')}'"
                        " should use ${{prometheusds}}",
                    )


class TestDebarchiveRelation:
    """
    Tests for the `debarchive` provider relation.

    When a debarchive charm relates, the leader publishes the Landscape
    hostname to the relation app databag along with a secret holding the
    Landscape secret token, which it grants to the relation.
    """

    def _debarchive_app_data(self, state: State) -> dict:
        for relation in state.relations:
            if relation.endpoint == "debarchive":
                return dict(relation.local_app_data)
        raise ValueError("No debarchive relation found.")

    def _stored_leader_ip(self, leader_ip: str) -> StoredState:
        return StoredState(
            owner_path="LandscapeServerCharm",
            content={"leader_ip": leader_ip},
        )

    def test_publishes_leader_ip_hostname_and_secret(self):
        """
        With no `root_url` configured, the leader publishes the stored leader IP
        as the hostname and shares the secret token via a granted secret.
        """
        context = Context(LandscapeServerCharm)
        relation = Relation("debarchive")
        state = State(
            leader=True,
            relations=[relation],
            config={"secret_token": "s3cr3t"},
            stored_states=[self._stored_leader_ip("10.0.0.1")],
        )

        result = context.run(context.on.relation_joined(relation), state)

        app_data = self._debarchive_app_data(result)
        assert app_data["hostname"] == "10.0.0.1"

        # The published secret-token-id resolves to a secret holding the token,
        # granted to the debarchive relation.
        secret_id = app_data["secret-token-id"]
        secret = result.get_secret(id=secret_id)
        assert secret.latest_content == {"secret-token": "s3cr3t"}

    def test_relation_changed_refreshes_hostname_and_secret(self):
        """The provider refreshes data when Juju fires relation-changed."""
        context = Context(LandscapeServerCharm)
        relation = Relation("debarchive")
        state = State(
            leader=True,
            relations=[relation],
            config={"secret_token": "s3cr3t"},
            stored_states=[self._stored_leader_ip("10.0.0.1")],
        )

        result = context.run(context.on.relation_changed(relation), state)

        app_data = self._debarchive_app_data(result)
        assert app_data["hostname"] == "10.0.0.1"
        secret = result.get_secret(id=app_data["secret-token-id"])
        assert secret.latest_content == {"secret-token": "s3cr3t"}

    def test_config_changed_republishes_updated_secret_token(self):
        """Config changes bump relation data when the shared secret changes."""
        context = Context(LandscapeServerCharm)
        secret = Secret(
            tracked_content={"secret-token": "old-s3cr3t"},
            owner="app",
        )
        relation = Relation(
            "debarchive",
            local_app_data={
                "hostname": "10.0.0.1",
                "secret-token-id": secret.id,
                "secret-token-revision": "1",
            },
        )
        state = State(
            leader=True,
            relations=[relation],
            secrets=[secret],
            config={
                "secret_token": "new-s3cr3t",
                "cookie_encryption_key": "cookie-key",
            },
            stored_states=[self._stored_leader_ip("10.0.0.1")],
        )

        result = context.run(context.on.config_changed(), state)

        app_data = self._debarchive_app_data(result)
        assert app_data["secret-token-id"] == secret.id
        assert app_data["secret-token-revision"] == "2"
        updated_secret = result.get_secret(id=secret.id)
        assert updated_secret.latest_content == {"secret-token": "new-s3cr3t"}

    def test_recreates_stale_secret_token_id(self):
        """A stale published secret-token-id does not fail the relation hook."""
        context = Context(LandscapeServerCharm)
        relation = Relation(
            "debarchive",
            local_app_data={"secret-token-id": "secret:doesnotexist"},
        )
        state = State(
            leader=True,
            relations=[relation],
            config={"secret_token": "s3cr3t"},
            stored_states=[self._stored_leader_ip("10.0.0.1")],
        )

        result = context.run(context.on.relation_joined(relation), state)

        app_data = self._debarchive_app_data(result)
        assert app_data["secret-token-id"] != "secret:doesnotexist"
        secret = result.get_secret(id=app_data["secret-token-id"])
        assert secret.latest_content == {"secret-token": "s3cr3t"}

    def test_configured_root_url_hostname_takes_precedence(self):
        """The hostname from a configured `root_url` is published instead of the
        leader IP."""
        context = Context(LandscapeServerCharm)
        relation = Relation("debarchive")
        state = State(
            leader=True,
            relations=[relation],
            config={
                "root_url": "https://landscape.example.com",
                "secret_token": "s3cr3t",
            },
            stored_states=[self._stored_leader_ip("10.0.0.1")],
        )

        result = context.run(context.on.relation_joined(relation), state)

        assert self._debarchive_app_data(result)["hostname"] == "landscape.example.com"

    def test_configured_root_url_publishes_without_leader_ip(self):
        """
        With `root_url` configured, the leader can publish relation data even
        before the leader IP is known.
        """
        context = Context(LandscapeServerCharm)
        relation = Relation("debarchive")
        state = State(
            leader=True,
            relations=[relation],
            config={
                "root_url": "https://landscape.example.com",
                "secret_token": "s3cr3t",
            },
        )

        result = context.run(context.on.relation_joined(relation), state)

        app_data = self._debarchive_app_data(result)
        assert app_data["hostname"] == "landscape.example.com"
        secret = result.get_secret(id=app_data["secret-token-id"])
        assert secret.latest_content == {"secret-token": "s3cr3t"}

    def test_non_leader_does_not_publish(self):
        """Non-leader units never write to the relation app databag."""
        context = Context(LandscapeServerCharm)
        relation = Relation("debarchive")
        state = State(
            leader=False,
            relations=[relation],
            config={
                "root_url": "https://landscape.example.com",
                "secret_token": "s3cr3t",
            },
            stored_states=[self._stored_leader_ip("10.0.0.1")],
        )

        result = context.run(context.on.relation_joined(relation), state)

        assert self._debarchive_app_data(result) == {}


class TestTaskHandlerRelation:
    """
    Tests for the bidirectional `task-handler` (landscape-task-handler) relation.

    landscape-server publishes the shared stores DB credentials to the
    task-handler charm and consumes the outbox client certificate bundle the
    task-handler sends back so that the local outbox snap can use it.
    """

    def _task_handler_app_data(self, state: State) -> dict:
        for relation in state.relations:
            if relation.endpoint == "task-handler":
                return dict(relation.local_app_data)
        raise ValueError("No task-handler relation found.")

    @patch("charm.read_service_conf")
    def test_publishes_stores_credentials(self, mock_read_conf):
        """The leader publishes the [stores] fields and a granted password secret."""
        mock_read_conf.return_value = {
            "stores": {
                "host": "10.0.0.7:5432",
                "user": "landscape",
                "password": "st0res-pw",
                "main": "landscape-standalone-main",
                "account_1": "landscape-standalone-account-1",
                "resource_1": "landscape-standalone-resource-1",
                "sslmode": "require",
            }
        }
        context = Context(LandscapeServerCharm)
        relation = Relation("task-handler")
        state = State(leader=True, relations=[relation])

        result = context.run(context.on.relation_joined(relation), state)

        app_data = self._task_handler_app_data(result)
        assert app_data["host"] == "10.0.0.7"
        assert app_data["port"] == "5432"
        assert app_data["user"] == "landscape"
        assert app_data["main"] == "landscape-standalone-main"
        assert app_data["account_1"] == "landscape-standalone-account-1"
        assert app_data["resource_1"] == "landscape-standalone-resource-1"
        assert app_data["sslmode"] == "require"
        secret = result.get_secret(id=app_data["secret-id"])
        assert secret.latest_content == {"password": "st0res-pw"}

    @patch("charm.read_service_conf")
    def test_non_leader_does_not_publish_stores(self, mock_read_conf):
        """Non-leader units never publish stores credentials."""
        mock_read_conf.return_value = {"stores": {"host": "10.0.0.7:5432"}}
        context = Context(LandscapeServerCharm)
        relation = Relation("task-handler")
        state = State(leader=False, relations=[relation])

        result = context.run(context.on.relation_joined(relation), state)

        assert self._task_handler_app_data(result) == {}

    @patch("charm.read_service_conf")
    def test_publishes_landscape_hostname_from_root_url(self, mock_read_conf):
        """The external Landscape hostname is shared, as on the debarchive relation."""
        mock_read_conf.return_value = {
            "stores": {"host": "10.0.0.7:5432", "password": "st0res-pw"}
        }
        context = Context(LandscapeServerCharm)
        relation = Relation("task-handler")
        state = State(
            leader=True,
            relations=[relation],
            config={"root_url": "https://landscape.example.com"},
        )

        result = context.run(context.on.relation_joined(relation), state)

        assert (
            self._task_handler_app_data(result)["hostname"] == "landscape.example.com"
        )

    @patch("charm.check_call")
    @patch("charm.snap.SnapCache")
    def test_consumes_certs_and_configures_outbox(
        self, mock_cache, mock_check_call, tmp_path
    ):
        """The unit writes the outbox client certs and points the snap at them."""
        outbox = Mock()
        outbox.get.return_value = {}
        mock_cache.return_value.__getitem__.return_value = outbox

        secret = Secret(
            tracked_content={
                "ca-cert": "CA-PEM",
                "client-cert": "CLIENT-PEM",
                "client-key": "CLIENT-KEY-PEM",
            },
        )
        relation = Relation(
            "task-handler",
            remote_app_name="landscape-task-handler",
            remote_app_data={
                "grpc-address": "10.0.0.7:50051",
                "certs-secret-id": secret.id,
            },
        )
        certs_dir = tmp_path / "grpc-certs"
        context = Context(LandscapeServerCharm)
        state = State(leader=False, relations=[relation], secrets=[secret])

        with patch("charm.OUTBOX_GRPC_CERTS_DIR", certs_dir):
            context.run(context.on.relation_changed(relation), state)

        assert (certs_dir / "ca.crt").read_text() == "CA-PEM"
        assert (certs_dir / "client.crt").read_text() == "CLIENT-PEM"
        assert (certs_dir / "client.key").read_text() == "CLIENT-KEY-PEM"

        set_arg = outbox.set.call_args[0][0]
        assert set_arg["landscape.task-handler.grpc-address"] == "10.0.0.7:50051"
        assert set_arg["landscape.task-handler.grpc-certs-dir"] == str(certs_dir)
        mock_check_call.assert_called_once_with(
            ["snap", "restart", LANDSCAPE_OUTBOX_SNAP]
        )

    @patch("charm.check_call")
    @patch("charm.snap.SnapCache")
    def test_cert_rotation_does_not_restart_outbox(
        self, mock_cache, mock_check_call, tmp_path
    ):
        """Re-writing certs with an unchanged address/dir must not restart outbox."""
        certs_dir = tmp_path / "grpc-certs"
        outbox = Mock()
        # Snap already configured with the same address and certs dir.
        outbox.get.return_value = {
            "landscape": {
                "task-handler": {
                    "grpc-address": "10.0.0.7:50051",
                    "grpc-certs-dir": str(certs_dir),
                }
            }
        }
        mock_cache.return_value.__getitem__.return_value = outbox

        secret = Secret(
            tracked_content={
                "ca-cert": "CA-PEM",
                "client-cert": "CLIENT-PEM-ROTATED",
                "client-key": "CLIENT-KEY-PEM-ROTATED",
            },
        )
        relation = Relation(
            "task-handler",
            remote_app_name="landscape-task-handler",
            remote_app_data={
                "grpc-address": "10.0.0.7:50051",
                "certs-secret-id": secret.id,
            },
        )
        context = Context(LandscapeServerCharm)
        state = State(leader=False, relations=[relation], secrets=[secret])

        with patch("charm.OUTBOX_GRPC_CERTS_DIR", certs_dir):
            context.run(context.on.relation_changed(relation), state)

        # Files are still (re)written for the rotation...
        assert (certs_dir / "client.crt").read_text() == "CLIENT-PEM-ROTATED"
        # ...but the snap is neither reconfigured nor restarted.
        outbox.set.assert_not_called()
        mock_check_call.assert_not_called()


class TestOnConfigChanged:
    """
    Tests for `on.config_changed` hooks.
    """

    def test_root_url(self, capture_service_conf, replicas_network_state):
        """
        If the `root_url` is provided, update the global and api sections.
        """
        root_url = "https://landscape.example.com"
        context = Context(LandscapeServerCharm)
        state = State(
            **replicas_network_state,
            config={"root_url": root_url},
        )
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()

        assert config["global"]["root-url"] == root_url
        assert config["api"]["root-url"] == root_url

    def test_worker_counts(self, capture_service_conf):
        """
        If the `worker_counts` are provided, update the landscape, api, message-server,
        and pingserver sections.
        """
        workers = 10
        context = Context(LandscapeServerCharm)
        state = State(config={"worker_counts": workers})
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()

        assert config["landscape"]["workers"] == str(workers)
        assert config["api"]["workers"] == str(workers)
        assert config["message-server"]["workers"] == str(workers)
        assert config["pingserver"]["workers"] == str(workers)

    def test_additional_service_config_overrides_worker_counts(
        self,
        capture_service_conf,
    ):
        """
        If `additional_service_config` specifies worker counts, it takes priority
        over the `worker_counts` config setting.
        """
        additional_config = """
[landscape]
workers = 5

[api]
workers = 7

[message-server]
workers = 3

[pingserver]
workers = 4
"""
        context = Context(LandscapeServerCharm)
        state = State(
            config={"worker_counts": 10, "additional_service_config": additional_config}
        )
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()

        assert config["landscape"]["workers"] == "5"
        assert config["api"]["workers"] == "7"
        assert config["message-server"]["workers"] == "3"
        assert config["pingserver"]["workers"] == "4"

    def test_additional_service_config_overrides_base_ports(self, capture_service_conf):
        """
        `additional_service_config` takes priority over all base_port config options.
        """
        additional_config = """
[landscape]
base_port = 1111

[api]
base_port = 2222

[message-server]
base_port = 3333

[pingserver]
base_port = 4444

[hostagent_server]
base_port = 6666

[ubuntu_installer_attach]
base_port = 7777
"""
        context = Context(LandscapeServerCharm)
        state = State(
            config={
                "appserver_base_port": 8080,
                "api_base_port": 9080,
                "message_server_base_port": 8090,
                "pingserver_base_port": 8070,
                "hostagent_server_base_port": 50052,
                "ubuntu_installer_attach_base_port": 53354,
                "additional_service_config": additional_config,
            }
        )
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()

        assert config["landscape"]["base_port"] == "1111"
        assert config["api"]["base_port"] == "2222"
        assert config["message-server"]["base_port"] == "3333"
        assert config["pingserver"]["base_port"] == "4444"
        assert config["hostagent_server"]["base_port"] == "6666"
        assert config["ubuntu_installer_attach"]["base_port"] == "7777"

    def test_grpc_base_ports_use_server_section_names(self, capture_service_conf):
        """
        gRPC base ports are written to the sections Landscape Server reads.
        """
        context = Context(LandscapeServerCharm)
        state = State(
            config={
                "hostagent_server_base_port": 50099,
                "ubuntu_installer_attach_base_port": 53399,
            }
        )
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()

        assert config["hostagent_server"]["base_port"] == "50099"
        assert config["ubuntu_installer_attach"]["base_port"] == "53399"
        assert not config.has_section("hostagent-message-server")
        assert not config.has_section("ubuntu-installer-attach")

    def test_additional_service_config_overrides_root_url(self, capture_service_conf):
        """
        `additional_service_config` takes priority over the `root_url` config option.
        """
        additional_config = """
[global]
root-url = https://overridden.example.com

[api]
root-url = https://overridden.example.com
"""
        context = Context(LandscapeServerCharm)
        state = State(
            config={
                "root_url": "https://original.example.com",
                "additional_service_config": additional_config,
            }
        )
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()

        assert config["global"]["root-url"] == "https://overridden.example.com"
        assert config["api"]["root-url"] == "https://overridden.example.com"

    # actual, expected
    AUTHENTICATION_WRITE_CASES = [
        pytest.param(
            {
                "oidc_issuer": "https://oidc.example.com",
                "oidc_client_id": "client-id",
                "oidc_client_secret": "client-secret",
                "oidc_logout_url": "https://oidc.example.com/logout",
            },
            {
                "oidc-issuer": "https://oidc.example.com",
                "oidc-client-id": "client-id",
                "oidc-client-secret": "client-secret",
                "oidc-logout-url": "https://oidc.example.com/logout",
            },
            id="oidc",
        ),
        pytest.param(
            {
                "openid_provider_url": "https://openid.example.com",
                "openid_logout_url": "https://openid.example.com/logout",
            },
            {
                "openid-provider-url": "https://openid.example.com",
                "openid-logout-url": "https://openid.example.com/logout",
            },
            id="openid",
        ),
    ]

    # existing, config, expected
    AUTHENTICATION_CLEAR_CASES = [
        pytest.param(
            (
                "[landscape]\n"
                "oidc-issuer = https://oidc.example.com\n"
                "oidc-client-id = client-id\n"
                "oidc-client-secret = client-secret\n"
            ),
            None,
            {
                "oidc-issuer": "",
                "oidc-client-id": "",
                "oidc-client-secret": "",
                "oidc-logout-url": "",
            },
            id="oidc-reset",
        ),
        pytest.param(
            (
                "[landscape]\n"
                "openid-provider-url = https://openid.example.com\n"
                "openid-logout-url = https://openid.example.com/logout\n"
            ),
            None,
            {
                "openid-provider-url": "",
                "openid-logout-url": "",
            },
            id="openid-reset",
        ),
        pytest.param(
            (
                "[landscape]\n"
                "openid-provider-url = https://openid.example.com\n"
                "openid-logout-url = https://openid.example.com/logout\n"
            ),
            {
                "oidc_issuer": "https://oidc.example.com",
                "oidc_client_id": "client-id",
                "oidc_client_secret": "client-secret",
            },
            {
                "openid-provider-url": "",
                "openid-logout-url": "",
            },
            id="switch-to-oidc",
        ),
    ]

    @pytest.mark.parametrize("config, expected", AUTHENTICATION_WRITE_CASES)
    def test_authentication_config_written(
        self, capture_service_conf, config, expected
    ):
        """
        Configured OpenID and OIDC options are written to the landscape section.
        """
        context = Context(LandscapeServerCharm)
        context.run(context.on.config_changed(), State(config=config))

        service_conf = capture_service_conf.get_config()

        for key, value in expected.items():
            assert service_conf["landscape"][key] == value

    @pytest.mark.parametrize("existing, config, expected", AUTHENTICATION_CLEAR_CASES)
    def test_authentication_config_cleared(
        self, capture_service_conf, existing, config, expected
    ):
        """
        Unset OpenID and OIDC settings are blanked so the server's service.conf
        migration removes them. Switching modes clears the previous mode.
        """
        capture_service_conf.tempfile.write_text(existing)

        context = Context(LandscapeServerCharm)
        context.run(context.on.config_changed(), State(config=config or {}))

        service_conf = capture_service_conf.get_config()

        for key, value in expected.items():
            assert service_conf["landscape"][key] == value

    def test_additional_service_config_overrides_authentication_config(
        self, capture_service_conf
    ):
        """
        `additional_service_config` takes priority over the OIDC config options.
        """
        additional_config = """
[landscape]
oidc-issuer = https://overridden.example.com
"""
        context = Context(LandscapeServerCharm)
        state = State(
            config={
                "oidc_issuer": "https://oidc.example.com",
                "oidc_client_id": "client-id",
                "oidc_client_secret": "client-secret",
                "additional_service_config": additional_config,
            }
        )
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()

        assert config["landscape"]["oidc-issuer"] == "https://overridden.example.com"

    def test_demo_data_enabled_is_forwarded_to_schema_migration(
        self,
        replicas_network_state,
    ):
        """
        If `demo_data` is enabled and db config is present, pass it through to
        schema migration.
        """
        ctx = Context(LandscapeServerCharm)
        state = State(
            **replicas_network_state,
            config={
                "db_schema_user": "landscape",
                "demo_data": True,
            },
        )

        with (
            patch("charm.update_db_conf"),
            patch.object(
                LandscapeServerCharm,
                "_migrate_schema_bootstrap",
                return_value=True,
            ) as migrate_schema_bootstrap,
        ):
            ctx.run(ctx.on.config_changed(), state)

        migrate_schema_bootstrap.assert_called_once_with(demo_data=True)

    def test_demo_data_not_forced_when_disabled(
        self,
        replicas_network_state,
    ):
        """
        If `demo_data` is disabled, schema migration must keep demo data off.
        """
        ctx = Context(LandscapeServerCharm)
        state = State(
            **replicas_network_state,
            config={
                "db_schema_user": "landscape",
                "demo_data": False,
            },
        )

        with (
            patch("charm.update_db_conf"),
            patch.object(
                LandscapeServerCharm,
                "_migrate_schema_bootstrap",
                return_value=True,
            ) as migrate_schema_bootstrap,
        ):
            ctx.run(ctx.on.config_changed(), state)

        migrate_schema_bootstrap.assert_called_once_with(demo_data=False)

    def test_demo_data_standalone_updates_wsl_distributions(
        self,
        replicas_network_state,
    ):
        """
        Standalone demo data bootstrap also refreshes stock WSL distributions.
        """
        ctx = Context(LandscapeServerCharm)
        state = State(
            **replicas_network_state,
            config={
                "db_schema_user": "landscape",
                "demo_data": True,
                "deployment_mode": "standalone",
            },
        )

        with (
            patch("charm.update_db_conf"),
            patch.object(
                LandscapeServerCharm,
                "_migrate_schema_bootstrap",
                return_value=True,
            ),
            patch.object(
                LandscapeServerCharm,
                "_update_wsl_distributions",
                return_value=True,
            ) as update_wsl_distributions,
        ):
            ctx.run(ctx.on.config_changed(), state)

        update_wsl_distributions.assert_called_once_with()

    def test_hostagent_services_default(
        self,
        replicas_network_state,
    ):
        ctx = Context(LandscapeServerCharm)
        state = State(**replicas_network_state)
        with ctx(ctx.on.config_changed(), state) as mgr:
            charm = mgr.charm

        assert hasattr(charm, "hostagent_messenger_haproxy_route")
        assert hasattr(charm, "ubuntu_installer_attach_haproxy_route")

    def test_hostagent_services_when_disabled(self, replicas_network_state):
        ctx = Context(LandscapeServerCharm)
        state = State(
            **replicas_network_state, config={"enable_hostagent_messenger": False}
        )

        with ctx(ctx.on.config_changed(), state) as mgr:
            charm = mgr.charm

        assert hasattr(charm, "hostagent_messenger_haproxy_route")

    def test_hostagent_services_when_enabled(
        self,
        replicas_network_state,
    ):
        ctx = Context(LandscapeServerCharm)
        state = State(
            **replicas_network_state, config={"enable_hostagent_messenger": True}
        )

        with ctx(ctx.on.config_changed(), state) as mgr:
            charm = mgr.charm

        assert hasattr(charm, "hostagent_messenger_haproxy_route")

    def test_deployment_mode_override_called(
        self,
        monkeypatch,
    ):
        calls = []
        monkeypatch.setattr(
            "charm.write_deployment_mode_systemd_override",
            lambda mode: calls.append(mode),
        )
        monkeypatch.setattr("charm.configure_for_deployment_mode", lambda mode: None)
        ctx = Context(LandscapeServerCharm)
        state = State(config={"deployment_mode": "prod"})
        ctx.run(ctx.on.config_changed(), state)
        assert calls == ["prod"]

    def test_analytics_id_override_called(
        self,
        monkeypatch,
    ):
        calls = []
        monkeypatch.setattr(
            "charm.write_analytics_id_systemd_override",
            lambda analytics_id: calls.append(analytics_id),
        )
        ctx = Context(LandscapeServerCharm)
        state = State(config={"analytics_id": "UA-1018242-13"})
        ctx.run(ctx.on.config_changed(), state)
        assert calls == ["UA-1018242-13"]

    def test_hostagent_services_disable_closes_port(
        self,
        replicas_network_state,
    ):
        ctx = Context(LandscapeServerCharm)
        initial_state = State(
            **replicas_network_state,
            config={"enable_hostagent_messenger": True},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_hostagent_messenger": False},
                )
            ],
        )
        expected_port = TCPPort(port=50052, protocol="tcp")

        state_in = ctx.run(ctx.on.config_changed(), initial_state)

        assert expected_port in state_in.opened_ports

        state_in.config.update({"enable_hostagent_messenger": False})

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert expected_port not in state_out.opened_ports

    def test_hostagent_services_enable_opens_port(
        self,
        replicas_network_state,
    ):
        ctx = Context(LandscapeServerCharm)
        initial_state = State(
            **replicas_network_state,
            config={"enable_hostagent_messenger": False},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_hostagent_messenger": True},
                )
            ],
        )
        expected_port = TCPPort(port=50052, protocol="tcp")

        state_in = ctx.run(ctx.on.config_changed(), initial_state)

        assert expected_port not in state_in.opened_ports

        state_in.config.update({"enable_hostagent_messenger": True})

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert expected_port in state_out.opened_ports

    def test_ports_open(self):
        ctx = Context(LandscapeServerCharm)
        relation = PeerRelation("replicas", peers_data={})

        # default config, non-leader unit
        state_in = State(relations=[relation], config={}, leader=False)
        expected_ports = {
            TCPPort(port=8070, protocol="tcp"),
            TCPPort(port=8071, protocol="tcp"),
            TCPPort(port=8080, protocol="tcp"),
            TCPPort(port=8081, protocol="tcp"),
            TCPPort(port=8090, protocol="tcp"),
            TCPPort(port=8091, protocol="tcp"),
            TCPPort(port=9080, protocol="tcp"),
            TCPPort(port=9081, protocol="tcp"),
        }

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert state_out.opened_ports == expected_ports

        # default config, leader unit
        state_in = State(relations=[relation], config={}, leader=True)
        expected_ports = {
            TCPPort(port=8070, protocol="tcp"),
            TCPPort(port=8071, protocol="tcp"),
            TCPPort(port=8080, protocol="tcp"),
            TCPPort(port=8081, protocol="tcp"),
            TCPPort(port=8090, protocol="tcp"),
            TCPPort(port=8091, protocol="tcp"),
            TCPPort(port=9080, protocol="tcp"),
            TCPPort(port=9081, protocol="tcp"),
        }

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert state_out.opened_ports == expected_ports

    def test_worker_count_affects_ports(self):
        ctx = Context(LandscapeServerCharm)

        relation = PeerRelation("replicas", peers_data={})
        state_in = State(
            relations=[relation], config={"worker_counts": 3}, leader=False
        )
        expected_ports = {
            TCPPort(port=8070, protocol="tcp"),
            TCPPort(port=8071, protocol="tcp"),
            TCPPort(port=8072, protocol="tcp"),
            TCPPort(port=8080, protocol="tcp"),
            TCPPort(port=8081, protocol="tcp"),
            TCPPort(port=8082, protocol="tcp"),
            TCPPort(port=8090, protocol="tcp"),
            TCPPort(port=8091, protocol="tcp"),
            TCPPort(port=8092, protocol="tcp"),
            TCPPort(port=9080, protocol="tcp"),
            TCPPort(port=9081, protocol="tcp"),
            TCPPort(port=9082, protocol="tcp"),
        }

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert state_out.opened_ports == expected_ports

    def test_outbox_snap_ensure_called(self, snap_fixture):
        """Config-changed calls snap.ensure for landscape-outbox."""
        ctx = Context(LandscapeServerCharm)
        state = State(config={"outbox_snap_channel": "latest/edge"})
        ctx.run(ctx.on.config_changed(), state)

        snap_fixture.ensure.assert_called_once_with(
            LANDSCAPE_OUTBOX_SNAP,
            "latest",
            channel="latest/edge",
        )

    def test_outbox_snap_ensure_default_channel(self, snap_fixture):
        """Config-changed uses the default channel when not overridden."""
        ctx = Context(LandscapeServerCharm)
        state = State()
        ctx.run(ctx.on.config_changed(), state)

        snap_fixture.ensure.assert_called_once_with(
            LANDSCAPE_OUTBOX_SNAP,
            "latest",
            channel=DEFAULT_OUTBOX_SNAP_CHANNEL,
        )

    def test_outbox_snap_ensure_failure_sets_maintenance(self, snap_fixture):
        """If snap.ensure fails, the unit enters maintenance status."""
        snap_fixture.ensure.side_effect = SnapError("refresh failed")

        ctx = Context(LandscapeServerCharm)
        state = State()
        state_out = ctx.run(ctx.on.config_changed(), state)

        assert isinstance(state_out.unit_status, MaintenanceStatus)

    def test_invalid_license_file_blocks(self, snap_fixture):
        """An invalid b64 `license_file` blocks the unit, not errors the hook."""
        ctx = Context(LandscapeServerCharm)
        state = State(config={"license_file": "bGlj!!!ZW5zZQ=="})

        state_out = ctx.run(ctx.on.config_changed(), state)

        assert isinstance(state_out.unit_status, BlockedStatus)
        assert (
            "Unable to read b64-encoded license file" in state_out.unit_status.message
        )


class TestOnConfigChangedEnableUbuntuInstallerAttach:
    """
    Tests for `on.config_changed` events that relate to the
    `enable_ubuntu_installer_attach` configuration option.
    """

    def test_enable(
        self,
        apt_fixture,
        replicas_network_state,
    ):
        """
        If the `enable_ubuntu_installer_attach` parameter moves from `False` to `True`,
        then install the service.
        """
        add_package_mock, _ = apt_fixture
        ctx = Context(LandscapeServerCharm)
        state_in = State(
            **replicas_network_state,
            config={"enable_ubuntu_installer_attach": True},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_ubuntu_installer_attach": False},
                )
            ],
        )

        ctx.run(ctx.on.config_changed(), state_in)

        add_package_mock.assert_called_once_with(
            LANDSCAPE_UBUNTU_INSTALLER_ATTACH, update_cache=True
        )

    def test_disable(self, apt_fixture, replicas_network_state):
        """
        If the `enable_ubuntu_installer_attach` parameter moves from `True` to `False`,
        then uninstall the service.
        """
        _, remove_package_mock = apt_fixture
        ctx = Context(LandscapeServerCharm)
        state_in = State(
            **replicas_network_state,
            config={"enable_ubuntu_installer_attach": False},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_ubuntu_installer_attach": True},
                )
            ],
        )

        ctx.run(ctx.on.config_changed(), state_in)

        remove_package_mock.assert_called_once_with(LANDSCAPE_UBUNTU_INSTALLER_ATTACH)

    def test_enable_opens_port(
        self,
        apt_fixture,
        replicas_network_state,
    ):
        ctx = Context(LandscapeServerCharm)
        initial_state = State(
            **replicas_network_state,
            config={"enable_ubuntu_installer_attach": False},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_ubuntu_installer_attach": True},
                )
            ],
        )
        expected_port = TCPPort(port=53354, protocol="tcp")

        state_in = ctx.run(ctx.on.config_changed(), initial_state)

        assert expected_port not in state_in.opened_ports

        state_in.config.update({"enable_ubuntu_installer_attach": True})

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert expected_port in state_out.opened_ports

    def test_disable_closes_port(
        self,
        apt_fixture,
        replicas_network_state,
    ):
        ctx = Context(LandscapeServerCharm)
        initial_state = State(
            **replicas_network_state,
            config={"enable_ubuntu_installer_attach": True},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_ubuntu_installer_attach": False},
                )
            ],
        )
        expected_port = TCPPort(port=53354, protocol="tcp")

        state_in = ctx.run(ctx.on.config_changed(), initial_state)

        assert expected_port in state_in.opened_ports

        state_in.config.update({"enable_ubuntu_installer_attach": False})

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert expected_port not in state_out.opened_ports

    def test_idempotent_enable(
        self,
        apt_fixture,
        replicas_network_state,
    ):
        """
        If the `enable_ubuntu_installer_attach` parameter was already set to `True`,
        then do nothing. Do not attempt to install the package again.
        """
        add_package_mock, _ = apt_fixture
        ctx = Context(LandscapeServerCharm)
        state_in = State(
            **replicas_network_state,
            config={"enable_ubuntu_installer_attach": True},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_ubuntu_installer_attach": True},
                )
            ],
        )

        for _ in range(3):
            with ctx(ctx.on.config_changed(), state_in) as mgr:
                state_out = mgr.charm.model._backend._state

            add_package_mock.assert_not_called()

            state_in = state_out

    def test_idempotent_disable(
        self,
        apt_fixture,
        replicas_network_state,
    ):
        """
        If the `enable_ubuntu_installer_attach` parameter was already set to `False`,
        then do nothing. Do not attempt to remove the package again.
        """
        _, remove_package_mock = apt_fixture
        ctx = Context(LandscapeServerCharm)
        state_in = State(
            **replicas_network_state,
            config={"enable_ubuntu_installer_attach": False},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_ubuntu_installer_attach": False},
                )
            ],
        )

        for _ in range(3):
            with ctx(ctx.on.config_changed(), state_in) as mgr:
                state_out = mgr.charm.model._backend._state

            remove_package_mock.assert_not_called()

            state_in = state_out

    def test_failed_to_enable(self, apt_fixture, replicas_network_state):
        """
        If the `enable_ubuntu_installer_attach` is set to `True` but the service
        cannot be installed, then the unit enters `MaintenanceStatus`. Do not store
        `enable_ubuntu_installer_attach=True` to ensure the operation can be retried.
        """
        add_package_mock, _ = apt_fixture
        ctx = Context(LandscapeServerCharm)
        state_in = State(
            **replicas_network_state,
            config={"enable_ubuntu_installer_attach": True},
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"enable_ubuntu_installer_attach": False},
                )
            ],
        )

        add_package_mock.side_effect = PackageError

        state_out = ctx.run(ctx.on.config_changed(), state_in)
        assert isinstance(state_out.unit_status, MaintenanceStatus)
        assert (
            "Failed to enable `landscape-ubuntu-installer-attach`"
            in state_out.unit_status.message
        )

        enabled = state_out.get_stored_state(
            "_stored", owner_path="LandscapeServerCharm"
        ).content.get("enable_ubuntu_installer_attach")
        assert not enabled


class TestGetSecretToken:
    """
    Tests for `on.config_changed` hooks that affect the `secret-token` configuration.
    """

    def test_provided_in_config(self, capture_service_conf):
        """
        If the `secret_token` is provided in the configuration for this unit,
        return it.
        """
        secret_token = "testsecretokenlotsofentropy"
        context = Context(LandscapeServerCharm)
        state = State(config={"secret_token": secret_token})
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()
        assert config["landscape"]["secret-token"] == secret_token

    def test_provided_in_replica(self, capture_service_conf):
        """
        If the `secret_token` is not provided in the configuration for this unit and
        there is a replica, return the secret token from it.
        """
        secret_token = "testsecretokenlotsofentropy"
        relation = PeerRelation(
            "replicas", local_app_data={"secret-token": secret_token}
        )
        state = State(relations=[relation])
        context = Context(LandscapeServerCharm)

        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()
        assert config["landscape"]["secret-token"] == secret_token

    def test_prefer_local_config(self, capture_service_conf):
        """
        If the `secret_token` is provided in a replica but also locally, prefer the
        local version and return it.
        """
        local_secret_token = "testsecretokenlotsofentropy"
        peer_secret_token = "thesecrettokenfromthepeerrelation"
        relation = PeerRelation(
            "replicas", peers_data={1: {"secret-token": peer_secret_token}}
        )
        state = State(relations=[relation], config={"secret_token": local_secret_token})
        context = Context(LandscapeServerCharm)

        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()
        assert config["landscape"]["secret-token"] == local_secret_token

    def test_leader_generates_if_not_provided(self, capture_service_conf):
        """
        If the `secret_token` is not provided locally nor in a replica and we are the
        leader unit, generate a new token and put it into the peer app relation databag.
        """
        relation = PeerRelation("replicas", peers_data={})
        state_in = State(relations=[relation], config={}, leader=True)
        context = Context(LandscapeServerCharm)

        before_config = capture_service_conf.get_config()
        assert "landscape" not in before_config.sections()

        with patch("charm.generate_secret_token") as mock_token:
            token = "mytestsecrettoken"
            mock_token.return_value = token
            state_out = context.run(context.on.config_changed(), state_in)
        app_data = state_out.get_relation(relation.id).local_app_data
        assert app_data.get("secret-token") == token

        after_config = capture_service_conf.get_config()
        assert after_config["landscape"].get("secret-token") == token

    def test_follower_waits_if_not_provided(self, capture_service_conf):
        """
        If the `secret_token` is not provided locally nor in a replica and we
        are not the leader unit, do nothing. We wait for the leader to generate
        a token.
        """
        relation = PeerRelation("replicas", peers_data={})
        state = State(relations=[relation], config={}, leader=False)
        context = Context(LandscapeServerCharm)

        before_config = capture_service_conf.get_config()
        assert "landscape" not in before_config.sections()

        context.run(context.on.config_changed(), state)

        after_config = capture_service_conf.get_config()
        assert after_config["landscape"].get("secret-token", None) is None


class TestGetCookieEncryptionKey:
    """
    Tests for `on.config_changed` hooks that affect the `cookie-encryption-key`
    configuration.
    """

    def test_provided_in_config(self, capture_service_conf):
        """
        If the `cookie_encryption_key` is provided in the configuration for this unit,
        return it.
        """
        cookie_encryption_key = "testcookieencryptionkeylotsofentropy"
        context = Context(LandscapeServerCharm)
        state = State(config={"cookie_encryption_key": cookie_encryption_key})
        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()
        assert config["api"]["cookie-encryption-key"] == cookie_encryption_key

    def test_provided_in_replica(self, capture_service_conf):
        """
        If the `cookie_encryption_key` is not provided in the configuration
        for this unit and there is a replica, return the encryption key from
        it.
        """
        cookie_encryption_key = "testcookieencryptionkeylotsofentropy"
        relation = PeerRelation(
            "replicas", local_app_data={"cookie-encryption-key": cookie_encryption_key}
        )
        state = State(relations=[relation])
        context = Context(LandscapeServerCharm)

        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()
        assert config["api"]["cookie-encryption-key"] == cookie_encryption_key

    def test_prefer_local_config(self, capture_service_conf):
        """
        If the `cookie_encryption_key` is provided in a replica but also
        locally, prefer the local version and return it.
        """
        local_cookie_encryption_key = "testcookieencryptionkeylotsofentropy"
        peer_cookie_encryption_key = "thecookieencryptionkeyfromthepeerrelation"
        relation = PeerRelation(
            "replicas",
            peers_data={1: {"cookie-encryption-key": peer_cookie_encryption_key}},
        )
        state = State(
            relations=[relation],
            config={"cookie_encryption_key": local_cookie_encryption_key},
        )
        context = Context(LandscapeServerCharm)

        context.run(context.on.config_changed(), state)

        config = capture_service_conf.get_config()
        assert config["api"]["cookie-encryption-key"] == local_cookie_encryption_key

    def test_leader_generates_if_not_provided(self, capture_service_conf):
        """
        If the `cookie_encryption_key` is not provided locally nor in a replica
        and we are the leader unit, generate a new cookie encryption key and
        put it into the peer app relation databag.
        """
        relation = PeerRelation("replicas", peers_data={})
        state_in = State(relations=[relation], config={}, leader=True)
        context = Context(LandscapeServerCharm)

        before_config = capture_service_conf.get_config()
        assert "api" not in before_config.sections()

        with patch(
            "charm.generate_cookie_encryption_key"
        ) as mock_cookie_encryption_key:
            cookie_encryption_key = "mytestcookieencryptionkey"
            mock_cookie_encryption_key.return_value = cookie_encryption_key
            state_out = context.run(context.on.config_changed(), state_in)

        app_data = state_out.get_relation(relation.id).local_app_data
        assert app_data.get("cookie-encryption-key") == cookie_encryption_key

        after_config = capture_service_conf.get_config()
        assert after_config["api"].get("cookie-encryption-key") == cookie_encryption_key

    def test_follower_waits_if_not_provided(self, capture_service_conf):
        """
        If the `cookie_encryption_key` is not provided locally nor in a replica
        and we are not the leader unit, do nothing. We wait for the leader to
        generate a cookie encryption key.
        """
        relation = PeerRelation("replicas", peers_data={})
        state = State(relations=[relation], config={}, leader=False)
        context = Context(LandscapeServerCharm)

        before_config = capture_service_conf.get_config()
        assert "api" not in before_config.sections()

        context.run(context.on.config_changed(), state)

        after_config = capture_service_conf.get_config()
        assert after_config["api"].get("cookie-encryption-key", None) is None


class TestCharm(unittest.TestCase):
    def setUp(self):
        self.harness = Harness(LandscapeServerCharm)
        self.addCleanup(self.harness.cleanup)

        self.tempdir = TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)

        pwd_mock = patch("charm.user_exists").start()
        pwd_mock.return_value = Mock(spec_set=struct_passwd, pw_uid=1000)
        grp_mock = patch("charm.group_exists").start()
        grp_mock.return_value = Mock(spec_set=struct_group, gr_gid=1000)

        patch("charm.service_pause").start()
        patch("charm.service_reload").start()
        patch("charm.service_resume").start()
        patch("charm.service_running").start()
        patch("charm.service_running").start()
        self.harness.model.get_binding = Mock(
            return_value=Mock(bind_address="192.0.2.0")
        )

        self.log_error_mock = patch("charm.logger.error").start()
        self.log_info_mock = patch("charm.logger.info").start()

        self.addCleanup(patch.stopall)

        self.harness.begin()

    def test_init(self):
        self.assertEqual(
            self.harness.charm._stored.ready,
            {
                "inbound-amqp": False,
                "outbound-amqp": False,
                "db": False,
            },
        )

    def test_install(self):
        harness = Harness(LandscapeServerCharm)
        relation_id = harness.add_relation("replicas", "landscape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )

        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            apt=DEFAULT,
            snap=DEFAULT,
            prepend_default_settings=DEFAULT,
            update_service_conf=DEFAULT,
        )
        ppa = harness.model.config.get("landscape_ppa")

        with (
            patches as mocks,
        ):
            harness.begin_with_initial_hooks()

        mocks["check_call"].assert_any_call(
            ["add-apt-repository", "-y", ppa],
            env=ANY,
        )
        mocks["check_call"].assert_any_call(["apt-mark", "hold", "landscape-server"])
        mocks["apt"].add_package.assert_called_once_with(
            ["landscape-server", "landscape-hashids"],
            update_cache=True,
        )
        mocks["snap"].add.assert_called_once_with(
            LANDSCAPE_OUTBOX_SNAP,
            channel=DEFAULT_OUTBOX_SNAP_CHANNEL,
        )
        status = harness.charm.unit.status
        self.assertIsInstance(status, WaitingStatus)
        self.assertEqual(
            status.message,
            ("Waiting on relations: db, inbound-amqp, outbound-amqp"),
        )

    def test_install_package_not_found_error(self):
        harness = Harness(LandscapeServerCharm)
        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            apt=DEFAULT,
            update_service_conf=DEFAULT,
        )

        relation_id = harness.add_relation("replicas", "landscape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )

        with patches as mocks:
            mocks["apt"].add_package.side_effect = PackageNotFoundError
            self.assertRaises(PackageNotFoundError, harness.begin_with_initial_hooks)

    def test_install_package_error(self):
        harness = Harness(LandscapeServerCharm)
        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            apt=DEFAULT,
            update_service_conf=DEFAULT,
        )

        relation_id = harness.add_relation("replicas", "landscape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )

        with patches as mocks:
            mocks["apt"].add_package.side_effect = PackageError("ouch")
            self.assertRaises(PackageError, harness.begin_with_initial_hooks)

    @unittest.skipIf(IS_CI, "Fails in CI for unknown reason. TODO FIXME.")
    def test_install_called_process_error(self):
        harness = Harness(LandscapeServerCharm)
        relation_id = harness.add_relation("replicas", "landcape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )

        with (
            patch("charm.check_call") as mock,
            patch("charm.update_service_conf"),
            patch("charm.apt"),
        ):
            mock.side_effect = CalledProcessError(127, Mock())
            self.assertRaises(CalledProcessError, harness.begin_with_initial_hooks)

    @patch("charm.get_modified_env_vars", return_value={"PATH": "/usr/bin"})
    def test_migrate_schema_bootstrap_owner_role_flag(self, get_env):
        with (
            patch("charm.check_call") as check_call_mock,
            patch.object(self.harness.charm, "_bootstrap_account"),
            patch.object(self.harness.charm, "_set_autoregistration"),
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=True
            ),
        ):
            result = self.harness.charm._migrate_schema_bootstrap("charmed_dba")

        check_call_mock.assert_called_once_with(
            [SCHEMA_SCRIPT, "--bootstrap", "--db-owner-role", "charmed_dba"],
            env={"PATH": "/usr/bin"},
        )
        self.assertTrue(result)

    @patch("charm.get_modified_env_vars", return_value={"PATH": "/usr/bin"})
    def test_migrate_schema_bootstrap_demo_data_flags(self, get_env):
        with (
            patch("charm.check_call") as check_call_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            result = self.harness.charm._migrate_schema_bootstrap(demo_data=True)

        check_call_mock.assert_called_once_with(
            [
                SCHEMA_SCRIPT,
                "--bootstrap",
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
                "--with-account-password",
                "foo",
            ],
            env={"PATH": "/usr/bin"},
        )
        self.assertTrue(result)

    @patch("charm.get_modified_env_vars", return_value={"PATH": "/usr/bin"})
    def test_migrate_schema_bootstrap_standalone_includes_root_url_and_system_email(
        self, get_env
    ):
        root_url = "https://landscape.local/"
        system_email = "landscape-devel@lists.canonical.com"
        self.harness.update_config(
            {
                "deployment_mode": "standalone",
                "root_url": root_url,
                "system_email": system_email,
            }
        )

        with (
            patch("charm.check_call") as check_call_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            result = self.harness.charm._migrate_schema_bootstrap(demo_data=True)

        called_args = check_call_mock.call_args.args[0]
        assert "--with-root-url" in called_args
        assert "--with-system-email" in called_args
        assert root_url in called_args
        assert system_email in called_args
        self.assertTrue(result)

    @patch("charm.get_modified_env_vars", return_value={"PATH": "/usr/bin"})
    def test_migrate_schema_bootstrap_demo_data_flags_saas(self, get_env):
        self.harness.charm.charm_config.deployment_mode = "prod"

        with (
            patch("charm.check_call") as check_call_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            result = self.harness.charm._migrate_schema_bootstrap(demo_data=True)

        called_args = check_call_mock.call_args.args[0]
        assert "--with-hardware" in called_args
        assert "--with-account-password" in called_args
        self.assertEqual(
            check_call_mock.call_args.kwargs["env"],
            {"PATH": "/usr/bin"},
        )
        self.assertTrue(result)

    @patch("charm.get_modified_env_vars", return_value={"PATH": "/usr/bin"})
    def test_migrate_schema_bootstrap_override_args(self, get_env):
        self.harness.update_config(
            {
                "bootstrap_schema_override_args": (
                    "--with-openstack,--with-extra-computers,10"
                )
            }
        )

        with (
            patch("charm.check_call") as check_call_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            result = self.harness.charm._migrate_schema_bootstrap()

        check_call_mock.assert_called_once_with(
            [
                SCHEMA_SCRIPT,
                "--bootstrap",
                "--with-openstack",
                "--with-extra-computers",
                "10",
            ],
            env={"PATH": "/usr/bin"},
        )
        self.assertTrue(result)

    @patch("charm.get_modified_env_vars", return_value={"PATH": "/usr/bin"})
    def test_migrate_schema_bootstrap_uses_registration_key_for_account_password(
        self, get_env
    ):
        registration_key = "super-secret-registration-key"
        self.harness.update_config({"registration_key": registration_key})

        with (
            patch("charm.check_call") as check_call_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            result = self.harness.charm._migrate_schema_bootstrap(demo_data=True)

        called_args = check_call_mock.call_args.args[0]
        password_idx = called_args.index("--with-account-password") + 1
        assert called_args[password_idx] == registration_key
        self.assertTrue(result)

    @patch.dict(
        os.environ,
        {
            "JUJU_CHARM_HTTP_PROXY": "http://proxy.test:3128",
            "JUJU_CHARM_HTTPS_PROXY": "http://proxy-https.test:3128",
        },
    )
    def test_install_add_apt_repository_with_proxy(self):
        harness = Harness(LandscapeServerCharm)
        relation_id = harness.add_relation("replicas", "landscape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )
        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            apt=DEFAULT,
            update_service_conf=DEFAULT,
            prepend_default_settings=DEFAULT,
        )
        ppa = harness.model.config.get("landscape_ppa")

        with (
            patches as mocks,
            patch(
                "charm.os.environ",
                {
                    "JUJU_CHARM_HTTP_PROXY": "http://proxy.test:3128",
                    "JUJU_CHARM_HTTPS_PROXY": "http://proxy-https.test:3128",
                },
            ),
        ):
            harness.begin_with_initial_hooks()

        actual_calls = mocks["check_call"].call_args_list
        apt_repo_calls = [
            c
            for c in actual_calls
            if c.args and c.args[0] == ["add-apt-repository", "-y", ppa]
        ]
        assert apt_repo_calls, f"add-apt-repository not called with {ppa}"
        env = apt_repo_calls[0].kwargs.get("env", {})
        assert env.get("http_proxy") == "http://proxy.test:3128"
        assert env.get("https_proxy") == "http://proxy-https.test:3128"

    def test_install_license_file(self):
        harness = Harness(LandscapeServerCharm)
        mock_input = os.path.join(self.tempdir.name, "new_license.txt")

        harness.update_config({"license_file": "file://" + mock_input})
        relation_id = harness.add_relation("replicas", "landscape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )

        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            apt=DEFAULT,
            write_license_file=DEFAULT,
            prepend_default_settings=DEFAULT,
            update_service_conf=DEFAULT,
        )

        with (
            patches as mocks,
        ):
            harness.begin_with_initial_hooks()

        mocks["write_license_file"].assert_any_call(f"file://{mock_input}", 1000, 1000)

    def test_install_license_file_b64(self):
        harness = Harness(LandscapeServerCharm)
        license_text = "VEhJUyBJUyBBIExJQ0VOU0U"
        harness.update_config({"license_file": license_text})
        relation_id = harness.add_relation("replicas", "landscape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )

        with (
            patch.multiple(
                "charm",
                apt=DEFAULT,
                check_call=DEFAULT,
                update_service_conf=DEFAULT,
                prepend_default_settings=DEFAULT,
                write_license_file=DEFAULT,
            ) as mocks,
        ):
            harness.begin_with_initial_hooks()

        mock_write = mocks["write_license_file"]
        self.assertEqual(len(mock_write.mock_calls), 2)
        self.assertEqual(mock_write.mock_calls[0].args, (license_text, 1000, 1000))
        self.assertEqual(mock_write.mock_calls[1].args, (license_text, 1000, 1000))

    def test_install_license_file_invalid_b64_blocks(self):
        """An invalid b64 `license_file` blocks the unit on install."""
        harness = Harness(LandscapeServerCharm)
        harness.update_config({"license_file": "bGlj!!!ZW5zZQ=="})
        relation_id = harness.add_relation("replicas", "landscape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )

        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            apt=DEFAULT,
            prepend_default_settings=DEFAULT,
            update_service_conf=DEFAULT,
        )

        with patches as mocks:
            harness.begin_with_initial_hooks()

        status = harness.charm.unit.status
        self.assertIsInstance(status, BlockedStatus)
        self.assertIn("Unable to read b64-encoded license file", status.message)
        # Install bookkeeping must complete even when the license blocks the
        # unit, or config-changed recovery and the migration guard break.
        mocks["prepend_default_settings"].assert_any_call({"DEPLOYED_FROM": "charm"})
        self.assertEqual(harness.charm._stored.install_source, "deb")

    def test_config_changed_recovers_invalid_install_license(self):
        """A license corrected via config-changed is written after install blocked."""
        harness = Harness(LandscapeServerCharm)
        harness.update_config({"license_file": "bGlj!!!ZW5zZQ=="})
        relation_id = harness.add_relation("replicas", "landscape-server")
        harness.update_relation_data(
            relation_id, "landscape-server", {"leader-ip": "test"}
        )

        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            apt=DEFAULT,
            prepend_default_settings=DEFAULT,
            update_service_conf=DEFAULT,
        )

        with patches:
            harness.begin_with_initial_hooks()

        self.assertIsInstance(harness.charm.unit.status, BlockedStatus)
        self.assertEqual(harness.charm._stored.install_source, "deb")

        with patch.multiple("charm", write_license_file=DEFAULT) as mocks:
            harness.update_config({"license_file": "bGljZW5zZSBmaWxlIHRleHQ="})

        mocks["write_license_file"].assert_called_once_with(
            "bGljZW5zZSBmaWxlIHRleHQ=", 1000, 1000
        )
        self.assertNotIsInstance(harness.charm.unit.status, BlockedStatus)

    def test_update_ready_status_not_running(self):
        self.harness.charm.unit.status = WaitingStatus()

        self.harness.charm._stored.ready.update(
            {k: True for k in self.harness.charm._stored.ready.keys()}
        )

        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            update_default_settings=DEFAULT,
        )

        with patches as mocks:
            self.harness.charm._update_ready_status()

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, ActiveStatus)
        self.assertEqual(status.message, "Unit is ready")
        self.assertTrue(self.harness.charm._stored.running)

        mock_args = mocks["update_default_settings"].mock_calls[0].args[0]
        self.assertEqual(mock_args["RUN_APPSERVER"], "2")

    def test_update_ready_status_running(self):
        self.harness.charm.unit.status = WaitingStatus()

        self.harness.charm._stored.ready.update(
            {k: True for k in self.harness.charm._stored.ready.keys()}
        )
        self.harness.charm._stored.running = True

        self.harness.charm._update_ready_status()

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, ActiveStatus)
        self.assertEqual(status.message, "Unit is ready")

    def test_update_ready_status_called_process_error(self):
        self.harness.charm.unit.status = WaitingStatus()

        self.harness.charm._stored.ready.update(
            {k: True for k in self.harness.charm._stored.ready.keys()}
        )

        patches = patch.multiple(
            "charm",
            check_call=DEFAULT,
            update_default_settings=DEFAULT,
        )

        with patches as mocks:
            mocks["check_call"].side_effect = CalledProcessError(127, "ouch")
            self.harness.charm._update_ready_status()

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, BlockedStatus)
        self.assertEqual(status.message, "Failed to start services")
        self.assertFalse(self.harness.charm._stored.running)

        mock_args = mocks["update_default_settings"].mock_calls[0].args[0]
        self.assertEqual(mock_args["RUN_APPSERVER"], "2")

    def test_db_relation_changed_no_master(self):
        mock_event = Mock()
        mock_event.relation.data = {mock_event.unit: {}}

        self.harness.charm._db_relation_changed(mock_event)

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, WaitingStatus)
        self.assertFalse(self.harness.charm._stored.ready["db"])

    def test_db_relation_changed_not_allowed_unit(self):
        mock_event = Mock()
        mock_event.relation.data = {
            mock_event.unit: {
                "allowed-units": "",
                "master": True,
            },
        }

        self.harness.charm._db_relation_changed(mock_event)

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, WaitingStatus)
        self.assertFalse(self.harness.charm._stored.ready["db"])

    def test_db_relation_changed_called_process_error(self):
        mock_event = Mock()
        mock_event.relation.data = {
            mock_event.unit: {
                "allowed-units": self.harness.charm.unit.name,
                "master": "host=1.2.3.4 password=testpass",
                "host": "1.2.3.4",
                "port": "5678",
                "user": "testuser",
                "password": "testpass",
            },
        }

        with (
            patch("charm.check_call") as check_call_mock,
            patch("settings_files.update_service_conf") as update_service_conf_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            check_call_mock.side_effect = CalledProcessError(127, "ouch")
            self.harness.charm._db_relation_changed(mock_event)

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, BlockedStatus)
        self.assertFalse(self.harness.charm._stored.ready["db"])

        update_service_conf_mock.assert_called_once_with(
            {
                "stores": {
                    "host": "1.2.3.4:5678",
                    "password": "testpass",
                },
                "schema": {
                    "store_user": "testuser",
                    "store_password": "testpass",
                },
            }
        )

    @patch("charm.update_service_conf")
    def test_on_manual_db_config_change(self, _):
        """
        Test that the manual db settings are reflected if a config change happens later
        """

        mock_event = Mock()
        mock_event.relation.data = {
            mock_event.unit: {
                "allowed-units": self.harness.charm.unit.name,
                "master": "host=1.2.3.4 password=testpass",
                "host": "1.2.3.4",
                "port": "5678",
                "user": "testuser",
                "password": "testpass",
            },
        }

        peer_relation_id = self.harness.add_relation("replicas", "landscape-server")
        self.harness.update_relation_data(
            peer_relation_id, "landscape-server", {"leader-ip": "test"}
        )

        with (
            patch("charm.check_call"),
            patch(
                "settings_files.update_service_conf",
            ) as update_service_conf_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            self.harness.charm._db_relation_changed(mock_event)
            self.harness.update_config({"db_host": "hello", "db_port": "world"})

        self.assertEqual(update_service_conf_mock.call_count, 2)
        self.assertEqual(
            update_service_conf_mock.call_args_list[1],
            call(
                {
                    "stores": {
                        "host": "hello:world",
                    },
                }
            ),
        )

    @patch("charm.update_service_conf")
    def test_on_manual_db_config_change_block_if_error(self, _):
        """
        If the schema migration doesn't go through on a manual config change,
        then block unit status
        """
        mock_event = Mock()
        mock_event.relation.data = {
            mock_event.unit: {
                "allowed-units": self.harness.charm.unit.name,
                "master": "host=1.2.3.4 password=testpass",
                "host": "1.2.3.4",
                "port": "5678",
                "user": "testuser",
                "password": "testpass",
            },
        }

        with (
            patch("charm.check_call") as check_call_mock,
            patch("settings_files.update_service_conf"),
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            self.harness.charm._db_relation_changed(mock_event)

        with (
            patch("charm.check_call") as check_call_mock,
            patch("settings_files.update_service_conf"),
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            check_call_mock.side_effect = CalledProcessError(127, "ouch")
            self.harness.update_config({"db_host": "hello", "db_port": "world"})

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, BlockedStatus)

    @patch("charm.update_service_conf")
    def test_on_db_relation_changed_update_wsl_distribution(self, _):
        mock_event = Mock()
        mock_event.relation.data = {
            mock_event.unit: {
                "allowed-units": self.harness.charm.unit.name,
                "master": "host=1.2.3.4 password=testpass",
                "host": "1.2.3.4",
                "port": "5678",
                "user": "testuser",
                "password": "testpass",
            },
        }

        with (
            patch("charm.check_call") as check_call_mock,
            patch("settings_files.update_service_conf"),
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            self.harness.charm._db_relation_changed(mock_event)

        check_call_mock.assert_called_with([UPDATE_WSL_DISTRIBUTIONS_SCRIPT], env=ANY)

    @patch("charm.update_service_conf")
    def test_on_db_relation_update_wsl_distributions_fail(self, _):
        """
        If the `update_wsl_distributions` script fails,
        it will not result in a `BlockedStatus`.
        """
        mock_event = Mock()
        mock_event.relation.data = {
            mock_event.unit: {
                "allowed-units": self.harness.charm.unit.name,
                "master": "host=1.2.3.4 password=testpass",
                "host": "1.2.3.4",
                "port": "5678",
                "user": "testuser",
                "password": "testpass",
            },
        }

        with (
            patch("charm.check_call") as check_call_mock,
            patch("settings_files.update_service_conf"),
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            # Let bootstrap account go through
            check_call_mock.side_effect = [None, CalledProcessError(127, "ouch")]
            self.harness.charm._db_relation_changed(mock_event)

        status = self.harness.charm.unit.status
        self.assertNotIsInstance(status, BlockedStatus)

        info_calls = [call.args for call in self.log_info_mock.call_args_list]
        error_calls = [call.args for call in self.log_error_mock.call_args_list]

        self.assertIn(("Updating WSL distributions...",), info_calls)
        self.assertIn(
            (
                "Try updating the stock WSL distributions again later by running '%s'.",
                f"{UPDATE_WSL_DISTRIBUTIONS_SCRIPT}",
            ),
            info_calls,
        )

        self.assertIn(
            ("Failed to update WSL distributions with return code %d", 127),
            error_calls,
        )

    def test_inbound_amqp_relation_joined(self):
        """
        The inbound vhost is created.
        """
        unit = self.harness.charm.unit
        mock_event = Mock()
        relation_name = "inbound-amqp"
        mock_event.relation.name = relation_name
        mock_event.relation.data = {unit: {}}

        self.harness.charm._amqp_relation_joined(mock_event)

        self.assertEqual(mock_event.relation.data[unit]["username"], AMQP_USERNAME)
        self.assertEqual(mock_event.relation.data[unit]["vhost"], VHOSTS[relation_name])

    def test_outbound_amqp_relation_joined(self):
        """
        The outbound vhost is created.
        """
        unit = self.harness.charm.unit
        mock_event = Mock()
        relation_name = "outbound-amqp"
        mock_event.relation.name = relation_name
        mock_event.relation.data = {unit: {}}

        self.harness.charm._amqp_relation_joined(mock_event)

        self.assertEqual(mock_event.relation.data[unit]["username"], AMQP_USERNAME)
        self.assertEqual(mock_event.relation.data[unit]["vhost"], VHOSTS[relation_name])

    def test_amqp_relation_changed_no_password(self):
        mock_event = Mock()
        mock_event.relation.data = {mock_event.unit: {}}
        initial_status = self.harness.charm.unit.status

        self.harness.charm._amqp_relation_changed(mock_event)

        status = self.harness.charm.unit.status
        self.assertEqual(status, initial_status)
        self.assertFalse(self.harness.charm._stored.ready["outbound-amqp"])
        self.assertFalse(self.harness.charm._stored.ready["inbound-amqp"])

    def test_amqp_relation_changed(self):
        """
        Tests proper handling when the event's hostname
        is a list of strings.
        """
        hostname = ["test1", "test2"]
        password = "testpass"

        outbound_change_event = Mock()
        outbound_change_event.relation.name = "outbound-amqp"
        outbound_change_event.relation.data = {
            outbound_change_event.unit: {
                "hostname": hostname,
                "password": password,
            },
        }

        inbound_change_event = Mock()
        inbound_change_event.relation.name = "inbound-amqp"
        inbound_change_event.relation.data = {
            inbound_change_event.unit: {
                "hostname": hostname,
                "password": password,
            },
        }

        with patch("charm.update_service_conf") as mock_update_conf:
            self.harness.charm._amqp_relation_changed(inbound_change_event)
            self.harness.charm._amqp_relation_changed(outbound_change_event)

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, WaitingStatus)
        self.assertTrue(self.harness.charm._stored.ready["inbound-amqp"])
        self.assertTrue(self.harness.charm._stored.ready["outbound-amqp"])

        mock_update_conf.assert_called_once_with(
            {
                "broker": {
                    "host": ",".join(hostname),
                    "password": password,
                },
            }
        )

    def test_amqp_relation_changed_outbound_first(self):
        """
        Tests proper handling when the event's hostname is a single string
        and the outbound amqp relation changes first.
        """
        hostname = "test"
        password = "testpass"

        outbound_change_event = Mock()
        outbound_change_event.relation.name = "outbound-amqp"
        outbound_change_event.relation.data = {
            outbound_change_event.unit: {
                "hostname": hostname,
                "password": password,
            },
        }

        inbound_change_event = Mock()
        inbound_change_event.relation.name = "inbound-amqp"
        inbound_change_event.relation.data = {
            inbound_change_event.unit: {
                "hostname": hostname,
                "password": password,
            },
        }

        with patch("charm.update_service_conf") as mock_update_conf:
            self.harness.charm._amqp_relation_changed(outbound_change_event)
            self.harness.charm._amqp_relation_changed(inbound_change_event)

        status = self.harness.charm.unit.status
        self.assertIsInstance(status, WaitingStatus)
        self.assertTrue(self.harness.charm._stored.ready["inbound-amqp"])
        self.assertTrue(self.harness.charm._stored.ready["outbound-amqp"])

        mock_update_conf.assert_called_once_with(
            {
                "broker": {
                    "host": hostname,
                    "password": password,
                },
            }
        )

    def test_configure_smtp_relay_host(self):
        mock_postfix_cf = os.path.join(self.tempdir.name, "my_postfix.cf")
        with open(mock_postfix_cf, "w") as mock_postfix_cf_file:
            mock_postfix_cf_file.write("relayhost = \nothersetting = nada\n")

        patches = patch.multiple(
            "charm",
            service_reload=DEFAULT,
            POSTFIX_CF=mock_postfix_cf,
        )

        with patches as mocks:
            self.harness.charm._configure_smtp(
                "smtp.example.com", TransportSecurity.NONE, False
            )

        mocks["service_reload"].assert_called_once_with("postfix")
        with open(mock_postfix_cf) as mock_postfix_cf_file:
            self.assertEqual(
                "relayhost = smtp.example.com\nothersetting = nada\n",
                mock_postfix_cf_file.read(),
            )

    def test_configure_smtp_relay_host_reload_error(self):
        mock_postfix_cf = os.path.join(self.tempdir.name, "my_postfix.cf")
        with open(mock_postfix_cf, "w") as mock_postfix_cf_file:
            mock_postfix_cf_file.write("relayhost = \nothersetting = nada\n")

        patches = patch.multiple(
            "charm",
            service_reload=DEFAULT,
            POSTFIX_CF=mock_postfix_cf,
        )

        with patches as mocks:
            mocks["service_reload"].return_value = False
            self.harness.charm._configure_smtp(
                "smtp.example.com", TransportSecurity.NONE, False
            )

        mocks["service_reload"].assert_called_once_with("postfix")
        with open(mock_postfix_cf) as mock_postfix_cf_file:
            self.assertEqual(
                "relayhost = smtp.example.com\nothersetting = nada\n",
                mock_postfix_cf_file.read(),
            )
        self.assertIsInstance(self.harness.charm.unit.status, BlockedStatus)

    def test_configure_smtp_with_sasl_auth(self):
        mock_postfix_cf = os.path.join(self.tempdir.name, "my_postfix.cf")
        mock_sasl_passwd = os.path.join(self.tempdir.name, "sasl_passwd")
        with open(mock_postfix_cf, "w") as mock_postfix_cf_file:
            mock_postfix_cf_file.write("relayhost = \nothersetting = nada\n")

        patches = patch.multiple(
            "charm",
            service_reload=DEFAULT,
            POSTFIX_CF=mock_postfix_cf,
            POSTFIX_SASL_PASSWD=mock_sasl_passwd,
        )

        with patches as mocks:
            self.harness.charm._configure_smtp(
                "[smtp.example.com]:587", TransportSecurity.STARTTLS, True
            )

        mocks["service_reload"].assert_called_once_with("postfix")
        with open(mock_postfix_cf) as mock_postfix_cf_file:
            content = mock_postfix_cf_file.read()
        self.assertIn("relayhost = [smtp.example.com]:587", content)
        self.assertIn("smtp_sasl_auth_enable = yes", content)
        self.assertIn(f"smtp_sasl_password_maps = hash:{mock_sasl_passwd}", content)
        self.assertIn("smtp_sasl_security_options = noanonymous", content)
        self.assertIn("smtp_tls_security_level = encrypt", content)
        self.assertNotIn("smtp_tls_wrappermode", content)

    def test_configure_smtp_with_tls_wrappermode(self):
        mock_postfix_cf = os.path.join(self.tempdir.name, "my_postfix.cf")
        mock_sasl_passwd = os.path.join(self.tempdir.name, "sasl_passwd")
        with open(mock_postfix_cf, "w") as mock_postfix_cf_file:
            mock_postfix_cf_file.write("relayhost = \nothersetting = nada\n")

        patches = patch.multiple(
            "charm",
            service_reload=DEFAULT,
            POSTFIX_CF=mock_postfix_cf,
            POSTFIX_SASL_PASSWD=mock_sasl_passwd,
        )

        with patches as mocks:
            self.harness.charm._configure_smtp(
                "[smtp.example.com]:465", TransportSecurity.TLS, True
            )

        mocks["service_reload"].assert_called_once_with("postfix")
        with open(mock_postfix_cf) as mock_postfix_cf_file:
            content = mock_postfix_cf_file.read()
        self.assertIn("relayhost = [smtp.example.com]:465", content)
        self.assertIn("smtp_tls_security_level = encrypt", content)
        self.assertIn("smtp_tls_wrappermode = yes", content)

    def test_action_pause(self):
        with (
            patch("charm.check_call") as check_call_mock,
            patch("charm.snap.SnapCache") as snap_cache_mock,
        ):
            outbox_snap = Mock()
            snap_cache_mock.return_value = {LANDSCAPE_OUTBOX_SNAP: outbox_snap}
            self.harness.charm._pause(Mock())

        check_call_mock.assert_called_once_with([LSCTL, "stop"], env=ANY)
        outbox_snap.stop.assert_called_once()
        self.assertFalse(self.harness.charm._stored.running)

    def test_action_pause_CalledProcessError(self):
        self.harness.charm._stored.running = True
        event = Mock(spec_set=ActionEvent)

        with patch("charm.check_call") as check_call_mock:
            check_call_mock.side_effect = CalledProcessError(127, "ouch")
            self.harness.charm._pause(event)

        check_call_mock.assert_called_once_with([LSCTL, "stop"], env=ANY)
        self.assertIsInstance(self.harness.charm.unit.status, BlockedStatus)
        self.assertTrue(self.harness.charm._stored.running)
        event.fail.assert_called_once()

    def test_action_resume(self):
        self.harness.charm._update_ready_status = Mock()
        event = Mock(spec_set=ActionEvent)

        with (
            patch("subprocess.run") as run_mock,
            patch("charm.check_call") as check_call_mock,
            patch("charm.snap.SnapCache") as snap_cache_mock,
        ):
            outbox_snap = Mock()
            snap_cache_mock.return_value = {LANDSCAPE_OUTBOX_SNAP: outbox_snap}
            self.harness.charm._resume(event)

        run_mock.assert_called_once_with(
            [LSCTL, "start"], capture_output=True, text=True, env=ANY
        )
        check_call_mock.assert_called_once_with([LSCTL, "status"], env=ANY)
        outbox_snap.start.assert_called_once()
        self.harness.charm._update_ready_status.assert_called_once()
        self.assertTrue(self.harness.charm._stored.running)
        event.log.assert_called_once()

    def test_action_resume_CalledProcessError(self):
        self.harness.charm._update_ready_status = Mock()
        event = Mock(spec_set=ActionEvent)

        with (
            patch("subprocess.run") as run_mock,
            patch("charm.check_call") as check_call_mock,
        ):
            run_mock.return_value = Mock(stdout="Everything is on fire")
            check_call_mock.side_effect = CalledProcessError(127, "uhoh")

            self.harness.charm._resume(event)

        self.assertEqual(2, len(run_mock.mock_calls))
        run_mock.assert_any_call(
            [LSCTL, "start"], capture_output=True, text=True, env=ANY
        )
        run_mock.assert_any_call([LSCTL, "stop"], env=ANY)
        check_call_mock.assert_called_once_with([LSCTL, "status"], env=ANY)
        self.assertIsInstance(self.harness.charm.unit.status, BlockedStatus)
        event.log.assert_called_once()
        event.fail.assert_called_once()

    def test_action_upgrade(self):
        event = Mock(spec_set=ActionEvent)
        self.harness.charm._stored.running = False
        prev_status = self.harness.charm.unit.status
        ppa = self.harness.model.config.get("landscape_ppa")

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_call_mock,
        ):
            pkg_mock = Mock()
            apt_mock.DebianPackage.from_apt_cache.return_value = pkg_mock
            self.harness.charm._upgrade(event)

        check_call_mock.assert_any_call(["add-apt-repository", "-y", ppa], env=ANY)
        check_call_mock.assert_any_call(
            ["apt-mark", "unhold", LANDSCAPE_SERVER, LANDSCAPE_HASH_IDS]
        )
        check_call_mock.assert_any_call(
            ["apt-mark", "hold", LANDSCAPE_SERVER, LANDSCAPE_HASH_IDS]
        )
        self.assertGreaterEqual(event.log.call_count, 5)
        self.assertEqual(
            apt_mock.DebianPackage.from_apt_cache.call_count, len(LANDSCAPE_PACKAGES)
        )
        self.assertEqual(pkg_mock.ensure.call_count, len(LANDSCAPE_PACKAGES))
        self.assertEqual(self.harness.charm.unit.status, prev_status)

    def test_action_upgrade_ubuntu_installer_attach_enabled(self):
        event = Mock(spec_set=ActionEvent)
        self.harness.charm._stored.running = False
        self.harness.charm._stored.enable_ubuntu_installer_attach = True

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call"),
        ):
            pkg_mock = Mock()
            apt_mock.DebianPackage.from_apt_cache.return_value = pkg_mock
            self.harness.charm._upgrade(event)

        apt_mock.DebianPackage.from_apt_cache.assert_any_call(
            LANDSCAPE_UBUNTU_INSTALLER_ATTACH
        )
        self.assertEqual(pkg_mock.ensure.call_count, len(LANDSCAPE_PACKAGES) + 1)

    def test_action_upgrade_ubuntu_installer_attach_disabled(self):
        event = Mock(spec_set=ActionEvent)
        self.harness.charm._stored.running = False
        self.harness.charm._stored.enable_ubuntu_installer_attach = False

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call"),
        ):
            apt_mock.DebianPackage.from_apt_cache.return_value = Mock()
            self.harness.charm._upgrade(event)

        self.assertNotIn(
            call(LANDSCAPE_UBUNTU_INSTALLER_ATTACH),
            apt_mock.DebianPackage.from_apt_cache.call_args_list,
        )

    def test_action_upgrade_passes_proxy_to_add_apt_repository(self):
        event = Mock(spec_set=ActionEvent)
        self.harness.charm._stored.running = False
        ppa = "ppa:landscape/self-hosted-beta"
        mock_config = Mock(
            landscape_ppa=ppa,
            http_proxy="http://proxy.example.com:3128",
            https_proxy="https://proxy.example.com:3128",
            no_proxy="localhost,127.0.0.1",
        )
        type(mock_config).landscape_ppas = PropertyMock(
            side_effect=lambda: [
                p.strip() for p in mock_config.landscape_ppa.split(",") if p.strip()
            ]
        )
        self.harness.charm.charm_config = mock_config

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_call_mock,
            patch("charm.os.environ", {}),
        ):
            apt_mock.DebianPackage.from_apt_cache.return_value = Mock()
            self.harness.charm._upgrade(event)

        add_apt_call = next(
            c
            for c in check_call_mock.call_args_list
            if c.args[0] == ["add-apt-repository", "-y", ppa]
        )
        env = add_apt_call.kwargs["env"]
        self.assertEqual(env["http_proxy"], "http://proxy.example.com:3128")
        self.assertEqual(env["https_proxy"], "https://proxy.example.com:3128")
        self.assertEqual(env["no_proxy"], "localhost,127.0.0.1")

    def test_action_upgrade_running(self):
        """
        Tests that we do not perform an upgrade while Landscape is running.
        """
        event = Mock(spec_set=ActionEvent)
        self.harness.charm._stored.running = True

        with patch("charm.apt", spec_set=apt) as apt_mock:
            self.harness.charm._upgrade(event)

        event.log.assert_not_called()
        event.fail.assert_called_once()
        apt_mock.add_package.assert_not_called()

    def test_action_upgrade_PackageError(self):
        event = Mock(spec_set=ActionEvent)
        self.harness.charm._stored.running = False

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_call_mock,
        ):
            pkg_mock = Mock()
            apt_mock.DebianPackage.from_apt_cache.return_value = pkg_mock
            pkg_mock.ensure.side_effect = PackageNotFoundError("ouch")
            self.harness.charm._upgrade(event)

        self.assertEqual(event.log.call_count, 2)
        event.fail.assert_called_once()
        apt_mock.DebianPackage.from_apt_cache.assert_called_once_with(
            "landscape-server"
        )
        check_call_mock.assert_any_call(
            ["apt-mark", "hold", LANDSCAPE_SERVER, LANDSCAPE_HASH_IDS]
        )
        self.assertIsInstance(self.harness.charm.unit.status, BlockedStatus)

    def test_action_upgrade_add_apt_repository_CalledProcessError(self):
        event = Mock(spec_set=ActionEvent)
        self.harness.charm._stored.running = False

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_call_mock,
        ):
            check_call_mock.side_effect = CalledProcessError(1, "add-apt-repository")
            self.harness.charm._upgrade(event)

        event.fail.assert_called_once()
        apt_mock.update.assert_not_called()
        self.assertIsInstance(self.harness.charm.unit.status, BlockedStatus)

    def test_action_migrate_schema(self):
        event = Mock(spec=ActionEvent)
        event.params = {}

        with (
            patch("subprocess.run") as run_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=False
            ),
        ):
            self.harness.charm._migrate_schema(event)

        event.log.assert_called_once()
        event.fail.assert_not_called()
        run_mock.assert_called_once_with(
            [SCHEMA_SCRIPT], check=True, text=True, env=ANY
        )

    def test_action_migrate_schema_running(self):
        """
        Test that we do not perform a schema migration while Landscape is
        running.
        """
        event = Mock(spec=ActionEvent)
        event.params = {}
        self.harness.charm._stored.running = True

        with patch("subprocess.run") as run_mock:
            self.harness.charm._migrate_schema(event)

        event.log.assert_not_called()
        event.fail.assert_called_once()
        run_mock.assert_not_called()

    def test_action_migrate_schema_running_with_allow_connections(self):
        """
        Test that we perform a schema migration while Landscape is
        running if the allow-connections flag is `true`.
        """
        self.harness.charm._stored.running = True

        with (
            patch("subprocess.run") as run_mock,
            patch.object(
                self.harness.charm, "_schema_supports_flag", return_value=True
            ),
        ):
            self.harness.run_action(
                "migrate-schema", params={"allow-connections": True}
            )

        run_mock.assert_called_once_with(
            [SCHEMA_SCRIPT, "--allow-connections"], check=True, text=True, env=ANY
        )

    def test_nrpe_external_master_relation_joined(self):
        mock_event = Mock()
        mock_event.relation.data = {self.harness.charm.unit: {}}
        mock_nrpe_d_dir = os.path.join(self.tempdir.name, "nrpe.d")
        os.mkdir(mock_nrpe_d_dir)

        self.harness.add_relation("replicas", "landscape-server")
        self.harness.model.get_binding = Mock(
            return_value=Mock(bind_address="123.123.123.123")
        )
        self.harness.charm._update_service_conf = Mock()
        self.harness.set_leader()

        with patch("charm.NRPE_D_DIR", new=mock_nrpe_d_dir):
            self.harness.charm._nrpe_external_master_relation_joined(mock_event)

        for service in DEFAULT_SERVICES + LEADER_SERVICES:
            self.assertIn(
                service, mock_event.relation.data[self.harness.charm.unit]["monitors"]
            )

        cfg_files = os.listdir(mock_nrpe_d_dir)
        self.assertEqual(len(DEFAULT_SERVICES + LEADER_SERVICES), len(cfg_files))

    def test_update_nrpe_checks_removes_package_upload_check(self):
        mock_event = Mock()
        mock_event.relation.data = {self.harness.charm.unit: {}}
        mock_nrpe_d_dir = os.path.join(self.tempdir.name, "nrpe.d")
        os.mkdir(mock_nrpe_d_dir)
        obsolete = os.path.join(mock_nrpe_d_dir, "check_landscape_package_upload.cfg")
        Path(obsolete).write_text("# check landscape-package-upload\n")

        self.harness.add_relation("replicas", "landscape-server")
        self.harness.model.get_binding = Mock(
            return_value=Mock(bind_address="123.123.123.123")
        )
        self.harness.charm._update_service_conf = Mock()
        self.harness.set_leader()

        with patch("charm.NRPE_D_DIR", new=mock_nrpe_d_dir):
            self.harness.charm._nrpe_external_master_relation_joined(mock_event)

        self.assertFalse(os.path.exists(obsolete))
        self.assertNotIn(
            "landscape-package-upload",
            mock_event.relation.data[self.harness.charm.unit]["monitors"],
        )

    def test_nrpe_external_master_relation_joined_not_leader(self):
        mock_event = Mock()
        unit = self.harness.charm.unit
        mock_event.relation.data = {unit: {}}

        self.harness.charm._nrpe_external_master_relation_joined(mock_event)

        event_data = mock_event.relation.data[unit]

        for service in DEFAULT_SERVICES:
            self.assertIn(service, event_data["monitors"])

        for service in LEADER_SERVICES:
            self.assertNotIn(service, event_data["monitors"])

    def test_nrpe_external_master_relation_joined_cfgs_exist(self):
        mock_event = Mock()
        unit = self.harness.charm.unit
        mock_event.relation.data = {unit: {}}

        self.harness.add_relation("replicas", "landscape-server")
        self.harness.model.get_binding = Mock(
            return_value=Mock(bind_address="123.123.123.123")
        )
        self.harness.charm._update_service_conf = Mock()
        self.harness.set_leader()

        with (
            patch("os.path.exists") as os_path_exists_mock,
            patch("os.remove") as os_remove_mock,
        ):
            os_path_exists_mock.return_value = True
            self.harness.charm._nrpe_external_master_relation_joined(mock_event)

        self.assertEqual(os_remove_mock.call_count, 1)

        # One call for the NRPE directory and one for the obsolete package-upload check.
        self.assertEqual(
            len(os_path_exists_mock.mock_calls),
            len(DEFAULT_SERVICES + LEADER_SERVICES) + 2,
        )

    def test_nrpe_external_master_relation_joined_cfgs_exist_not_leader(self):
        mock_event = Mock()
        unit = self.harness.charm.unit
        mock_event.relation.data = {unit: {}}

        with (
            patch("os.path.exists") as os_path_exists_mock,
            patch("os.remove") as os_remove_mock,
        ):
            os_path_exists_mock.return_value = True
            self.harness.charm._nrpe_external_master_relation_joined(mock_event)

        # One call for the NRPE directory and one for the obsolete package-upload check.
        self.assertEqual(
            len(os_path_exists_mock.mock_calls),
            len(DEFAULT_SERVICES + LEADER_SERVICES) + 2,
        )
        self.assertEqual(len(os_remove_mock.mock_calls), len(LEADER_SERVICES) + 1)

    def test_nrpe_external_master_relation_joined_cfgs_not_exist_not_leader(self):
        mock_event = Mock()
        unit = self.harness.charm.unit
        mock_event.relation.data = {unit: {}}
        n = 1

        def path_exists(path):
            nonlocal n

            if path == NRPE_D_DIR:
                return True
            elif n <= len(DEFAULT_SERVICES):
                n += 1
                return True

            return False

        with (
            patch("os.path.exists") as os_path_exists_mock,
            patch("os.remove") as os_remove_mock,
        ):
            os_path_exists_mock.side_effect = path_exists
            self.harness.charm._nrpe_external_master_relation_joined(mock_event)

        # One call for the NRPE directory and one for the obsolete package-upload check.
        self.assertEqual(
            len(os_path_exists_mock.mock_calls),
            len(DEFAULT_SERVICES + LEADER_SERVICES) + 2,
        )
        self.assertEqual(len(os_remove_mock.mock_calls), 0)

    def test_on_replicas_relation_changed_leader(self):
        """
        Tests that _update_nrpe_checks is called when leader settings
        have changed and an nrpe-external-master relation exists.
        """
        self.harness.charm._update_nrpe_checks = Mock()
        with (
            patch("charm.update_service_conf") as mock_update_conf,
        ):
            self.harness.add_relation("nrpe-external-master", "nrpe")
            relation_id = self.harness.add_relation("replicas", "landscape-server")
            self.harness.set_leader()
            self.harness.update_relation_data(
                relation_id, "landscape-server", {"leader-ip": "test"}
            )

        self.harness.charm._update_nrpe_checks.assert_called_once()
        mock_update_conf.assert_called_once_with(
            {
                "package-search": {
                    "host": "localhost",
                },
            }
        )

    def test_on_replicas_relation_changed_non_leader(self):
        """
        Tests that _update_nrpe_checks is called when leader settings
        have changed and an nrpe-external-master relation exists.
        """
        self.harness.charm._update_nrpe_checks = Mock()
        self.harness.hooks_disabled()

        with (
            patch("charm.update_service_conf") as mock_update_conf,
        ):
            self.harness.add_relation("nrpe-external-master", "nrpe")
            relation_id = self.harness.add_relation("replicas", "landscape-server")
            self.harness.update_relation_data(
                relation_id, "landscape-server", {"leader-ip": "test"}
            )

        self.harness.charm._update_nrpe_checks.assert_called_once()
        mock_update_conf.assert_called_once_with(
            {
                "package-search": {
                    "host": "test",
                },
            }
        )


class TestMultiplePPAs:
    def test_install_adds_each_ppa(self):
        ppas = [
            "ppa:landscape/self-hosted-beta",
            "ppa:canonical-python-maintainers/python-backports",
        ]
        ctx = Context(LandscapeServerCharm)
        state = State(
            config={"landscape_ppa": ",".join(ppas)},
            unit_status=MaintenanceStatus(),
        )

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_call_mock,
            patch("charm.prepend_default_settings"),
            patch("charm.update_service_conf"),
        ):
            apt_mock.add_package.return_value = None
            ctx.run(ctx.on.install(), state)

        for ppa in ppas:
            check_call_mock.assert_any_call(["add-apt-repository", "-y", ppa], env=ANY)

    def test_upgrade_adds_each_ppa(self):
        ppas = [
            "ppa:landscape/self-hosted-beta",
            "ppa:canonical-python-maintainers/python-backports",
        ]
        ctx = Context(LandscapeServerCharm)
        state = State(
            config={"landscape_ppa": ",".join(ppas)},
            unit_status=MaintenanceStatus(),
            stored_states=[
                StoredState(
                    owner_path="LandscapeServerCharm",
                    content={"running": False},
                )
            ],
        )

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_call_mock,
        ):
            apt_mock.DebianPackage.from_apt_cache.return_value = Mock()
            ctx.run(ctx.on.action("upgrade"), state)

        for ppa in ppas:
            check_call_mock.assert_any_call(["add-apt-repository", "-y", ppa], env=ANY)

    def test_install_single_ppa(self):
        ppa = "ppa:landscape/self-hosted-beta"
        ctx = Context(LandscapeServerCharm)
        state = State(
            config={"landscape_ppa": ppa},
            unit_status=MaintenanceStatus(),
        )

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_call_mock,
            patch("charm.prepend_default_settings"),
            patch("charm.update_service_conf"),
        ):
            apt_mock.add_package.return_value = None
            ctx.run(ctx.on.install(), state)

        check_call_mock.assert_any_call(["add-apt-repository", "-y", ppa], env=ANY)


class TestBootstrapAccount(unittest.TestCase):
    def setUp(self):
        self.harness = Harness(LandscapeServerCharm)
        self.addCleanup(self.harness.cleanup)

        self.harness.model.get_binding = Mock(
            return_value=Mock(network=Mock(bind_address="123.123.123.123"))
        )
        self.harness.add_relation("replicas", "landscape-server")
        self.harness.set_leader()

        pwd_mock = patch("charm.user_exists").start()
        pwd_mock.return_value = Mock(spec_set=struct_passwd, pw_uid=1000)
        grp_mock = patch("charm.group_exists").start()
        grp_mock.return_value = Mock(spec_set=struct_group, gr_gid=1000)

        self.process_mock = patch("charm.subprocess.run").start()
        self.log_mock = patch("charm.logger.error").start()
        self.log_info_mock = patch("charm.logger.info").start()

        patch("os.environ.copy", return_value={}).start()

        self.addCleanup(patch.stopall)

        self.harness.begin()

    def _bootstrap_calls(self):
        return [
            c
            for c in self.process_mock.call_args_list
            if c.args and c.args[0] and c.args[0][0] == BOOTSTRAP_ACCOUNT_SCRIPT
        ]

    def _check_account_calls(self):
        return [
            c
            for c in self.process_mock.call_args_list
            if c.args and c.args[0] and CHECK_ACCOUNT_SCRIPT in c.args[0]
        ]

    @patch("charm.update_service_conf")
    def test_bootstrap_account_doesnt_run_with_missing_configs(self, _):
        self.harness.update_config(
            {
                "admin_email": "hello@ubuntu.com",
                "admin_name": "Hello Ubuntu",
            }
        )
        self.log_mock.assert_any_call(
            "Admin email, name, and password required for bootstrap account"
        )
        self.assertEqual(self._bootstrap_calls(), [])

    @patch("charm.update_service_conf")
    def test_bootstrap_account_password_redacted(self, _):
        self.harness.update_config(
            {
                "admin_email": "hello@ubuntu.com",
                "admin_name": "Hello Ubuntu",
                "admin_password": "secret123",
                "registration_key": "secret123",
                "root_url": "https://www.landscape.com",
            }
        )
        for mock_call in self.log_info_mock.call_args_list:
            self.assertNotIn("secret123", str(mock_call.args))

    @patch("charm.update_service_conf")
    def test_bootstrap_account_skips_when_no_root_url_and_no_leader_ip(self, _):
        """If neither root_url nor leader_ip is available, skip bootstrap."""
        self.harness.update_config(
            {
                "admin_email": "hello@ubuntu.com",
                "admin_name": "Hello Ubuntu",
                "admin_password": "password",
            }
        )
        self.assertEqual(len(self._bootstrap_calls()), 0)

    @patch("charm.update_service_conf")
    def test_bootstrap_account_uses_leader_ip_when_no_root_url(self, _):
        self.harness.charm._stored.leader_ip = "10.0.0.1"
        self.harness.update_config(
            {
                "admin_email": "hello@ubuntu.com",
                "admin_name": "Hello Ubuntu",
                "admin_password": "password",
            }
        )
        calls = self._bootstrap_calls()
        self.assertEqual(len(calls), 1)
        self.assertIn(
            "https://10.0.0.1",
            calls[0].args[0],
        )

    @patch("charm.update_service_conf")
    def test_bootstrap_account_config_url_over_leader_ip(self, _):
        """If config root_url and leader_ip are both set, use config url"""
        self.harness.charm._stored.leader_ip = "10.0.0.1"
        config_root_url = "https://www.landscape.com"
        self.harness.update_config(
            {
                "admin_email": "hello@ubuntu.com",
                "admin_name": "Hello Ubuntu",
                "admin_password": "password",
                "root_url": config_root_url,
            }
        )
        calls = self._bootstrap_calls()
        self.assertEqual(len(calls), 1)
        self.assertIn(config_root_url, calls[0].args[0])

    @patch("charm.update_service_conf")
    def test_bootstrap_account_runs_once_and_not_again_on_success(self, _):
        """bootstrap-account runs once on success and does not run again."""

        def run(args, **kwargs):
            if CHECK_ACCOUNT_SCRIPT in args:
                return Mock(returncode=1, stdout="", stderr="")
            return Mock(returncode=0, stdout="", stderr="")

        self.process_mock.side_effect = run
        admin_email = "hello@ubuntu.com"
        admin_name = "Hello Ubuntu"
        admin_password = "password"
        root_url = "https://www.landscape.com"
        config = {
            "admin_email": admin_email,
            "admin_name": admin_name,
            "admin_password": admin_password,
            "root_url": root_url,
        }
        self.harness.update_config(config)
        calls = self._bootstrap_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            [
                "/opt/canonical/landscape/bootstrap-account",
                "--admin_email",
                admin_email,
                "--admin_name",
                admin_name,
                "--admin_password",
                admin_password,
                "--root_url",
                root_url,
            ],
            calls[0].args[0],
        )
        self.harness.update_config(config)
        self.assertEqual(len(self._bootstrap_calls()), 1)

    @patch("charm.update_service_conf")
    def test_bootstrap_account_retries_after_generic_error(self, _):
        """After a generic error, bootstrap runs again on the next config-changed."""
        bootstrap_rc = [1]

        def run(args, **kwargs):
            if CHECK_ACCOUNT_SCRIPT in args:
                return Mock(returncode=1, stdout="", stderr="")
            return Mock(
                returncode=bootstrap_rc[0],
                stdout="",
                stderr="some transient error",
            )

        self.process_mock.side_effect = run
        config = {
            "admin_email": "hello@ubuntu.com",
            "admin_name": "Hello Ubuntu",
            "admin_password": "password",
            "root_url": "https://www.landscape.com",
        }
        self.harness.update_config(config)
        bootstrap_rc[0] = 0
        self.harness.update_config(config)
        self.harness.update_config(config)  # Third time
        self.assertEqual(len(self._bootstrap_calls()), 2)

    @patch("charm.update_service_conf")
    def test_bootstrap_account_cannot_run_if_already_bootstrapped(
        self, update_service_conf_mock
    ):
        """
        If user already has created an account outside of the charm,
        then the bootstrap account cannot run again
        """
        self.process_mock.return_value.returncode = 1  # Error here
        self.process_mock.return_value.stderr = "DuplicateAccountError"
        admin_email = "hello@ubuntu.com"
        admin_name = "Hello Ubuntu"
        admin_password = "password"
        root_url = "https://www.landscape.com"
        config = {
            "admin_email": admin_email,
            "admin_name": admin_name,
            "admin_password": admin_password,
            "root_url": root_url,
        }
        self.harness.update_config(config)
        self.harness.update_config(config)
        self.harness.update_config(config)  # Third time
        self.assertEqual(len(self._bootstrap_calls()), 1)

    @patch("charm.update_service_conf")
    def test_bootstrap_account_skipped_when_account_already_exists(self, _):
        """If the account exists, bootstrap is skipped and the flag is set."""
        self.harness.set_leader(True)

        def run(args, **kwargs):
            exists = CHECK_ACCOUNT_SCRIPT in args
            return Mock(returncode=0, stdout="true\n" if exists else "", stderr="")

        self.process_mock.side_effect = run
        self.harness.update_config(
            {
                "admin_email": "hello@ubuntu.com",
                "admin_name": "Hello Ubuntu",
                "admin_password": "password",
                "root_url": "https://www.landscape.com",
            }
        )

        self.assertEqual(self._bootstrap_calls(), [])
        self.assertTrue(self.harness.charm._stored.account_bootstrapped)

    def test_check_account_not_run_when_already_bootstrapped(self):
        """The check script does not run if the stored flag is already set."""
        self.harness.set_leader(True)
        self.harness.charm._stored.account_bootstrapped = True
        self.process_mock.return_value.returncode = 0
        self.process_mock.return_value.stdout = ""

        self.harness.charm._bootstrap_account()
        self.harness.charm._set_autoregistration()

        self.assertEqual(self._check_account_calls(), [])

    def test_check_account_exists_short_circuits_when_bootstrapped(self):
        """The stored flag is trusted without running the check script."""
        self.harness.set_leader(True)
        self.harness.charm._stored.account_bootstrapped = True

        self.assertTrue(self.harness.charm._check_account_exists())
        self.assertEqual(self._check_account_calls(), [])

    def test_check_account_exists_sets_bootstrapped_flag(self):
        """The stored flag is set when the check finds the account."""
        self.harness.set_leader(True)
        self.process_mock.return_value.returncode = 0
        self.process_mock.return_value.stdout = "true\n"

        self.assertTrue(self.harness.charm._check_account_exists())
        self.assertTrue(self.harness.charm._stored.account_bootstrapped)

    def test_set_autoregistration_sets_bootstrapped_when_account_exists(self):
        """A False stored flag is corrected when the account exists."""
        self.harness.set_leader(True)

        def run(args, **kwargs):
            exists = CHECK_ACCOUNT_SCRIPT in args
            return Mock(returncode=0, stdout="true\n" if exists else "", stderr="")

        self.process_mock.side_effect = run

        self.harness.charm._set_autoregistration()

        self.assertTrue(self.harness.charm._stored.account_bootstrapped)
        self.assertEqual(len(self._check_account_calls()), 1)
        autoregistration_calls = [
            c
            for c in self.process_mock.call_args_list
            if c.args and c.args[0] and AUTOREGISTRATION_SCRIPT in c.args[0]
        ]
        self.assertEqual(len(autoregistration_calls), 1)

    def test_set_autoregistration_skipped_when_account_missing(self):
        """Autoregistration is not touched when no account exists."""
        self.harness.set_leader(True)
        self.process_mock.return_value.returncode = 1

        self.harness.charm._set_autoregistration()

        self.assertFalse(self.harness.charm._stored.account_bootstrapped)
        self.log_mock.assert_any_call(
            "Cannot modify autoregistration because no account exists."
        )
        autoregistration_calls = [
            c
            for c in self.process_mock.call_args_list
            if c.args and c.args[0] and AUTOREGISTRATION_SCRIPT in c.args[0]
        ]
        self.assertEqual(autoregistration_calls, [])

    @patch(
        "charm.get_landscape_python",
        return_value="/opt/venvs/landscape/bin/python3",
    )
    def test_check_account_uses_landscape_venv_python(self, _):
        """The check script runs with the venv python when it is available."""
        self.harness.set_leader(True)
        self.process_mock.return_value.returncode = 0
        self.process_mock.return_value.stdout = "true\n"

        self.assertTrue(self.harness.charm._check_account_exists())
        self.process_mock.assert_any_call(
            ["/opt/venvs/landscape/bin/python3", CHECK_ACCOUNT_SCRIPT],
            capture_output=True,
            text=True,
            env=ANY,
            timeout=LANDSCAPE_SCRIPT_TIMEOUT,
        )

    @patch(
        "charm.get_landscape_python",
        return_value="/opt/venvs/landscape/bin/python3",
    )
    def test_set_autoregistration_uses_landscape_venv_python(self, _):
        """The autoregistration script runs with the venv python when available."""
        self.harness.set_leader(True)
        self.harness.charm._stored.account_bootstrapped = True
        self.process_mock.return_value.returncode = 0
        self.process_mock.return_value.stdout = ""

        self.harness.charm._set_autoregistration()
        self.process_mock.assert_any_call(
            [
                "/opt/venvs/landscape/bin/python3",
                AUTOREGISTRATION_SCRIPT,
                "off",
            ],
            capture_output=True,
            text=True,
            env=ANY,
            timeout=LANDSCAPE_SCRIPT_TIMEOUT,
        )

    def test_check_account_exists_returns_false_on_script_failure(self):
        """A failing check script is treated as the account not existing."""
        self.harness.set_leader(True)
        self.process_mock.return_value.returncode = 2
        self.process_mock.return_value.stderr = "traceback"

        self.assertFalse(self.harness.charm._check_account_exists())
        self.assertFalse(self.harness.charm._stored.account_bootstrapped)
        self.log_mock.assert_any_call("Account check script failed: %s", "traceback")

    def test_check_account_exists_returns_false_when_account_missing(self):
        """Exit code 1 means the account does not exist, with no error logged."""
        self.harness.set_leader(True)
        self.process_mock.return_value.returncode = 1

        self.assertFalse(self.harness.charm._check_account_exists())
        self.assertFalse(self.harness.charm._stored.account_bootstrapped)
        self.assertNotIn(
            "Account check script failed",
            [str(c) for c in self.log_mock.call_args_list],
        )

    def test_check_account_exists_returns_false_on_timeout(self):
        """A timed-out check script is treated as the account not existing."""
        self.harness.set_leader(True)
        self.process_mock.side_effect = subprocess.TimeoutExpired(
            cmd="check_account.py", timeout=LANDSCAPE_SCRIPT_TIMEOUT
        )

        self.assertFalse(self.harness.charm._check_account_exists())

    def test_check_account_exists_returns_false_on_oserror(self):
        """A check script that cannot run is treated as the account not existing."""
        self.harness.set_leader(True)
        self.process_mock.side_effect = FileNotFoundError("python3")

        self.assertFalse(self.harness.charm._check_account_exists())

    @patch("helpers.os.path.exists", return_value=True)
    def test_get_landscape_python_returns_venv_python(self, _):
        """The venv python is returned when it exists."""
        self.assertEqual(get_landscape_python(), LANDSCAPE_VENV_PYTHON)

    @patch("helpers.os.path.exists", return_value=False)
    def test_get_landscape_python_fails_without_venv(self, _):
        """There is no fallback interpreter when the venv is missing."""
        with self.assertRaises(FileNotFoundError):
            get_landscape_python()

    @patch("charm.get_landscape_python", side_effect=FileNotFoundError("no venv"))
    def test_check_account_exists_propagates_missing_venv(self, _):
        """A missing venv fails loudly instead of looking like "no account"."""
        self.harness.set_leader(True)

        with self.assertRaises(FileNotFoundError):
            self.harness.charm._check_account_exists()

    @patch("charm.get_landscape_python", side_effect=FileNotFoundError("no venv"))
    def test_set_autoregistration_fails_without_venv(self, _):
        """A missing venv fails the hook rather than silently skipping."""
        self.harness.set_leader(True)
        self.harness.charm._stored.account_bootstrapped = True

        with self.assertRaises(FileNotFoundError):
            self.harness.charm._set_autoregistration()

    @patch("subprocess.run")
    def test_hash_id_databases(self, run_mock):
        event = Mock(spec_set=ActionEvent)

        self.harness.charm._hash_id_databases(event)

        run_mock.assert_called_once_with(
            ["sudo", "-u", "landscape", HASH_ID_DATABASES],
            check=True,
            text=True,
            env=ANY,
        )

    @patch("subprocess.run")
    def test_hash_id_databases_error(self, run_mock):
        event = Mock(spec_set=ActionEvent)
        run_mock.side_effect = CalledProcessError(127, "ouchie")

        self.harness.charm._hash_id_databases(event)

        run_mock.assert_called_once_with(
            ["sudo", "-u", "landscape", HASH_ID_DATABASES],
            check=True,
            text=True,
            env=ANY,
        )
        event.fail.assert_called_once()


class TestGetModifiedEnvVars(unittest.TestCase):
    """Tests for the workaround to patch the PYTHONPATH."""

    def test_removes_juju_python(self):
        """Removes any python paths that contain `juju`"""

        fake_syspath = [
            "/var/lib/juju/python3",
            "/usr/lib/python3",
            "/usr/lib/juju/python3.10",
        ]

        with patch("src.helpers.sys.path", fake_syspath):
            modified = get_modified_env_vars()["PYTHONPATH"]

        self.assertNotIn("/var/lib/juju/python3", modified)
        self.assertNotIn("/usr/lib/juju/python3.10", modified)
        self.assertIn("/usr/lib/python3", modified)


class TestOnUpgradeCharm:
    def test_upgrade_charm_calls_provide_requirements(
        self,
        haproxy_route_state,
    ):
        context = Context(LandscapeServerCharm)
        state = State(**haproxy_route_state)

        with patch.object(
            LandscapeServerCharm,
            "_provide_all_haproxy_route_requirements",
        ) as mock_provide:
            context.run(context.on.upgrade_charm(), state)

        assert mock_provide.call_count >= 1

    def test_upgrade_charm_closes_package_upload_port(self, haproxy_route_state):
        context = Context(LandscapeServerCharm)
        state = State(
            **haproxy_route_state,
            opened_ports={TCPPort(port=9100, protocol="tcp")},
        )

        state_out = context.run(context.on.upgrade_charm(), state)

        assert TCPPort(port=9100, protocol="tcp") not in state_out.opened_ports

    def test_upgrade_charm_refreshes_nrpe_checks(self, haproxy_route_state):
        context = Context(LandscapeServerCharm)
        nrpe = SubordinateRelation("nrpe-external-master")
        state = State(
            relations=[*haproxy_route_state["relations"], nrpe],
            networks=haproxy_route_state["networks"],
        )

        with patch.object(LandscapeServerCharm, "_update_nrpe_checks") as mock_update:
            context.run(context.on.upgrade_charm(), state)

        mock_update.assert_called_once()

    @pytest.mark.parametrize(
        "unit_files, expect_disabled",
        [
            ("landscape-package-upload.service enabled enabled\n", True),
            ("", False),
        ],
    )
    def test_upgrade_charm_disables_package_upload_service_if_installed(
        self, haproxy_route_state, unit_files, expect_disabled
    ):
        context = Context(LandscapeServerCharm)
        state = State(**haproxy_route_state)
        listing = Mock(stdout=unit_files)

        with (
            patch("charm.subprocess.run", return_value=listing) as mock_run,
            patch("charm.check_call") as mock_mask,
            patch("charm.service_stop") as mock_stop,
            patch("charm.service_disable") as mock_disable,
        ):
            context.run(context.on.upgrade_charm(), state)

        mock_run.assert_called_once_with(
            [
                "systemctl",
                "list-unit-files",
                "--no-legend",
                "landscape-package-upload.service",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        expected = [call("landscape-package-upload")] if expect_disabled else []
        expected_mask = (
            [call(["systemctl", "mask", "landscape-package-upload.service"])]
            if expect_disabled
            else []
        )
        assert mock_mask.call_args_list == expected_mask
        assert mock_stop.call_args_list == expected
        assert mock_disable.call_args_list == expected

    def test_upgrade_charm_fails_when_package_upload_listing_fails(
        self, haproxy_route_state
    ):
        context = Context(LandscapeServerCharm)
        state = State(**haproxy_route_state)

        with (
            patch(
                "charm.subprocess.run",
                side_effect=CalledProcessError(1, "systemctl list-unit-files"),
            ),
            patch("charm.service_stop") as mock_stop,
            patch("charm.service_disable") as mock_disable,
            pytest.raises(UncaughtCharmError),
        ):
            context.run(context.on.upgrade_charm(), state)

        mock_stop.assert_not_called()
        mock_disable.assert_not_called()

    def test_upgrade_charm_disables_even_if_stop_fails_then_fails_hook(
        self, haproxy_route_state, caplog
    ):
        context = Context(LandscapeServerCharm)
        state = State(**haproxy_route_state)
        listing = Mock(stdout="landscape-package-upload.service enabled enabled\n")

        with (
            patch("charm.subprocess.run", return_value=listing),
            patch("charm.check_call"),
            patch("charm.service_stop", side_effect=SystemdError("stop failed")),
            patch("charm.service_disable") as mock_disable,
            pytest.raises(UncaughtCharmError),
        ):
            context.run(context.on.upgrade_charm(), state)

        mock_disable.assert_called_once_with("landscape-package-upload")
        assert any(
            r.levelname == "ERROR" and "landscape-package-upload" in r.getMessage()
            for r in caplog.records
        )

    def test_upgrade_charm_runs_other_steps_before_failing(self, haproxy_route_state):
        context = Context(LandscapeServerCharm)
        state = State(**haproxy_route_state)
        listing = Mock(stdout="landscape-package-upload.service enabled enabled\n")

        with (
            patch("charm.subprocess.run", return_value=listing),
            patch("charm.check_call"),
            patch("charm.service_stop", side_effect=SystemdError("stop failed")),
            patch("charm.service_disable"),
            patch.object(
                LandscapeServerCharm, "_provide_all_haproxy_route_requirements"
            ) as mock_provide,
            pytest.raises(UncaughtCharmError),
        ):
            context.run(context.on.upgrade_charm(), state)

        mock_provide.assert_called()


def test_action_get_service_conf(monkeypatch):
    conf = {"stores": {"host": "localhost:5432", "user": "landscape"}}
    monkeypatch.setattr("charm.read_service_conf", lambda: conf)

    ctx = Context(LandscapeServerCharm)
    ctx.run(ctx.on.action("get-service-conf"), State())

    assert ctx.action_results is not None
    assert "config" in ctx.action_results
    assert json.loads(ctx.action_results["config"]) == conf


class TestGPGConfiguration:
    """Tests for GPG credential management via Juju secrets."""

    GPG_SECRET_ID = "secret:test-gpg-secret-id"
    PASSPHRASE = "my-test-passphrase"
    PRIVATE_KEY = (
        "-----BEGIN PGP PRIVATE KEY BLOCK-----\ntest"
        "\n-----END PGP PRIVATE KEY BLOCK-----"
    )
    GPG_HOME_DIR = GPG_HOME_DIR_DEFAULT
    GPG_PASSPHRASE_FILE = os.path.join(GPG_HOME_DIR_DEFAULT, "gpg-passphrase.txt")

    def _make_gpg_secret(self, secret_id=None):
        return Secret(
            id=secret_id or self.GPG_SECRET_ID,
            tracked_content={
                "gpg-passphrase": self.PASSPHRASE,
                "gpg-private-key": self.PRIVATE_KEY,
            },
        )

    def test_no_secret_configured_skips_gpg(self, replicas_network_state):
        """When gpg_secret_id is not set, _configure_gpg does nothing."""
        ctx = Context(LandscapeServerCharm)
        state_in = State(**replicas_network_state)

        with patch("charm.os.makedirs") as mock_makedirs:
            state_out = ctx.run(ctx.on.config_changed(), state_in)

        mock_makedirs.assert_not_called()
        assert not isinstance(state_out.unit_status, BlockedStatus)

    def test_secret_not_found_sets_blocked(self, replicas_network_state):
        """When the secret does not exist, the unit enters BlockedStatus."""
        ctx = Context(LandscapeServerCharm)
        state_in = State(
            **replicas_network_state,
            config={"gpg_secret_id": self.GPG_SECRET_ID},
        )

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert isinstance(state_out.unit_status, BlockedStatus)
        assert "not found" in state_out.unit_status.message

    def test_secret_missing_fields_sets_blocked(self, replicas_network_state):
        """When the secret exists but lacks required fields, BlockedStatus is set."""
        ctx = Context(LandscapeServerCharm)
        incomplete_secret = Secret(
            id=self.GPG_SECRET_ID,
            tracked_content={"gpg-passphrase": self.PASSPHRASE},
        )
        state_in = State(
            **replicas_network_state,
            config={"gpg_secret_id": self.GPG_SECRET_ID},
            secrets=[incomplete_secret],
        )

        state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert isinstance(state_out.unit_status, BlockedStatus)
        assert "missing required fields" in state_out.unit_status.message

    def test_gpg_import_failure_sets_blocked(self, replicas_network_state):
        """When gpg --import fails, BlockedStatus is set."""
        ctx = Context(LandscapeServerCharm)
        secret = self._make_gpg_secret()
        state_in = State(
            **replicas_network_state,
            config={"gpg_secret_id": self.GPG_SECRET_ID},
            secrets=[secret],
        )
        mock_landscape = Mock()
        mock_landscape.pw_uid = 1000
        mock_landscape.pw_gid = 1001

        with (
            patch("charm.os.makedirs"),
            patch("charm.os.umask", return_value=0o022),
            patch("charm.user_exists", return_value=mock_landscape),
            patch("charm.subprocess.run") as mock_run,
            patch("builtins.open", mock_open()),
        ):
            mock_run.side_effect = subprocess.CalledProcessError(
                1, "gpg", stderr="bad key"
            )
            state_out = ctx.run(ctx.on.config_changed(), state_in)

        assert isinstance(state_out.unit_status, BlockedStatus)
        assert "Failed to import GPG key" in state_out.unit_status.message

    def test_gpg_configured_successfully(self, replicas_network_state):
        """When credentials are valid, files are written with correct permissions."""
        ctx = Context(LandscapeServerCharm)
        secret = self._make_gpg_secret()
        state_in = State(
            **replicas_network_state,
            config={"gpg_secret_id": self.GPG_SECRET_ID},
            secrets=[secret],
        )
        mock_landscape = Mock()
        mock_landscape.pw_uid = 1000
        mock_landscape.pw_gid = 1001

        with (
            patch("charm.os.makedirs") as mock_makedirs,
            patch("charm.os.umask", return_value=0o022) as mock_umask,
            patch("charm.user_exists", return_value=mock_landscape),
            patch("charm.subprocess.run") as mock_run,
            patch("charm.update_service_conf") as mock_update_service_conf,
            patch("builtins.open", mock_open()) as mock_file,
        ):
            mock_run.return_value = subprocess.CompletedProcess([], 0)
            ctx.run(ctx.on.config_changed(), state_in)

        mock_makedirs.assert_called_once_with(
            self.GPG_HOME_DIR, mode=0o700, exist_ok=True
        )
        mock_umask.assert_any_call(0o177)
        mock_file.assert_any_call(self.GPG_PASSPHRASE_FILE, "w")
        mock_run.assert_called_once_with(
            [
                "gpg",
                "--homedir",
                self.GPG_HOME_DIR,
                "--batch",
                "--passphrase-file",
                self.GPG_PASSPHRASE_FILE,
                "--import",
            ],
            input=self.PRIVATE_KEY,
            check=True,
            text=True,
            capture_output=True,
        )
        expected_gpg_conf = {
            section: {
                "gpg-home-path": self.GPG_HOME_DIR,
                "gpg-passphrase-path": self.GPG_PASSPHRASE_FILE,
            }
            for section in GPG_SERVICE_CONF_SECTIONS
        }
        mock_update_service_conf.assert_any_call(expected_gpg_conf)

    def test_secret_changed_ignores_different_secret(self, replicas_network_state):
        """secret-changed for an unrelated secret ID is ignored."""
        ctx = Context(LandscapeServerCharm)
        other_secret = Secret(
            id="secret:other-secret-id",
            tracked_content={"key": "value"},
        )
        state_in = State(
            **replicas_network_state,
            config={"gpg_secret_id": self.GPG_SECRET_ID},
            secrets=[other_secret],
        )

        with patch("charm.os.makedirs") as mock_makedirs:
            ctx.run(ctx.on.secret_changed(other_secret), state_in)

        mock_makedirs.assert_not_called()

    def test_secret_changed_reconfigures_gpg(self, replicas_network_state):
        """secret-changed for the GPG secret triggers reconfiguration."""
        ctx = Context(LandscapeServerCharm)
        secret = self._make_gpg_secret()
        state_in = State(
            **replicas_network_state,
            config={"gpg_secret_id": self.GPG_SECRET_ID},
            secrets=[secret],
        )
        mock_landscape = Mock()
        mock_landscape.pw_uid = 1000
        mock_landscape.pw_gid = 1001

        with (
            patch("charm.os.makedirs"),
            patch("charm.os.umask", return_value=0o022),
            patch("charm.user_exists", return_value=mock_landscape),
            patch("charm.subprocess.run") as mock_run,
            patch("charm.update_service_conf"),
            patch("builtins.open", mock_open()),
        ):
            mock_run.return_value = subprocess.CompletedProcess([], 0)
            ctx.run(ctx.on.secret_changed(secret), state_in)

        mock_run.assert_called_once_with(
            [
                "gpg",
                "--homedir",
                self.GPG_HOME_DIR,
                "--batch",
                "--passphrase-file",
                self.GPG_PASSPHRASE_FILE,
                "--import",
            ],
            input=self.PRIVATE_KEY,
            check=True,
            text=True,
            capture_output=True,
        )


class TestSmtpIntegration(unittest.TestCase):
    def setUp(self):
        self.harness = Harness(LandscapeServerCharm)
        self.harness.begin()
        self.harness.charm._configure_smtp = Mock()

    def tearDown(self):
        self.harness.cleanup()

    def _make_event(self, relation_data):
        event = Mock()
        self.harness.charm.smtp.get_relation_data_from_relation = Mock(
            return_value=relation_data
        )
        return event

    def _make_relation_data(
        self,
        host,
        port,
        user=None,
        password=None,
        transport_security=TransportSecurity.STARTTLS,
    ):
        data = Mock()
        data.host = host
        data.port = port
        data.user = user
        data.password = password
        data.transport_security = transport_security
        return data

    def test_smtp_data_available_no_credentials_calls_configure_smtp(self):
        event = self._make_event(self._make_relation_data("smtp.example.com", 587))

        self.harness.charm._on_smtp_data_available(event)

        self.harness.charm._configure_smtp.assert_called_once_with(
            "[smtp.example.com]:587", TransportSecurity.STARTTLS, False
        )

    def test_smtp_data_available_no_port(self):
        event = self._make_event(self._make_relation_data("smtp.example.com", None))

        self.harness.charm._on_smtp_data_available(event)

        self.harness.charm._configure_smtp.assert_called_once_with(
            "[smtp.example.com]", TransportSecurity.STARTTLS, False
        )

    def test_smtp_data_available_writes_sasl_passwd(self):
        event = self._make_event(
            self._make_relation_data("smtp.example.com", 587, "myuser", "secret")
        )

        with TemporaryDirectory() as tmpdir:
            sasl_passwd_path = os.path.join(tmpdir, "sasl_passwd")
            with patch.multiple(
                "charm",
                POSTFIX_SASL_PASSWD=sasl_passwd_path,
                check_call=DEFAULT,
            ) as mocks:
                self.harness.charm._on_smtp_data_available(event)

            with open(sasl_passwd_path) as f:
                content = f.read()
            file_mode = oct(os.stat(sasl_passwd_path).st_mode & 0o777)

        self.assertEqual(content, "[smtp.example.com]:587 myuser:secret\n")
        self.assertEqual(file_mode, oct(0o600))
        mocks["check_call"].assert_called_once_with(["postmap", sasl_passwd_path])

    def test_smtp_data_available_password_id_resolved(self):
        """Credentials provided via Juju secret (password_id) are written correctly."""
        event = self._make_event(
            self._make_relation_data(
                "smtp.example.com", 587, "myuser", "resolved-secret"
            )
        )

        with TemporaryDirectory() as tmpdir:
            sasl_passwd_path = os.path.join(tmpdir, "sasl_passwd")
            with patch.multiple(
                "charm",
                POSTFIX_SASL_PASSWD=sasl_passwd_path,
                check_call=DEFAULT,
            ):
                self.harness.charm._on_smtp_data_available(event)

            with open(sasl_passwd_path) as f:
                content = f.read()

        self.assertIn("resolved-secret", content)

    def test_smtp_data_available_no_sasl_passwd_when_no_credentials(self):
        event = self._make_event(self._make_relation_data("smtp.example.com", 587))

        with TemporaryDirectory() as tmpdir:
            sasl_passwd_path = os.path.join(tmpdir, "sasl_passwd")
            with patch.multiple(
                "charm",
                POSTFIX_SASL_PASSWD=sasl_passwd_path,
                check_call=DEFAULT,
            ) as mocks:
                self.harness.charm._on_smtp_data_available(event)

        self.assertFalse(os.path.exists(sasl_passwd_path))
        mocks["check_call"].assert_not_called()

    def test_smtp_data_available_clears_stale_sasl_files_when_credentials_removed(self):
        """Stale sasl files are deleted when credentials are no longer present."""
        event = self._make_event(self._make_relation_data("smtp.example.com", 587))

        with TemporaryDirectory() as tmpdir:
            sasl_passwd_path = os.path.join(tmpdir, "sasl_passwd")
            sasl_db_path = sasl_passwd_path + ".db"
            open(sasl_passwd_path, "w").close()
            open(sasl_db_path, "w").close()

            with patch.multiple(
                "charm",
                POSTFIX_SASL_PASSWD=sasl_passwd_path,
                check_call=DEFAULT,
            ):
                self.harness.charm._on_smtp_data_available(event)

        self.assertFalse(os.path.exists(sasl_passwd_path))
        self.assertFalse(os.path.exists(sasl_db_path))

    def test_smtp_relation_broken_clears_sasl_files(self):
        """Sasl files are removed when the smtp relation is broken."""
        with TemporaryDirectory() as tmpdir:
            sasl_passwd_path = os.path.join(tmpdir, "sasl_passwd")
            sasl_db_path = sasl_passwd_path + ".db"
            open(sasl_passwd_path, "w").close()
            open(sasl_db_path, "w").close()

            with patch("charm.POSTFIX_SASL_PASSWD", sasl_passwd_path):
                self.harness.charm._on_smtp_relation_broken(Mock())

        self.assertFalse(os.path.exists(sasl_passwd_path))
        self.assertFalse(os.path.exists(sasl_db_path))

    def test_smtp_relation_broken_tolerates_missing_files(self):
        """_on_smtp_relation_broken does not raise if sasl files don't exist."""
        with patch("charm.POSTFIX_SASL_PASSWD", "/nonexistent/sasl_passwd"):
            self.harness.charm._on_smtp_relation_broken(Mock())


_not_running = StoredState(
    owner_path="LandscapeServerCharm", content={"running": False}
)


class TestSchemaFlags:
    """Tests for _schema_supports_flag and the flag-gating in _migrate_schema_bootstrap
    and the migrate-schema action."""

    # --- _schema_supports_flag ---

    def test_schema_supports_flag_returns_true_when_present(self):
        ctx = Context(LandscapeServerCharm)
        with ctx(ctx.on.start(), State()) as manager:
            with patch("charm.subprocess.run") as mock_run:
                mock_run.return_value = Mock(
                    stdout="usage: schema [--allow-connections] [--db-owner-role ROLE]",
                    stderr="",
                )
                assert manager.charm._schema_supports_flag("--allow-connections")
                assert manager.charm._schema_supports_flag("--db-owner-role")

    def test_schema_supports_flag_returns_false_when_absent(self):
        ctx = Context(LandscapeServerCharm)
        with ctx(ctx.on.start(), State()) as manager:
            with patch("charm.subprocess.run") as mock_run:
                mock_run.return_value = Mock(
                    stdout="usage: schema [--bootstrap]",
                    stderr="",
                )
                assert not manager.charm._schema_supports_flag("--allow-connections")
                assert not manager.charm._schema_supports_flag("--db-owner-role")

    def test_schema_supports_flag_returns_false_on_missing_script(self):
        ctx = Context(LandscapeServerCharm)
        with ctx(ctx.on.start(), State()) as manager:
            with patch("charm.subprocess.run", side_effect=OSError("No such file")):
                assert not manager.charm._schema_supports_flag("--allow-connections")
                assert not manager.charm._schema_supports_flag("--db-owner-role")

    # --- _migrate_schema_bootstrap flag gating ---

    @patch("charm.get_modified_env_vars", return_value={"PATH": "/usr/bin"})
    def test_migrate_schema_bootstrap_owner_role_flag(self, _get_env):
        ctx = Context(LandscapeServerCharm)
        with ctx(ctx.on.start(), State()) as manager:
            with (
                patch("charm.check_call") as check_call_mock,
                patch.object(manager.charm, "_bootstrap_account"),
                patch.object(manager.charm, "_set_autoregistration"),
                patch.object(manager.charm, "_schema_supports_flag", return_value=True),
            ):
                result = manager.charm._migrate_schema_bootstrap("charmed_dba")

        check_call_mock.assert_called_once_with(
            [SCHEMA_SCRIPT, "--bootstrap", "--db-owner-role", "charmed_dba"],
            env={"PATH": "/usr/bin"},
        )
        assert result is True

    # --- migrate-schema action ---

    def test_action_migrate_schema_no_allow_connections_when_not_supported(self):
        ctx = Context(LandscapeServerCharm)
        state = State(
            unit_status=MaintenanceStatus("paused"),
            stored_states=[_not_running],
        )

        with (
            patch("subprocess.run") as run_mock,
            patch.object(
                LandscapeServerCharm, "_schema_supports_flag", return_value=False
            ),
        ):
            ctx.run(ctx.on.action("migrate-schema"), state)

        run_mock.assert_called_once_with(
            [SCHEMA_SCRIPT], check=True, text=True, env=ANY
        )

    def test_action_migrate_schema_allow_connections_when_supported(self):
        ctx = Context(LandscapeServerCharm)
        state = State(
            unit_status=MaintenanceStatus("paused"),
            stored_states=[_not_running],
        )

        with (
            patch("subprocess.run") as run_mock,
            patch.object(
                LandscapeServerCharm, "_schema_supports_flag", return_value=True
            ),
        ):
            ctx.run(
                ctx.on.action("migrate-schema", params={"allow-connections": True}),
                state,
            )

        run_mock.assert_called_once_with(
            [SCHEMA_SCRIPT, "--allow-connections"], check=True, text=True, env=ANY
        )

    def test_action_migrate_schema_blocks_on_error(self):
        ctx = Context(LandscapeServerCharm)
        state = State(
            unit_status=MaintenanceStatus("paused"),
            stored_states=[_not_running],
        )

        with (
            patch(
                "subprocess.run",
                side_effect=CalledProcessError(1, SCHEMA_SCRIPT),
            ),
            patch.object(
                LandscapeServerCharm, "_schema_supports_flag", return_value=False
            ),
            pytest.raises(ActionFailed),
        ):
            ctx.run(ctx.on.action("migrate-schema"), state)

        assert isinstance(ctx.action_results, dict) or ctx.action_results is None


class TestPackageInstall:
    def test_install_only_landscape_server(self):
        """
        When passing `min_install=true` and running in standalone mode,
        only the landscape-server package is installed.
        """
        ctx = Context(LandscapeServerCharm)
        state = State(
            unit_status=MaintenanceStatus(),
            config={
                "min_install": True,
                "deployment_mode": "standalone",
            },
        )

        with (
            patch("charm.apt", spec_set=apt),
            patch("charm.check_call") as check_mock,
            patch("charm.prepend_default_settings"),
            patch("charm.update_service_conf"),
        ):
            ctx.run(ctx.on.install(), state)

        check_mock_call_args = [c.args[0] for c in check_mock.call_args_list]
        assert [
            "apt-get",
            "install",
            "--no-install-recommends",
            "-y",
            LANDSCAPE_SERVER,
        ] in check_mock_call_args
        assert ["apt-mark", "hold", LANDSCAPE_SERVER] in check_mock_call_args
        assert ["apt-mark", "hold", LANDSCAPE_HOSTED] not in check_mock_call_args
        assert ["apt-mark", "hold", LANDSCAPE_HASH_IDS] not in check_mock_call_args

    def test_install_landscape_server_hashids(self):
        """
        When passing `min_install=false` and running in standalone mode,
        the landscape-server and landscape-hashids packages are installed.
        """
        ctx = Context(LandscapeServerCharm)
        state = State(
            unit_status=MaintenanceStatus(),
            config={
                "min_install": False,
                "deployment_mode": "standalone",
            },
        )

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_mock,
            patch("charm.prepend_default_settings"),
            patch("charm.update_service_conf"),
        ):
            apt_mock.add_package.return_value = None
            ctx.run(ctx.on.install(), state)

        apt_mock.add_package.assert_called_once_with(
            [LANDSCAPE_SERVER, LANDSCAPE_HASH_IDS], update_cache=True
        )

        check_mock_call_args = [c.args[0] for c in check_mock.call_args_list]
        assert ["apt-mark", "hold", LANDSCAPE_SERVER] in check_mock_call_args
        assert ["apt-mark", "hold", LANDSCAPE_HOSTED] not in check_mock_call_args
        assert ["apt-mark", "hold", LANDSCAPE_HASH_IDS] in check_mock_call_args

    def test_install_landscape_server_hashids_hosted(self):
        """
        When passing `min_install=false` and running in SaaS mode,
        all three packages are installed.
        """
        ctx = Context(LandscapeServerCharm)
        state = State(
            unit_status=MaintenanceStatus(),
            config={
                "min_install": False,
                "deployment_mode": "saas",
            },
        )

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call") as check_mock,
            patch("charm.prepend_default_settings"),
            patch("charm.update_service_conf"),
        ):
            apt_mock.add_package.return_value = None
            ctx.run(ctx.on.install(), state)

        apt_mock.add_package.assert_called_once_with(
            [LANDSCAPE_SERVER, LANDSCAPE_HASH_IDS, LANDSCAPE_HOSTED],
            update_cache=True,
        )

        check_mock_call_args = [c.args[0] for c in check_mock.call_args_list]
        assert ["apt-mark", "hold", LANDSCAPE_SERVER] in check_mock_call_args
        assert ["apt-mark", "hold", LANDSCAPE_HOSTED] in check_mock_call_args
        assert ["apt-mark", "hold", LANDSCAPE_HASH_IDS] in check_mock_call_args

    def test_install_landscape_server_hosted_min_install_blocked(self):
        """
        min_install=True with a non-standalone deployment_mode is a config error
        since landscape-hosted depends on landscape-hashids.
        """
        ctx = Context(LandscapeServerCharm)
        state = State(
            unit_status=MaintenanceStatus(),
            config={
                "min_install": True,
                "deployment_mode": "saas",
            },
        )

        with (
            patch("charm.apt", spec_set=apt) as apt_mock,
            patch("charm.check_call"),
            patch("charm.prepend_default_settings"),
            patch("charm.update_service_conf"),
            ctx(ctx.on.install(), state) as mgr,
        ):
            apt_mock.add_package.return_value = None
            assert isinstance(mgr.charm.unit.status, BlockedStatus)
