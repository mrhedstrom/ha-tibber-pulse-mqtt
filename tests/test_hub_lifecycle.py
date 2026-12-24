"""Tests for setting up, running and tearing down the integration and its hub."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import ConfigEntryError

from custom_components import tibber_pulse_mqtt as integration
from custom_components.tibber_pulse_mqtt import coordinator
from custom_components.tibber_pulse_mqtt.const import (
    CONF_BROKER_MODE,
    CONF_HOST,
    CONF_PULSE_ID,
    CONF_SUBSCRIBE,
    DOMAIN,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
)
from tests.cloud_helpers import FakeHass, run


async def _noop(*_args, **_kwargs) -> None:
    return None


class FakeBus:
    def __init__(self) -> None:
        self.listeners: list = []
        self.unsubscribed = 0

    def async_listen(self, event, callback):
        self.listeners.append((event, callback))

        def unsubscribe() -> None:
            self.unsubscribed += 1

        return unsubscribe


class FakeBridge:
    """Stands in for HAMQTTBridge."""

    instances: list["FakeBridge"] = []

    def __init__(self, hass) -> None:
        self.topics: list[str] = []
        self.stopped = False
        FakeBridge.instances.append(self)

    async def async_subscribe(self, topic, callback) -> None:
        self.topics.append(topic)

    async def async_stop(self) -> None:
        self.stopped = True


class FakeExternalClient:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True


def make_hub(cfg: dict, subentries=()):
    hub = coordinator.TibberLocalHub.__new__(coordinator.TibberLocalHub)
    hub.hass = FakeHass()
    hub.hass.bus = FakeBus()
    hub.cfg = cfg
    hub.dispatcher = SimpleNamespace(async_start=_noop, async_stop=_noop)
    hub._ha_mqtt = None
    hub._ext_mqtt = None
    hub._forwarders = {}
    hub._probe_tasks = set()
    hub._unsub_ha_stop = None
    hub._unsub_certificate_check = None
    hub._unsub_broker_status = None
    hub.broker_connected = True
    hub.unload_callbacks = []
    hub.entry = SimpleNamespace(
        entry_id="e1",
        async_on_unload=hub.unload_callbacks.append,
        get_subentries_of_type=lambda kind: list(subentries),
    )
    hub._async_start_cloud_forwarders = _noop
    hub._on_pulse_discovered = lambda *args: None
    return hub


# ----------------------------------- start ------------------------------------


def test_starting_in_home_assistant_mode_subscribes_and_follows_the_broker(monkeypatch):
    FakeBridge.instances.clear()
    unsubscribed = []
    monkeypatch.setattr(coordinator, "HAMQTTBridge", FakeBridge)
    monkeypatch.setattr(
        coordinator.ha_mqtt,
        "async_subscribe_connection_status",
        lambda hass, callback: lambda: unsubscribed.append(callback),
    )
    hub = make_hub({CONF_BROKER_MODE: "homeassistant", CONF_SUBSCRIBE: "tibber-pulse-+/publish"})

    run(hub.async_start())

    assert FakeBridge.instances[0].topics == ["tibber-pulse-+/publish"]
    assert len(hub.hass.bus.listeners) == 1 and len(hub.unload_callbacks) == 1

    run(hub.async_stop())
    assert unsubscribed == [hub._on_broker_connection]
    assert FakeBridge.instances[0].stopped


def test_starting_with_an_external_broker_hands_every_setting_to_the_client(monkeypatch):
    clients: list[FakeExternalClient] = []

    def build(**kwargs):
        clients.append(FakeExternalClient(**kwargs))
        return clients[-1]

    monkeypatch.setattr(coordinator, "ExternalMQTTClient", build)
    hub = make_hub({CONF_BROKER_MODE: "external", CONF_HOST: "broker.local", CONF_SUBSCRIBE: "t/#"})

    run(hub.async_start())

    assert clients[0].started
    assert clients[0].kwargs["host"] == "broker.local" and clients[0].kwargs["topic"] == "t/#"
    assert clients[0].kwargs["on_connection"] == hub._on_broker_connection
    run(hub.async_stop())
    assert clients[0].stopped and hub._ext_mqtt is None


def test_home_assistant_stopping_stops_the_hub_once(monkeypatch):
    FakeBridge.instances.clear()
    monkeypatch.setattr(coordinator, "HAMQTTBridge", FakeBridge)
    monkeypatch.setattr(
        coordinator.ha_mqtt, "async_subscribe_connection_status", lambda hass, callback: lambda: None
    )
    hub = make_hub({CONF_BROKER_MODE: "homeassistant"})
    run(hub.async_start())

    run(hub.hass.bus.listeners[0][1](None))
    run(hub.async_stop())  # stopping again is harmless

    assert hub.hass.bus.unsubscribed == 1
    assert FakeBridge.instances[0].stopped


def test_the_unload_callback_stops_the_hub(monkeypatch):
    FakeBridge.instances.clear()
    monkeypatch.setattr(coordinator, "HAMQTTBridge", FakeBridge)
    monkeypatch.setattr(
        coordinator.ha_mqtt, "async_subscribe_connection_status", lambda hass, callback: lambda: None
    )
    hub = make_hub({CONF_BROKER_MODE: "homeassistant"})
    run(hub.async_start())
    run(hub.unload_callbacks[0]())
    assert FakeBridge.instances[0].stopped


# ----------------------------------- stop -------------------------------------


def test_stopping_goes_on_when_a_part_fails_to_stop():
    def broken(*_args):
        raise RuntimeError("boom")

    async def broken_async(*_args):
        raise RuntimeError("boom")

    hub = make_hub({})
    hub._unsub_ha_stop = broken
    hub._unsub_certificate_check = lambda: None
    hub._forwarders = {"pulse": object()}
    hub.async_remove_forwarder = broken_async
    hub.dispatcher = SimpleNamespace(async_stop=broken_async)
    hub._ha_mqtt = SimpleNamespace(async_stop=broken_async)
    hub._ext_mqtt = SimpleNamespace(stop=broken)

    run(hub.async_stop())

    assert hub._unsub_ha_stop is None and hub._unsub_certificate_check is None
    assert hub._ha_mqtt is None and hub._ext_mqtt is None


def test_certificate_check_skips_a_forwarding_with_an_unsafe_pulse_id():
    unsafe = SimpleNamespace(data={CONF_PULSE_ID: "../escape"}, title="x")
    hub = make_hub({}, subentries=[unsafe])
    hub._reporter_for = lambda pulse_id: SimpleNamespace(async_check_certificate=_noop)
    run(hub.async_check_certificates())


# ------------------------------ integration setup -----------------------------


def make_entry(**extra):
    entry = SimpleNamespace(
        entry_id="e1",
        data={},
        options={},
        add_update_listener=lambda listener: (lambda: None),
        async_on_unload=lambda callback: None,
    )
    entry.__dict__.update(extra)
    return entry


def make_integration_hass(forwarded: list, unloaded: list, reloaded: list, *, unload_ok: bool = True):
    hass = FakeHass()

    async def forward(entry, platforms):
        forwarded.append(platforms)

    async def unload_or_raise(entry, platforms):
        unloaded.append(platforms)
        if not unload_ok:
            raise ConfigEntryError("a platform could not be unloaded")

    async def reload(entry_id):
        reloaded.append(entry_id)

    hass.config_entries = SimpleNamespace(
        async_forward_entry_setups=forward, async_unload_platforms_or_raise=unload_or_raise, async_reload=reload
    )
    hass.views = []
    hass.http = SimpleNamespace(register_view=hass.views.append)
    hass.services = SimpleNamespace(has_service=lambda *args: False)
    return hass


def test_async_setup_registers_the_download_view_once():
    """A view cannot be removed, so it is registered once and not with every entry."""
    hass = make_integration_hass([], [], [])
    assert run(integration.async_setup(hass, {})) is True
    assert [type(view) for view in hass.views] == [integration.RawCaptureDownloadView]


def test_setup_entry_starts_the_hub_and_forwards_the_platforms(monkeypatch):
    forwarded: list = []

    class Hub:
        started = False

        def __init__(self, hass, entry):
            pass

        async def async_start(self):
            Hub.started = True

    monkeypatch.setattr(coordinator, "TibberLocalHub", Hub)
    monkeypatch.setattr(integration, "_apply_component_logging", _noop)
    hass = make_integration_hass(forwarded, [], [])
    entry = make_entry()

    assert run(integration.async_setup_entry(hass, entry)) is None, "setup returns None, not a boolean"

    assert Hub.started and isinstance(entry.runtime_data, Hub)
    assert forwarded == [integration.PLATFORMS]
    # Reloading an entry must not add another route for the download view
    assert hass.views == []


def test_unload_unloads_the_platforms_and_stops_the_hub():
    unloaded: list = []
    stopped: list = []

    async def stop():
        stopped.append(True)

    hass = make_integration_hass([], unloaded, [])
    entry = make_entry(runtime_data=SimpleNamespace(async_stop=stop))

    assert run(integration.async_unload_entry(hass, entry)) is None, "unload returns None, not a boolean"
    assert unloaded == [integration.PLATFORMS] and stopped == [True]


def test_a_failed_unload_keeps_the_hub_running():
    """Entities that could not be unloaded still need their hub."""
    stopped: list = []

    async def stop():
        stopped.append(True)

    hass = make_integration_hass([], [], [], unload_ok=False)
    entry = make_entry(runtime_data=SimpleNamespace(async_stop=stop))

    with pytest.raises(ConfigEntryError):
        run(integration.async_unload_entry(hass, entry))
    assert stopped == []


def test_unload_without_a_started_hub_only_unloads_the_platforms():
    hass = make_integration_hass([], [], [])
    assert run(integration.async_unload_entry(hass, make_entry())) is None


def test_a_changed_entry_is_reloaded():
    reloaded: list = []
    hass = make_integration_hass([], [], reloaded)
    run(integration._update_listener(hass, make_entry()))
    assert reloaded == ["e1"]


def test_removing_an_entry_deletes_its_repairs_and_stored_state(monkeypatch):
    removed: list = []

    class Store:
        def __init__(self, hass, version, key):
            self.key = key

        async def async_remove(self):
            removed.append(self.key)

    issues: list = []
    monkeypatch.setattr("homeassistant.helpers.storage.Store", Store)
    monkeypatch.setattr(
        "custom_components.tibber_pulse_mqtt.cloud_issues.async_remove_issues_of_entry",
        lambda hass, entry_id: issues.append(entry_id),
    )

    run(integration.async_remove_entry(FakeHass(), make_entry()))

    assert issues == ["e1"]
    assert removed == [f"{DOMAIN}.e1.cloud_forwarding"]


@pytest.fixture
def component_logger():
    logger = logging.getLogger(f"custom_components.{DOMAIN}")
    level = logger.level
    yield logger
    logger.setLevel(level)


@pytest.mark.parametrize(("enable", "expected"), [(True, logging.DEBUG), (False, logging.INFO)])
def test_logging_level_falls_back_to_the_python_logger(component_logger, enable, expected):
    hass = FakeHass()
    hass.services = SimpleNamespace(has_service=lambda *args: False)
    run(integration._apply_component_logging(hass, enable))
    assert component_logger.level == expected


@pytest.mark.parametrize(("enable", "expected"), [(True, "debug"), (False, "info")])
def test_logging_level_uses_the_logger_service_when_available(enable, expected):
    calls: list = []

    async def call(domain, service, data, blocking):
        calls.append((domain, service, data, blocking))

    hass = FakeHass()
    hass.services = SimpleNamespace(has_service=lambda *args: True, async_call=call)
    run(integration._apply_component_logging(hass, enable))
    assert calls == [("logger", "set_level", {f"custom_components.{DOMAIN}": expected}, False)]


def test_a_failing_stop_listener_unsubscribe_does_not_stop_the_shutdown(monkeypatch):
    FakeBridge.instances.clear()
    monkeypatch.setattr(coordinator, "HAMQTTBridge", FakeBridge)
    monkeypatch.setattr(
        coordinator.ha_mqtt, "async_subscribe_connection_status", lambda hass, callback: lambda: None
    )
    hub = make_hub({CONF_BROKER_MODE: "homeassistant"})
    run(hub.async_start())

    def broken() -> None:
        raise RuntimeError("already removed")

    hub._unsub_ha_stop = broken
    run(hub.hass.bus.listeners[0][1](None))
    assert FakeBridge.instances[0].stopped
