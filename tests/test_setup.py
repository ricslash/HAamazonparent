"""Unit tests for async_setup_entry's cleanup when setup fails.

Run with: python -m unittest discover -s tests

Home Assistant and the integration's HA-bound modules (coordinator, API and
add-on clients) are replaced with small stubs, so the package's __init__.py
loads without Home Assistant installed.
"""
from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

PKG_DIR = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "amazonparent"
PKG = "amazonparent_setup_under_test"


class HomeAssistantError(Exception):
    pass


class ConfigEntryNotReady(HomeAssistantError):
    pass


class AuthenticationError(Exception):
    pass


class AmazonParentException(Exception):
    pass


def _module(name: str, **attrs) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    return module


class FakeAPIClient:
    """Stands in for AmazonParentAPIClient; records every instance."""

    instances: list[FakeAPIClient] = []
    authenticated = True

    def __init__(self, hass, addon_client, initial_cookies):
        self.closed = False
        FakeAPIClient.instances.append(self)

    def is_authenticated(self) -> bool:
        return FakeAPIClient.authenticated

    async def close(self) -> None:
        self.closed = True


class FakeAddonClient:
    cookies = [{"name": "csrf", "value": "x"}]

    def __init__(self, hass, auth_url):
        pass

    async def cookies_available(self) -> bool:
        return bool(FakeAddonClient.cookies)

    async def load_cookies(self):
        return FakeAddonClient.cookies


class FakeCoordinator:
    refresh_error: Exception | None = None

    def __init__(self, hass, api_client, addon_url, entry_id):
        self.api_client = api_client
        self.household_members = []
        self.devices = []

    async def async_config_entry_first_refresh(self) -> None:
        if FakeCoordinator.refresh_error is not None:
            raise FakeCoordinator.refresh_error


def _load_package():
    """Load custom_components/amazonparent/__init__.py against the stubs."""
    anything = mock.MagicMock()
    stubs = {
        "homeassistant": _module("homeassistant"),
        "homeassistant.config_entries": _module("homeassistant.config_entries", ConfigEntry=object),
        "homeassistant.const": _module("homeassistant.const", Platform=anything),
        "homeassistant.core": _module("homeassistant.core", HomeAssistant=object),
        "homeassistant.exceptions": _module(
            "homeassistant.exceptions",
            ConfigEntryNotReady=ConfigEntryNotReady,
            HomeAssistantError=HomeAssistantError,
        ),
        f"{PKG}.auth": _module(f"{PKG}.auth"),
        f"{PKG}.auth.addon_client": _module(f"{PKG}.auth.addon_client", AddonCookieClient=FakeAddonClient),
        f"{PKG}.client": _module(f"{PKG}.client"),
        f"{PKG}.client.api": _module(f"{PKG}.client.api", AmazonParentAPIClient=FakeAPIClient),
        f"{PKG}.coordinator": _module(
            f"{PKG}.coordinator", AmazonParentDataUpdateCoordinator=FakeCoordinator
        ),
        f"{PKG}.exceptions": _module(
            f"{PKG}.exceptions",
            AmazonParentException=AmazonParentException,
            AuthenticationError=AuthenticationError,
        ),
    }
    with mock.patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location(
            PKG, PKG_DIR / "__init__.py", submodule_search_locations=[str(PKG_DIR)]
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[PKG] = module
        spec.loader.exec_module(module)
    return module


integration = _load_package()


class FakeConfigEntries:
    def __init__(self, error: Exception | None = None):
        self.error = error

    async def async_forward_entry_setups(self, entry, platforms) -> None:
        if self.error is not None:
            raise self.error


def _hass(platform_error: Exception | None = None):
    return types.SimpleNamespace(
        data={},
        config_entries=FakeConfigEntries(platform_error),
    )


ENTRY = types.SimpleNamespace(entry_id="entry1", data={"addon_url": "http://addon:8100"})


class SetupEntryTest(unittest.TestCase):
    def setUp(self) -> None:
        FakeAPIClient.instances = []
        FakeAPIClient.authenticated = True
        FakeAddonClient.cookies = [{"name": "csrf", "value": "x"}]
        FakeCoordinator.refresh_error = None

    def _setup(self, hass) -> bool:
        return asyncio.run(integration.async_setup_entry(hass, ENTRY))

    def _assert_not_ready_and_closed(self, hass, message: str) -> None:
        with self.assertRaises(ConfigEntryNotReady) as ctx:
            self._setup(hass)
        self.assertIn(message, str(ctx.exception))
        self.assertEqual(len(FakeAPIClient.instances), 1)
        self.assertTrue(FakeAPIClient.instances[0].closed)
        self.assertNotIn(ENTRY.entry_id, hass.data.get(integration.DOMAIN, {}))

    def test_success_keeps_client_open(self) -> None:
        hass = _hass()
        self.assertTrue(self._setup(hass))
        self.assertFalse(FakeAPIClient.instances[0].closed)
        self.assertIn(ENTRY.entry_id, hass.data[integration.DOMAIN])

    def test_expired_session_closes_client(self) -> None:
        # The 2026-12-13 case: a 401 on the first refresh, retried every few minutes.
        FakeCoordinator.refresh_error = AuthenticationError("Session expired (HTTP 401)")
        self._assert_not_ready_and_closed(_hass(), "Authentication failed: Session expired")

    def test_api_error_closes_client(self) -> None:
        FakeCoordinator.refresh_error = AmazonParentException("boom")
        self._assert_not_ready_and_closed(_hass(), "Setup failed: boom")

    def test_unexpected_error_closes_client(self) -> None:
        FakeCoordinator.refresh_error = RuntimeError("surprise")
        with self.assertLogs(integration.LOGGER_NAME, "ERROR"):
            self._assert_not_ready_and_closed(_hass(), "Setup failed: surprise")

    def test_missing_csrf_closes_client(self) -> None:
        FakeAPIClient.authenticated = False
        with self.assertLogs(integration.LOGGER_NAME, "ERROR"):
            self._assert_not_ready_and_closed(_hass(), "CSRF token not found")

    def test_platform_setup_failure_closes_client_and_drops_coordinator(self) -> None:
        hass = _hass(platform_error=RuntimeError("platform broke"))
        with self.assertLogs(integration.LOGGER_NAME, "ERROR"):
            self._assert_not_ready_and_closed(hass, "Setup failed: platform broke")

    def test_failure_before_client_exists(self) -> None:
        FakeAddonClient.cookies = []
        with self.assertLogs(integration.LOGGER_NAME, "ERROR"):
            with self.assertRaises(ConfigEntryNotReady):
                self._setup(_hass())
        self.assertEqual(FakeAPIClient.instances, [])

    def test_repeated_failures_leave_no_open_client(self) -> None:
        FakeCoordinator.refresh_error = AuthenticationError("Session expired (HTTP 401)")
        for _ in range(3):
            with self.assertRaises(ConfigEntryNotReady):
                self._setup(_hass())
        self.assertEqual([c.closed for c in FakeAPIClient.instances], [True, True, True])


if __name__ == "__main__":
    unittest.main()
