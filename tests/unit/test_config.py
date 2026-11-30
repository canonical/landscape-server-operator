from pydantic import ValidationError
import pytest

from src.config import (
    DEFAULT_CONFIGURATION,
    get_config_defaults,
    LandscapeCharmConfiguration,
    RedirectHTTPS,
)


def test_defaults():
    """
    Get a default configuration.
    """

    config = DEFAULT_CONFIGURATION

    assert config.landscape_ppa == "ppa:landscape/self-hosted-26.04"
    assert config.landscape_ppa_key == ""
    assert config.worker_counts == 2
    assert config.license_file is None

    assert config.openid_provider_url is None
    assert config.openid_logout_url is None
    assert config.oidc_issuer is None
    assert config.oidc_client_id is None
    assert config.oidc_logout_url is None

    assert config.root_url is None
    assert config.additional_hostnames == []
    assert config.system_email is None
    assert config.admin_email is None
    assert config.admin_name is None
    assert config.admin_password is None
    assert config.registration_key is None

    assert config.http_proxy is None
    assert config.https_proxy is None
    assert config.no_proxy is None

    assert config.site_name == "juju"

    assert config.nagios_context == "juju"
    assert config.nagios_servicegroups is None

    assert config.db_host is None
    assert config.db_landscape_password is None
    assert config.db_port is None
    assert config.db_schema_user is None
    assert config.db_schema_password is None

    assert config.deployment_mode == "standalone"
    assert config.additional_service_config is None
    assert config.secret_token is None
    assert config.cookie_encryption_key is None
    assert not config.min_install
    assert config.prometheus_scrape_interval == "1m"
    assert not config.autoregistration
    assert config.redirect_https == RedirectHTTPS.DEFAULT.value

    assert not config.enable_hostagent_messenger
    assert not config.enable_ubuntu_installer_attach
    assert config.max_global_haproxy_connections == 4096

    assert config.haproxy_health_checks.appserver.path == "/about"
    assert config.haproxy_health_checks.pingserver.path == "/ping"
    assert config.haproxy_health_checks.message_server.path == "/message-system"
    assert config.haproxy_health_checks.api.path == "/api/about"
    assert config.haproxy_health_checks.package_upload.path == "/upload"
    assert config.haproxy_health_checks.repository.path is None
    assert config.haproxy_health_checks.appserver.interval == 2
    assert config.haproxy_health_checks.appserver.rise == 2
    assert config.haproxy_health_checks.appserver.fall == 3

    assert config.appserver_base_port == 8080
    assert config.pingserver_base_port == 8070
    assert config.message_server_base_port == 8090
    assert config.api_base_port == 9080
    assert config.package_upload_base_port == 9100
    assert config.hostagent_server_base_port == 50052
    assert config.ubuntu_installer_attach_base_port == 53354
    assert config.gpg_secret_id is None
    assert config.bootstrap_schema_override_args is None
    assert config.landscape_install_source == "deb"
    assert config.landscape_snap_channel == "latest/edge"


def test_install_source_must_be_deb_or_snap():
    defaults = get_config_defaults()
    defaults["landscape_install_source"] = "ppa"
    with pytest.raises(ValidationError, match="must be 'deb' or 'snap'"):
        LandscapeCharmConfiguration(**defaults)


def test_snap_install_source_requires_standalone():
    defaults = get_config_defaults()
    defaults["landscape_install_source"] = "snap"
    defaults["deployment_mode"] = "prod"
    with pytest.raises(ValidationError, match="only supported"):
        LandscapeCharmConfiguration(**defaults)


@pytest.mark.parametrize(
    "openid_parameter",
    ["openid_provider_url", "openid_logout_url"],
)
def test_openid_oidc_exlusive_openid(openid_parameter):
    """
    If OIDC is configured, cannot configure OpenID.
    """
    defaults = get_config_defaults()
    defaults["oidc_issuer"] = "https://oidc-issuer.test"
    defaults[openid_parameter] = "https://some-url.test"
    with pytest.raises(ValidationError, match="mutually exclusive"):
        LandscapeCharmConfiguration(**defaults)


@pytest.mark.parametrize(
    "oidc_parameter",
    ["oidc_issuer", "oidc_client_id", "oidc_client_secret", "oidc_logout_url"],
)
def test_openid_oidc_exlusive_oidc(oidc_parameter):
    """
    If OpenID is configured, cannot configure OIDC.
    """
    defaults = get_config_defaults()
    defaults["openid_provider_url"] = "https://open-provider.test"
    defaults[oidc_parameter] = "https://some-url.test"
    with pytest.raises(ValidationError, match="mutually exclusive"):
        LandscapeCharmConfiguration(**defaults)


@pytest.mark.parametrize(
    "openid_provider_url,openid_logout_url,valid",
    [
        ("https://some-url.test", "https://some-url.test", True),
        (None, "https://some-url.test", False),
        ("https://some-url.test", None, False),
        (None, None, True),
    ],
)
def test_openid_minimum_fields(openid_provider_url, openid_logout_url, valid):
    """
    OpenID requires both `openid_provider_url` and `openid_logout_url` if either
    are provided.
    """
    defaults = get_config_defaults()
    defaults["openid_provider_url"] = openid_provider_url
    defaults["openid_logout_url"] = openid_logout_url

    if not valid:
        with pytest.raises(ValidationError):
            LandscapeCharmConfiguration(**defaults)
    else:
        LandscapeCharmConfiguration(**defaults)


@pytest.mark.parametrize(
    "oidc_issuer,oidc_client_id,oidc_client_secret,oidc_logout_url,valid",
    [
        ("https://login.test", "clientid", "clientsecret", "https://logout.test", True),
        (None, "clientid", "clientsecret", "https://logout.test", False),
        ("https://login.test", None, "clientsecret", "https://logout.test", False),
        ("https://login.test", "clientid", None, "https://logout.test", False),
        ("https://login.test", "clientid", "clientsecret", None, True),
        ("https://login.test", None, None, None, False),
        (None, None, None, None, True),
    ],
)
def test_oidc_minimum_fields(
    oidc_issuer, oidc_client_id, oidc_client_secret, oidc_logout_url, valid
):
    """
    OIDC requires all of `oidc_issuer`, `oidc_client_id`, `oidc_client_secret`. The
    `oidc_logout_url` is optional.
    """
    defaults = get_config_defaults()
    defaults["oidc_issuer"] = oidc_issuer
    defaults["oidc_client_id"] = oidc_client_id
    defaults["oidc_client_secret"] = oidc_client_secret
    defaults["oidc_logout_url"] = oidc_logout_url

    if not valid:
        with pytest.raises(ValidationError):
            LandscapeCharmConfiguration(**defaults)
    else:
        LandscapeCharmConfiguration(**defaults)


def test_port_collision_from_workers_detected():
    defaults = get_config_defaults()
    defaults["worker_counts"] = 11

    with pytest.raises(ValidationError) as context:
        LandscapeCharmConfiguration(**defaults)

    error_message = (
        "Configured service base ports and worker counts lead to overuse of the "
        "following ports"
    )

    assert error_message in str(context.value)


def test_port_collision_from_config_detected():
    defaults = get_config_defaults()
    defaults["worker_counts"] = 1
    defaults["appserver_base_port"] = 9999
    defaults["api_base_port"] = 9999

    with pytest.raises(ValidationError) as context:
        LandscapeCharmConfiguration(**defaults)

    error_message = (
        "Configured service base ports and worker counts lead to overuse of the "
        "following ports"
    )

    assert error_message in str(context.value)


def test_valid_custom_ports():
    defaults = get_config_defaults()

    defaults["appserver_base_port"] = 50_000
    defaults["pingserver_base_port"] = 50_100
    defaults["message_server_base_port"] = 50_200
    defaults["api_base_port"] = 50_300
    defaults["package_upload_base_port"] = 50_400
    defaults["hostagent_server_base_port"] = 50_500
    defaults["ubuntu_installer_attach_base_port"] = 50_600
    defaults["worker_counts"] = 100

    LandscapeCharmConfiguration(**defaults)


@pytest.mark.parametrize(
    "gpg_secret_id,valid",
    [
        (None, True),
        ("", True),
        ("secret:avs3jirev5qhe9a5i420", True),
    ],
)
def test_gpg_secret_id(gpg_secret_id, valid):
    defaults = get_config_defaults()
    defaults["gpg_secret_id"] = gpg_secret_id
    config = LandscapeCharmConfiguration(**defaults)
    assert config.gpg_secret_id == gpg_secret_id


@pytest.mark.parametrize("mode", ["standalone", "prod", "my-mode_1"])
def test_deployment_mode_valid(mode):
    defaults = get_config_defaults()
    defaults["deployment_mode"] = mode
    config = LandscapeCharmConfiguration(**defaults)
    assert config.deployment_mode == mode


@pytest.mark.parametrize("mode", ["bad mode", "bad\nmode", "bad;mode", ""])
def test_deployment_mode_invalid(mode):
    defaults = get_config_defaults()
    defaults["deployment_mode"] = mode
    with pytest.raises(ValidationError, match="contains invalid characters"):
        LandscapeCharmConfiguration(**defaults)


@pytest.mark.parametrize("analytics_id", ["UA-1018242-13", "G_TAG.1", "abc_123"])
def test_analytics_id_valid(analytics_id):
    defaults = get_config_defaults()
    defaults["analytics_id"] = analytics_id
    config = LandscapeCharmConfiguration(**defaults)
    assert config.analytics_id == analytics_id


@pytest.mark.parametrize("analytics_id,expected", [("", None), ("  ", None)])
def test_analytics_id_blank_becomes_none(analytics_id, expected):
    defaults = get_config_defaults()
    defaults["analytics_id"] = analytics_id
    config = LandscapeCharmConfiguration(**defaults)
    assert config.analytics_id is expected


@pytest.mark.parametrize("analytics_id", ["bad id", "bad;id", "id\ninjection"])
def test_analytics_id_invalid(analytics_id):
    defaults = get_config_defaults()
    defaults["analytics_id"] = analytics_id
    with pytest.raises(ValidationError, match="contains invalid characters"):
        LandscapeCharmConfiguration(**defaults)


def test_landscape_ppas_single():
    config = LandscapeCharmConfiguration(
        **{
            **get_config_defaults(),
            "landscape_ppa": "ppa:foo/bar",
        }
    )
    assert config.landscape_ppas == ["ppa:foo/bar"]


def test_landscape_ppas_multiple():
    config = LandscapeCharmConfiguration(
        **{
            **get_config_defaults(),
            "landscape_ppa": "ppa:foo/bar,ppa:baz/qux",
        }
    )
    assert config.landscape_ppas == ["ppa:foo/bar", "ppa:baz/qux"]


def test_landscape_ppas_strips_whitespace():
    config = LandscapeCharmConfiguration(
        **{
            **get_config_defaults(),
            "landscape_ppa": "ppa:foo/bar, ppa:baz/qux",
        }
    )
    assert config.landscape_ppas == ["ppa:foo/bar", "ppa:baz/qux"]


@pytest.mark.parametrize(
    "min_install,deployment_mode",
    [
        (True, "standalone"),
        (False, "standalone"),
        (False, "saas"),
        (False, "my-custom-mode"),
    ],
)
def test_min_install_valid_combinations(min_install, deployment_mode):
    config = LandscapeCharmConfiguration(
        **{
            **get_config_defaults(),
            "min_install": min_install,
            "deployment_mode": deployment_mode,
        }
    )
    assert config.min_install == min_install
    assert config.deployment_mode == deployment_mode


@pytest.mark.parametrize("deployment_mode", ["saas", "my-custom-mode"])
def test_min_install_invalid_with_non_standalone(deployment_mode):
    """min_install=True is blocked for non-standalone deployments."""
    with pytest.raises(ValidationError, match="min_install=True is not compatible"):
        LandscapeCharmConfiguration(
            **{
                **get_config_defaults(),
                "min_install": True,
                "deployment_mode": deployment_mode,
            }
        )


def test_bootstrap_schema_override_args_list():
    config = LandscapeCharmConfiguration(
        **{
            **get_config_defaults(),
            "bootstrap_schema_override_args": (
                "--with-openstack, --with-extra-computers, 10 "
            ),
        }
    )
    assert config.bootstrap_schema_override_args_list == [
        "--with-openstack",
        "--with-extra-computers",
        "10",
    ]


@pytest.mark.parametrize("path,expected", [("", None), ("  ", None), ("/x", "/x")])
def test_health_check_path_normalised(path, expected):
    defaults = get_config_defaults()
    defaults["haproxy_appserver_health_check_path"] = path
    config = LandscapeCharmConfiguration(**defaults)
    assert config.haproxy_health_checks.appserver.path == expected


def test_health_check_path_must_be_absolute():
    defaults = get_config_defaults()
    defaults["haproxy_appserver_health_check_path"] = "about"
    with pytest.raises(ValidationError, match="must start with '/'"):
        LandscapeCharmConfiguration(**defaults)


@pytest.mark.parametrize("suffix", ["interval", "rise", "fall"])
def test_health_check_values_must_be_positive(suffix):
    defaults = get_config_defaults()
    defaults[f"haproxy_api_health_check_{suffix}"] = 0
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        LandscapeCharmConfiguration(**defaults)


@pytest.mark.parametrize(
    "path", ["/health check", "/a#b", "/a'b", '/a"b', "/a\\b", "/a$b", "/a\tb"]
)
def test_health_check_path_rejects_haproxy_invalid_characters(path):
    defaults = get_config_defaults()
    defaults["haproxy_appserver_health_check_path"] = path
    with pytest.raises(ValidationError, match="HAProxy does not accept"):
        LandscapeCharmConfiguration(**defaults)


def test_health_checks_are_grouped_per_service():
    """
    The flat `haproxy_<service>_health_check_*` options are grouped per service.
    """
    defaults = get_config_defaults()
    defaults["haproxy_api_health_check_path"] = "/x"
    defaults["haproxy_api_health_check_interval"] = 9
    config = LandscapeCharmConfiguration(**defaults)

    assert config.haproxy_health_checks.api.route_kwargs() == {
        "check_path": "/x",
        "check_interval": 9,
        "check_rise": 2,
        "check_fall": 3,
    }
    assert config.haproxy_health_checks.repository.route_kwargs() == {}


@pytest.mark.parametrize("kind", ["connect", "queue", "server"])
def test_timeouts_must_be_positive(kind):
    defaults = get_config_defaults()
    defaults[f"haproxy_api_{kind}_timeout"] = 0
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        LandscapeCharmConfiguration(**defaults)


def test_timeouts_are_grouped_per_service():
    defaults = get_config_defaults()
    defaults["haproxy_api_server_timeout"] = 9
    config = LandscapeCharmConfiguration(**defaults)

    assert config.haproxy_timeouts.appserver.server == 300
    assert config.haproxy_timeouts.api.route_kwargs() == {
        "connect_timeout": 60,
        "queue_timeout": 60,
        "server_timeout": 9,
    }


@pytest.mark.parametrize(
    "value,expected",
    [
        ("", []),
        (None, []),
        (" , ,", []),
        ("landscape.example.com", ["landscape.example.com"]),
        (
            " *.saas.example.com , alt.example.com,, ",
            ["*.saas.example.com", "alt.example.com"],
        ),
    ],
)
def test_additional_hostnames_parsed(value, expected):
    defaults = get_config_defaults()
    defaults["additional_hostnames"] = value
    config = LandscapeCharmConfiguration(**defaults)
    assert config.additional_hostnames == expected


@pytest.mark.parametrize(
    "value",
    [
        "not a hostname",
        "*.com",
        "foo.*.example.com",
        "https://landscape.example.com",
        "landscape.example.com,bad_host!",
    ],
)
def test_additional_hostnames_invalid(value):
    defaults = get_config_defaults()
    defaults["additional_hostnames"] = value
    with pytest.raises(ValidationError, match="additional_hostnames entry"):
        LandscapeCharmConfiguration(**defaults)
