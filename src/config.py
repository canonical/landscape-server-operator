"""
Configuration for the Landscape charm.
"""

from collections import Counter
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
import re
from typing import Any

from charms.haproxy.v2.haproxy_route import (
    HAPROXY_CONFIG_INVALID_CHARACTERS,
    valid_domain_with_wildcard,
)
from pydantic import BaseModel, Field, field_validator, model_validator
import yaml


class RedirectHTTPS(str, Enum):
    """
    Keywords to specify which HTTP routes should be redirected to HTTPS.
    """

    ALL = "all"
    NONE = "none"
    DEFAULT = "default"


class HealthCheck(BaseModel):
    """
    HAProxy health check settings for a single haproxy-route.
    """

    path: str | None = None
    interval: int = Field(ge=1)
    rise: int = Field(ge=1)
    fall: int = Field(ge=1)

    @field_validator("path")
    @classmethod
    def path_is_valid(cls, v: str | None):
        if v is None or not v.strip():
            return None
        v = v.strip()
        if not v.startswith("/"):
            raise ValueError(
                f"health check path {v!r} is invalid. Paths must start with '/'."
            )
        if invalid := set(v) & set(HAPROXY_CONFIG_INVALID_CHARACTERS):
            raise ValueError(
                f"health check path {v!r} is invalid. It contains characters "
                f"HAProxy does not accept: {sorted(invalid)!r}."
            )
        return v

    def route_kwargs(self) -> dict[str, Any]:
        """
        The haproxy-route health check arguments, or an empty mapping when no
        path is configured (which disables the health check).
        """
        if not self.path:
            return {}
        return {
            "check_path": self.path,
            "check_interval": self.interval,
            "check_rise": self.rise,
            "check_fall": self.fall,
        }


class HAProxyHealthChecks(BaseModel):
    """
    Health check settings for each haproxy-route.
    """

    appserver: HealthCheck
    pingserver: HealthCheck
    message_server: HealthCheck
    api: HealthCheck
    package_upload: HealthCheck
    repository: HealthCheck


class Timeouts(BaseModel):
    """
    HAProxy timeouts, in seconds, for a single haproxy-route.
    """

    connect: int = Field(ge=1)
    queue: int = Field(ge=1)
    server: int = Field(ge=1)

    def route_kwargs(self) -> dict[str, int]:
        return {
            "connect_timeout": self.connect,
            "queue_timeout": self.queue,
            "server_timeout": self.server,
        }


class HAProxyTimeouts(BaseModel):
    """
    Timeouts for each haproxy-route.
    """

    appserver: Timeouts
    pingserver: Timeouts
    message_server: Timeouts
    api: Timeouts
    package_upload: Timeouts
    repository: Timeouts


class LandscapeCharmConfiguration(BaseModel):
    """
    `landscape-server` charm configuration.
    """

    landscape_ppa: str
    landscape_ppa_key: str

    @property
    def landscape_ppas(self) -> list[str]:
        return [p.strip() for p in self.landscape_ppa.split(",") if p.strip()]

    worker_counts: int
    license_file: str | None = None
    openid_provider_url: str | None = None
    openid_logout_url: str | None = None
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_logout_url: str | None = None
    root_url: str | None = None
    additional_hostnames: list[str] = Field(default_factory=list)
    system_email: str | None = None
    admin_email: str | None = None
    admin_name: str | None = None
    admin_password: str | None = None
    registration_key: str | None = None
    ssl_cert: str = "DEFAULT"
    ssl_key: str = ""
    http_proxy: str | None = None
    https_proxy: str | None = None
    no_proxy: str | None = None
    site_name: str
    nagios_context: str | None = None
    nagios_servicegroups: str | None = None
    db_host: str | None = None
    db_landscape_password: str | None = None
    db_port: str | None = None
    db_schema_user: str | None = None
    db_schema_password: str | None = None
    deployment_mode: str
    analytics_id: str | None = None
    additional_service_config: str | None = None
    secret_token: str | None = None
    cookie_encryption_key: str | None = None
    gpg_secret_id: str | None = None
    min_install: bool
    prometheus_scrape_interval: str
    autoregistration: bool
    redirect_https: RedirectHTTPS
    enable_hostagent_messenger: bool
    enable_ubuntu_installer_attach: bool
    max_global_haproxy_connections: int
    haproxy_health_checks: HAProxyHealthChecks
    haproxy_timeouts: HAProxyTimeouts
    appserver_base_port: int
    pingserver_base_port: int
    message_server_base_port: int
    api_base_port: int
    package_upload_base_port: int
    hostagent_server_base_port: int
    ubuntu_installer_attach_base_port: int
    landscape_snap_channel: str
    outbox_snap_channel: str
    demo_data: bool = False
    bootstrap_schema_override_args: str | None = None
    landscape_install_source: str

    @property
    def bootstrap_schema_override_args_list(self) -> list[str]:
        if not self.bootstrap_schema_override_args:
            return []
        return [
            arg.strip()
            for arg in self.bootstrap_schema_override_args.split(",")
            if arg.strip()
        ]

    @field_validator("additional_hostnames", mode="before")
    @classmethod
    def additional_hostnames_are_domains(cls, v: Any) -> list[str]:
        """
        Parse the comma-separated `additional_hostnames` option into a list of
        hostnames, each of which must be a valid domain, optionally with a
        leading `*.` wildcard label.
        """
        if v is None:
            return []
        if isinstance(v, str):
            v = v.split(",")
        hostnames = [h.strip() for h in v if h and h.strip()]
        for hostname in hostnames:
            try:
                valid_domain_with_wildcard(hostname)
            except ValueError:
                raise ValueError(
                    f"additional_hostnames entry {hostname!r} is not a valid "
                    "hostname. Use a domain name such as 'landscape.example.com' "
                    "or a wildcard such as '*.example.com'."
                ) from None
        return hostnames

    @field_validator("deployment_mode")
    @classmethod
    def deployment_mode_safe_chars(cls, v):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", v):
            raise ValueError(
                f"deployment_mode {v!r} contains invalid characters. "
                "Only letters, numbers, hyphens, and underscores are allowed."
            )

        return v

    @model_validator(mode="before")
    @classmethod
    def fold_haproxy_health_checks(cls, data: Any):
        """
        Group the flat `haproxy_<service>_health_check_<setting>` charm options
        into `haproxy_health_checks`.
        """
        if not isinstance(data, Mapping) or "haproxy_health_checks" in data:
            return data

        data = dict(data)
        data["haproxy_health_checks"] = {
            service: {
                setting: data.pop(f"haproxy_{service}_health_check_{setting}", None)
                for setting in HealthCheck.model_fields
            }
            for service in HAProxyHealthChecks.model_fields
        }
        return data

    @model_validator(mode="before")
    @classmethod
    def fold_haproxy_timeouts(cls, data: Any):
        """
        Group the flat `haproxy_<service>_<kind>_timeout` charm options into
        `haproxy_timeouts`.
        """
        if not isinstance(data, Mapping) or "haproxy_timeouts" in data:
            return data

        data = dict(data)
        data["haproxy_timeouts"] = {
            service: {
                kind: data.pop(f"haproxy_{service}_{kind}_timeout", None)
                for kind in Timeouts.model_fields
            }
            for service in HAProxyTimeouts.model_fields
        }
        return data

    @field_validator("analytics_id")
    @classmethod
    def analytics_id_safe_chars(cls, v: str | None):
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", v):
            raise ValueError(
                f"analytics_id {v!r} contains invalid characters. "
                "Only letters, numbers, dots, hyphens, and underscores are allowed."
            )
        return v

    @model_validator(mode="after")
    def openid_oidc_exclusive(self):
        OPENID_CONFIGS = (
            "openid_provider_url",
            "openid_logout_url",
        )
        OIDC_CONFIGS = (
            "oidc_issuer",
            "oidc_client_id",
            "oidc_client_secret",
            "oidc_logout_url",
        )

        openid = self.model_dump(include=set(OPENID_CONFIGS))
        oidc = self.model_dump(include=set(OIDC_CONFIGS))

        if any(openid.values()) and any(oidc.values()):
            raise ValueError(
                "OpenID and OIDC configurations are mutually exclusive. "
                f"Received OpenID configuration: {openid} and "
                f"OIDC configuration: {oidc}."
            )
        return self

    @model_validator(mode="after")
    def openid_minimum_fields(self):
        """
        If using either `openid_provider_url` or `openid_logout_url`, must provide both.
        """
        required_configs = ("openid_provider_url", "openid_logout_url")
        fields = self.model_dump(include=set(required_configs))

        if any(fields.values()) and not all(fields.values()):
            raise ValueError(
                f"When using OpenID, must provide all of {required_configs}. "
                f"Got {fields}."
            )
        return self

    @model_validator(mode="after")
    def check_deployment_mode_min_install(self):
        """min_install is only valid with standalone deployments."""
        if self.min_install and self.deployment_mode != "standalone":
            raise ValueError(
                f"min_install=True is not compatible with "
                f"deployment_mode={self.deployment_mode!r}."
            )
        return self

    @model_validator(mode="after")
    def haproxy_backend_port_validation(self):
        base_ports_with_workers = (
            "appserver_base_port",
            "pingserver_base_port",
            "message_server_base_port",
            "api_base_port",
        )
        base_ports_without_workers = (
            "package_upload_base_port",
            "hostagent_server_base_port",
            "ubuntu_installer_attach_base_port",
        )
        worker_counts = self.worker_counts
        ports_used = []
        for service in base_ports_with_workers:
            val = getattr(self, service)
            ports_used += list(range(val, val + worker_counts))
        ports_used += [getattr(self, service) for service in base_ports_without_workers]
        overused_ports = [
            port for port, count in Counter(ports_used).items() if count > 1
        ]
        if overused_ports:
            raise ValueError(
                "Configured service base ports and worker counts lead to overuse of "
                f"the following ports: {', '.join(map(str, overused_ports))}"
            )

        return self

    @field_validator("landscape_install_source")
    @classmethod
    def validate_install_source(cls, v):
        if v not in ("deb", "snap"):
            raise ValueError(
                f"landscape_install_source must be 'deb' or 'snap', got {v!r}."
            )
        return v

    @model_validator(mode="after")
    def snap_only_standalone(self):
        if (
            self.landscape_install_source == "snap"
            and self.deployment_mode != "standalone"
        ):
            raise ValueError(
                "landscape_install_source='snap' is only supported with "
                f"deployment_mode='standalone', got {self.deployment_mode!r}."
            )
        return self

    @model_validator(mode="after")
    def oidc_minimum_fields(self):
        """
        If providing any of `oidc_issuer`, `oidc_client_id`, or `oidc_client_secret`,
        must provide all three.
        """
        required_configs = ("oidc_issuer", "oidc_client_id", "oidc_client_secret")
        fields = self.model_dump(include=set(required_configs))

        if any(fields.values()) and not all(fields.values()):
            raise ValueError(
                f"When using OIDC, must provide all of {required_configs}. "
                f"Got {fields}."
            )
        return self


def get_config_defaults() -> dict[str, Any]:
    """
    Get the `config.yaml`-defined configuration defaults for the charm.
    """
    config_file = Path(__file__).parent.parent / "config.yaml"
    assert config_file.exists(), f"Could not find config.yaml at {config_file}"

    with open(config_file) as f:
        raw = yaml.safe_load(f)

    configs = raw["options"]
    return {key: configs[key]["default"] for key in configs}


DEFAULT_CONFIGURATION = LandscapeCharmConfiguration.model_validate(
    get_config_defaults()
)
"""
A `LandscapeCharmConfiguration` populated with the defaults, for use as a fallback
when the charm is deployed with invalid configuration.
"""
