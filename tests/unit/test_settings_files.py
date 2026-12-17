# Copyright 2025 Canonical Ltd

from base64 import b64encode
from io import BytesIO, StringIO
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

import pytest

from settings_files import (
    _ANALYTICS_ID_OVERRIDE_CONF,
    _ANALYTICS_SERVICE,
    _DEPLOYMENT_MODE_OVERRIDE_CONF,
    _SERVICES_WITH_HARDCODED_DEPLOYMENT_MODE,
    CONFIGS_DIR,
    configure_for_deployment_mode,
    LICENSE_FILE,
    LicenseFileReadException,
    merge_service_conf,
    prepend_default_settings,
    read_service_conf,
    SSL_CERT_PATH,
    SSLCertReadException,
    update_default_settings,
    update_service_conf,
    write_analytics_id_systemd_override,
    write_deployment_mode_systemd_override,
    write_license_file,
    write_ssl_cert,
)


class CapturingBytesIO(BytesIO):
    """
    A BytesIO subclass that maintains its contents after being closed.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.captured = b""

    def close(self, *args, **kwargs):
        self.captured = self.getvalue()

        return super().close(*args, **kwargs)


class CapturingStringIO(StringIO):
    """
    A StringIO subclass that maintains its contents after being closed.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.captured = ""

    def close(self, *args, **kwargs):
        self.captured = self.getvalue()

        return super().close(*args, **kwargs)


@pytest.fixture()
def redirect_systemd_paths(monkeypatch, tmp_path):
    def redirect(path):
        # `settings_files.os` is the global `os` module, so these patches also
        # intercept calls made elsewhere (e.g. pathlib). Callers may pass a
        # pathlib.Path, whose `.replace()` has a different signature, so
        # normalise to str first.
        return os.fspath(path).replace("/etc/systemd/system", str(tmp_path))

    real_makedirs = os.makedirs

    def fake_makedirs(path, exist_ok=False):
        real_makedirs(redirect(path), exist_ok=exist_ok)

    monkeypatch.setattr("settings_files.os.makedirs", fake_makedirs)
    real_open = open

    def fake_open(path, mode="r", **kwargs):
        return real_open(redirect(path), mode, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)

    real_exists = os.path.exists

    def fake_exists(path):
        return real_exists(redirect(path))

    monkeypatch.setattr("settings_files.os.path.exists", fake_exists)
    real_remove = os.remove

    def fake_remove(path):
        return real_remove(redirect(path))

    monkeypatch.setattr("settings_files.os.remove", fake_remove)


@pytest.mark.usefixtures("redirect_systemd_paths")
class TestWriteDeploymentModeSystemdOverride:
    def test_writes_drop_in_for_each_service(self, monkeypatch, tmp_path):
        monkeypatch.setattr("settings_files.daemon_reload", lambda: None)

        write_deployment_mode_systemd_override("prod")

        for service in _SERVICES_WITH_HARDCODED_DEPLOYMENT_MODE:
            drop_in = tmp_path / f"{service}.d" / _DEPLOYMENT_MODE_OVERRIDE_CONF
            assert drop_in.exists()

    def test_drop_in_content(self, monkeypatch, tmp_path):
        monkeypatch.setattr("settings_files.daemon_reload", lambda: None)

        write_deployment_mode_systemd_override("prod")

        for service in _SERVICES_WITH_HARDCODED_DEPLOYMENT_MODE:
            content = (
                tmp_path / f"{service}.d" / _DEPLOYMENT_MODE_OVERRIDE_CONF
            ).read_text()
            assert "[Service]" in content
            assert "Environment=LANDSCAPE_SYSTEM__DEPLOYMENT_MODE=prod" in content

    def test_calls_daemon_reload(self, monkeypatch, tmp_path):
        called = []
        monkeypatch.setattr("settings_files.daemon_reload", lambda: called.append(True))

        write_deployment_mode_systemd_override("prod")

        assert called == [True]


@pytest.mark.usefixtures("redirect_systemd_paths")
class TestWriteAnalyticsIdSystemdOverride:
    def test_drop_in_content(self, monkeypatch, tmp_path):
        monkeypatch.setattr("settings_files.daemon_reload", lambda: None)

        write_analytics_id_systemd_override("UA-1018242-13")

        content = (
            tmp_path / f"{_ANALYTICS_SERVICE}.d" / _ANALYTICS_ID_OVERRIDE_CONF
        ).read_text()
        assert "[Service]" in content
        assert "Environment=LANDSCAPE_ANALYTICS_ID=UA-1018242-13" in content

    def test_empty_id_removes_existing_drop_in(self, monkeypatch, tmp_path):
        monkeypatch.setattr("settings_files.daemon_reload", lambda: None)

        write_analytics_id_systemd_override("UA-1018242-13")
        write_analytics_id_systemd_override("")

        drop_in = tmp_path / f"{_ANALYTICS_SERVICE}.d" / _ANALYTICS_ID_OVERRIDE_CONF
        assert not drop_in.exists()

    def test_calls_daemon_reload(self, monkeypatch, tmp_path):
        called = []
        monkeypatch.setattr("settings_files.daemon_reload", lambda: called.append(True))

        write_analytics_id_systemd_override("UA-1018242-13")

        assert called == [True]


class ConfigureForDeploymentModeTestCase(TestCase):
    @patch("os.symlink")
    def test_configure_for_deployment_mode_standalone(self, symlink_mock):
        """
        The default mode, "standalone", should result in no changes.
        """
        configure_for_deployment_mode("standalone")

        symlink_mock.assert_not_called()

    @patch("os.symlink")
    def test_configure_for_deployment_mode_other(self, symlink_mock):
        """
        Modes other than the magic "standalone" should symlink to a similarly
        named directory.
        """
        configure_for_deployment_mode("elite_dangerous")

        symlink_mock.assert_called_once_with(
            os.path.join(CONFIGS_DIR, "standalone"),
            os.path.join(CONFIGS_DIR, "elite_dangerous"),
        )

    @patch("os.path.exists")
    @patch("os.symlink")
    def test_configure_for_deployment_mode_exists(self, symlink_mock, path_exists_mock):
        """
        If the symlink already exists, nothing is done.
        """
        path_exists_mock.return_value = True

        configure_for_deployment_mode("jabberwocky")

        path_exists_mock.assert_called_once_with(
            os.path.join(CONFIGS_DIR, "jabberwocky")
        )
        symlink_mock.assert_not_called()


class MergeServiceConfTestCase(TestCase):
    def test_merge_service_conf_new(self):
        """
        Tests that a new section and key are created in the existing
        config file.
        """
        old_conf = "[global]\nfoo = bar\nbat = baz\n"
        infile = StringIO(old_conf)
        outfile = CapturingStringIO()
        new_conf = "[new]\ncat = meow\n"

        i = 0

        def return_conf(path, *args, **kwargs):
            nonlocal i
            retval = (infile, outfile)[i]
            i += 1
            return retval

        with patch("builtins.open") as open_mock:
            open_mock.side_effect = return_conf
            merge_service_conf(new_conf)

        self.assertIn(old_conf, outfile.captured)
        self.assertIn(new_conf, outfile.captured)

    def test_merge_service_conf_override(self):
        """
        Tests that a provided config overrides values in the old config.
        """
        old_conf = "[global]\nleft = true\ntouched = false\n"
        infile = StringIO(old_conf)
        outfile = CapturingStringIO()
        new_conf = "[global]\ntouched = true\n"

        i = 0

        def return_conf(path, *args, **kwargs):
            nonlocal i
            retval = (infile, outfile)[i]
            i += 1
            return retval

        with patch("builtins.open") as open_mock:
            open_mock.side_effect = return_conf
            merge_service_conf(new_conf)

        self.assertIn("left = true", outfile.captured)
        self.assertIn("touched = true", outfile.captured)
        self.assertNotIn("touched = false", outfile.captured)


class PrependDefaultSettingsTestCase(TestCase):
    def test_prepend(self):
        infile = StringIO("# Second line")
        outfile = CapturingStringIO()

        def return_settings(path, mode):
            if mode == "r":
                return infile
            else:
                return outfile

        with patch("builtins.open") as mock_open:
            mock_open.side_effect = return_settings
            prepend_default_settings({"TEST": "yes"})

        self.assertEqual(outfile.captured, 'TEST="yes"\n# Second line')


class UpdateDefaultSettingsTestCase(TestCase):
    def test_setting_exists(self):
        """Tests that a setting gets updated if it exists."""
        infile = StringIO('TEST="no"\n')
        outfile = CapturingStringIO()

        def return_settings(path, mode):
            if mode == "r":
                return infile
            else:
                return outfile

        with patch("builtins.open") as mock_open:
            mock_open.side_effect = return_settings
            update_default_settings({"TEST": "yes"})

        self.assertEqual(outfile.captured, 'TEST="yes"\n')

    def test_setting_does_not_exist(self):
        """
        Tests that a new line is added when trying to update a setting that
        does not exist.
        """
        infile = StringIO('TEST="no"\n#comment\n')
        outfile = CapturingStringIO()

        def return_settings(path, mode):
            if mode == "r":
                return infile
            else:
                return outfile

        with patch("builtins.open") as mock_open:
            mock_open.side_effect = return_settings
            update_default_settings({"TEST2": "yes"})

        self.assertEqual(outfile.captured, 'TEST="no"\n#comment\nTEST2="yes"\n')

    def test_setting_does_exist_and_not_exist(self):
        """
        Tests that an existing setting is updated and a new setting is added
        when both are provided.
        """
        infile = StringIO('TEST="no"\n#comment\n')
        outfile = CapturingStringIO()

        def return_settings(path, mode):
            if mode == "r":
                return infile
            else:
                return outfile

        with patch("builtins.open") as mock_open:
            mock_open.side_effect = return_settings
            update_default_settings({"TEST": "yes", "TEST2": "yes"})

        self.assertEqual(outfile.captured, 'TEST="yes"\n#comment\nTEST2="yes"\n')


class UpdateServiceConfTestCase(TestCase):
    def test_no_section(self):
        """
        Tests that a new config section is created if it does not
        exist.
        """
        infile = StringIO("[fixed]\nold = no\n")
        outfile = CapturingStringIO()

        i = 0

        def return_conf(path, *args, **kwargs):
            nonlocal i
            retval = (infile, outfile)[i]
            i += 1
            return retval

        with (
            patch("os.path.isfile") as mock_isfile,
            patch("builtins.open") as open_mock,
            patch("settings_files.migrate_service_conf") as mock_migrate_service_conf,
        ):
            mock_isfile.return_value = True
            mock_migrate_service_conf.return_value = None
            open_mock.side_effect = return_conf
            update_service_conf({"test": {"new": "yes"}})

        self.assertEqual(outfile.captured, "[fixed]\nold = no\n\n[test]\nnew = yes\n\n")

    def test_section_exists(self):
        """Tests that a setting is updated if the section exists."""
        infile = StringIO("[fixed]\nold = no\n")
        outfile = CapturingStringIO()

        i = 0

        def return_conf(path, *args, **kwargs):
            nonlocal i
            retval = (infile, outfile)[i]
            i += 1
            return retval

        with (
            patch("os.path.isfile") as mock_isfile,
            patch("builtins.open") as open_mock,
            patch("settings_files.migrate_service_conf") as mock_migrate_service_conf,
        ):
            mock_isfile.return_value = True
            mock_migrate_service_conf.return_value = None
            open_mock.side_effect = return_conf
            update_service_conf({"fixed": {"old": "yes"}})

        self.assertEqual(outfile.captured, "[fixed]\nold = yes\n\n")


class WriteLicenseFileTestCase(TestCase):
    def test_from_file(self):
        """
        Tests that a license can be read from a file:// and written.
        """
        outfile = CapturingBytesIO()
        tempdir = TemporaryDirectory()
        license_file = os.path.join(tempdir.name, "license.txt")

        with open(license_file, "wb") as fp:
            fp.write(b"TEST LICENSE")

        orig_open = open

        def return_license(path, *args, **kwargs):
            if path.startswith("/etc/landscape"):
                return outfile
            else:
                return orig_open(path, *args, **kwargs)

        with patch("builtins.open") as open_mock:
            open_mock.side_effect = return_license
            with patch("settings_files.os") as os_mock:
                write_license_file(f"file://{license_file}", 1000, 1000)

        os_mock.chmod.assert_called_once_with(LICENSE_FILE, 0o640)
        os_mock.chown.assert_called_once_with(LICENSE_FILE, 1000, 1000)
        self.assertEqual(outfile.captured, b"TEST LICENSE")

        tempdir.cleanup()

    def test_from_url_URLError(self):
        """
        Tests that a LicenseFileReadException is raised if the license
        file is unreadable.
        """
        with patch("settings_files.urlopen") as urlopen_mock:
            urlopen_mock.side_effect = URLError("unreachable")
            self.assertRaises(
                LicenseFileReadException,
                write_license_file,
                "http://localhost2:12345/random",
                1000,
                1000,
            )

    def test_b64_encoded(self):
        """
        Tests that a license can be directly written from a b64-encoded
        bytestring.
        """
        outfile = CapturingBytesIO()
        license_bytes = b64encode(b"LICENSE").decode()

        with patch("builtins.open") as open_mock:
            open_mock.return_value = outfile
            with patch("settings_files.os") as os_mock:
                write_license_file(license_bytes, 1000, 1000)

        os_mock.chmod.assert_called_once_with(LICENSE_FILE, 0o640)
        os_mock.chown.assert_called_once_with(LICENSE_FILE, 1000, 1000)
        self.assertEqual(outfile.captured, b"LICENSE")

    def test_b64_error(self):
        """
        Tests that a LicenseFileReadException is raised if the license
        is invalid b64.
        """
        self.assertRaises(
            LicenseFileReadException,
            write_license_file,
            "notvalidb64haha",
            1000,
            1000,
        )

    def test_b64_error_garbage_characters(self):
        """
        Invalid characters that lenient decoding would silently drop raise a
        LicenseFileReadException instead of writing a corrupt license.
        """
        outfile = CapturingBytesIO()

        with patch("builtins.open") as open_mock:
            open_mock.return_value = outfile
            self.assertRaises(
                LicenseFileReadException,
                write_license_file,
                "bGlj!!!ZW5zZQ==",
                1000,
                1000,
            )

        self.assertEqual(outfile.captured, b"")

    def test_b64_error_non_ascii(self):
        """Non-ASCII input raises ValueError, which must also be handled."""
        self.assertRaises(
            LicenseFileReadException,
            write_license_file,
            "bGljZW5zZQ==é",
            1000,
            1000,
        )

    def test_b64_multiline(self):
        """Whitespace inside a b64-encoded license is ignored."""
        outfile = CapturingBytesIO()
        license_b64 = "bGlj\nZW5z\r\nZQ=="

        with patch("builtins.open") as open_mock:
            open_mock.return_value = outfile
            with patch("settings_files.os"):
                write_license_file(license_b64, 1000, 1000)

        self.assertEqual(outfile.captured, b"license")


class WriteSslCertTestCase(TestCase):
    def test_b64_encoded(self):
        """A valid b64-encoded certificate is decoded and written."""
        outfile = CapturingBytesIO()

        with patch("builtins.open") as open_mock:
            open_mock.return_value = outfile
            write_ssl_cert(b64encode(b"CERT").decode())

        open_mock.assert_called_once_with(SSL_CERT_PATH, "wb")
        self.assertEqual(outfile.captured, b"CERT")

    def test_b64_error(self):
        """Invalid b64 raises SSLCertReadException."""
        self.assertRaises(SSLCertReadException, write_ssl_cert, "notvalidb64haha")

    def test_b64_error_garbage_characters(self):
        """
        Invalid characters that lenient decoding would silently drop raise an
        SSLCertReadException instead of writing a corrupt certificate.
        """
        outfile = CapturingBytesIO()

        with patch("builtins.open") as open_mock:
            open_mock.return_value = outfile
            self.assertRaises(SSLCertReadException, write_ssl_cert, "Q0VS!!!VA==")

        self.assertEqual(outfile.captured, b"")

    def test_b64_error_non_ascii(self):
        """Non-ASCII input raises ValueError, which must also be handled."""
        self.assertRaises(SSLCertReadException, write_ssl_cert, "Q0VSVA==é")

    def test_b64_multiline(self):
        """Whitespace inside a b64-encoded certificate is ignored."""
        outfile = CapturingBytesIO()

        with patch("builtins.open") as open_mock:
            open_mock.return_value = outfile
            write_ssl_cert("Q0VS\nVA==")

        self.assertEqual(outfile.captured, b"CERT")


def test_read_service_conf_empty():
    data = read_service_conf()
    assert data == {}


def test_read_service_conf_parses_section(capture_service_conf):
    capture_service_conf.tempfile.write_text(
        "[stores]\nhost = localhost:5432\nuser = landscape\n"
    )
    data = read_service_conf()
    assert data["stores"]["host"] == "localhost:5432"
    assert data["stores"]["user"] == "landscape"


def test_read_service_conf_multiple_sections(capture_service_conf):
    capture_service_conf.tempfile.write_text(
        "[stores]\nhost = db:5432\n\n[schema]\nstore_user = ls\n"
    )
    data = read_service_conf()
    assert "stores" in data
    assert "schema" in data
    assert data["schema"]["store_user"] == "ls"


class EnableLandscapeHostedCronJobsTestCase(TestCase):
    def test_uncomments_cron_jobs(self):
        """Tests that cron jobs are uncommented while preserving file headers."""
        cron_content = (
            "# This is a header comment\n"
            "# SHELL=/bin/sh\n"
            "# PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin\n"
            "#\n"
            "# m h dom mon dow user command\n"
            "#0 * * * * landscape /opt/canonical/landscape/scripts/update_alerts.sh\n"
            "#15 2 * * * landscape /opt/canonical/landscape/scripts/cleanup.sh\n"
            "#* * * * * landscape /opt/canonical/landscape/scripts/rotate_logs.sh\n"
        )
        expected_output = (
            "# This is a header comment\n"
            "# SHELL=/bin/sh\n"
            "# PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin\n"
            "#\n"
            "# m h dom mon dow user command\n"
            "0 * * * * landscape /opt/canonical/landscape/scripts/update_alerts.sh\n"
            "15 2 * * * landscape /opt/canonical/landscape/scripts/cleanup.sh\n"
            "* * * * * landscape /opt/canonical/landscape/scripts/rotate_logs.sh\n"
        )

        with TemporaryDirectory() as tmpdir:
            cron_path = os.path.join(tmpdir, "landscape-hosted")
            with open(cron_path, "w") as f:
                f.write(cron_content)

            with patch("settings_files.LANDSCAPE_HOSTED_CRON", cron_path):
                from settings_files import enable_landscape_hosted_cron_jobs

                enable_landscape_hosted_cron_jobs()

            with open(cron_path, "r") as f:
                result = f.read()

        self.assertEqual(result, expected_output)

    def test_file_not_exists(self):
        """Tests that function returns early if file doesn't exist."""
        with patch("os.path.exists") as mock_exists:
            mock_exists.return_value = False

            from settings_files import enable_landscape_hosted_cron_jobs

            # Should not raise an error
            enable_landscape_hosted_cron_jobs()
