from __future__ import annotations

import logging

from datetime import datetime, timedelta
from pathlib import Path
from fnmatch import fnmatch

from types import MappingProxyType

import voluptuous as vol

from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import ConfigSubentry
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import selector
from homeassistant.exceptions import HomeAssistantError


from .cloud_certs import commit_staged_credentials, credentials_dir
from .cloud_issues import ISSUE_CERT_EXPIRING, issue_id as forwarding_issue_id
from .config_flow import PulseTopicSteps
from .cloud_forwarder import (
    CloudForwardingConfig,
    async_replace_credentials,
    async_stage_and_test,
)
from .const import (
    DOMAIN,
    BatchingMode,
    RAW_CAPTURE_DIR,
    CAPTURE_RETENTION_DAYS,
    CONF_LOCAL_TOPIC,
    CONF_PULSE_ID,
    CONF_PULSE_RECEIVE_TOPIC,
    SUBENTRY_TYPE_CLOUD_FORWARDING,
    SUBENTRY_TYPE_PULSE_SETTINGS,
    pulse_settings_unique_id,
)

_LOGGER = logging.getLogger(__name__)


class _IgnorableRepairFlow(RepairsFlow):
    """A repair flow that can offer Ignore as a menu choice.

    Home Assistant only shows its own Ignore button for repairs without a fix flow, so a
    fixable repair that should be ignorable offers it inside the flow instead. The issue
    stays in the registry, so it is still ignored when it is created again.
    """

    def _placeholders(self) -> dict[str, str]:
        """The issue's placeholders; Home Assistant only adds them to the first form."""
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
        return dict(issue.translation_placeholders or {}) if issue else {}

    def _show_menu(self, action: str) -> FlowResult:
        """Offer the flow's action and Ignore, or Stop ignoring when it is already ignored.

        Home Assistant opens a fix flow even from the list of ignored repairs, and then
        has no Stop ignoring button of its own, so the flow has to offer it.
        """
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
        ignored = issue is not None and issue.dismissed_version is not None
        return self.async_show_menu(
            step_id="init",
            menu_options=[action, "unignore" if ignored else "ignore"],
            description_placeholders=self._placeholders(),
        )

    def _set_ignored(self, ignore: bool) -> None:
        registry = ir.async_get(self.hass)
        if registry.async_get_issue(DOMAIN, self.issue_id) is not None:
            registry.async_ignore(DOMAIN, self.issue_id, ignore)

    async def async_step_ignore(self, user_input=None) -> FlowResult:
        """Ignore the notice so it does not come back."""
        self._set_ignored(True)
        return self.async_abort(reason="issue_ignored")

    async def async_step_unignore(self, user_input=None) -> FlowResult:
        """Show the notice as a repair again."""
        self._set_ignored(False)
        return self.async_abort(reason="issue_unignored")


class OldCaptureCleanupRepairFlow(_IgnorableRepairFlow):
    """Repair flow for cleaning up old raw capture files."""

    def __init__(
        self,
        data: dict | None,
    ) -> None:
        self.data = data or {}

    async def async_step_init(
        self,
        user_input=None,
    ):
        # Home Assistant calls this with the issue data, which is not form input.
        return self._show_menu("confirm")

    async def async_step_confirm(
        self,
        user_input=None,
    ):
        """Delete raw capture files older than the retention period."""
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
            )

        deleted = await self.hass.async_add_executor_job(
            self._delete_old_captures,
        )

        ir.async_delete_issue(
            self.hass,
            DOMAIN,
            "old_raw_captures",
        )

        return self.async_create_entry(
            title="",
            data={
                "deleted_files": deleted,
            },
        )

    def _delete_old_captures(self):
        """Delete old raw capture files."""
        capture_dir = Path(
            self.hass.config.path(RAW_CAPTURE_DIR)
        )

        cutoff = datetime.now() - timedelta(
            days=CAPTURE_RETENTION_DAYS
        )

        deleted = 0

        if capture_dir.exists():
            for file in capture_dir.glob("*.jsonl"):
                try:
                    if (
                        datetime.fromtimestamp(
                            file.stat().st_mtime
                        )
                        < cutoff
                    ):
                        file.unlink()
                        deleted += 1
                except OSError:
                    continue

        return deleted

class CapturedMeterRepairFlow(RepairsFlow):
    """Repair flow for unsupported meters."""

    def __init__(
        self,
        data: dict | None,
    ) -> None:
        self.data = data or {}

    async def async_step_init(
        self,
        user_input=None,
    ):
        return await self.async_step_confirm()

    async def async_step_confirm(
        self,
        user_input=None,
    ):
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
            )

        entry_id = self.data.get("entry_id")

        if not entry_id:
            ir.async_delete_issue(
                self.hass,
                DOMAIN,
                self.issue_id,
            )

            return self.async_create_entry(
                title="",
                data={},
            )

        entry = self.hass.config_entries.async_get_entry(entry_id)
        hub = getattr(entry, "runtime_data", None)

        if hub is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="integration_not_loaded",
            )

        await hub.dispatcher.capture_manager.async_resolve_captured_meter(
            self.issue_id,
            self.data.get("device_key"),
            self.data.get("capture_path"),
        )

        return self.async_create_entry(
            title="",
            data={},
        )


def _credentials_schema() -> vol.Schema:
    """Certificate and private key, as pasted from the Pulse setup page."""
    multiline = selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT, multiline=True)
    )
    return vol.Schema(
        {
            vol.Required("certificate"): multiline,
            vol.Required("private_key"): multiline,
        }
    )


class _CloudRepairFlow(_IgnorableRepairFlow):
    """Shared plumbing of the Tibber Cloud forwarding repair flows."""

    def __init__(self, data: dict | None) -> None:
        self.data = data or {}

    def _hub(self):
        return getattr(self._entry(), "runtime_data", None)

    def _entry(self):
        return self.hass.config_entries.async_get_entry(self.data.get("entry_id"))

    def _subentry(self):
        entry = self._entry()
        return entry.subentries.get(self.data.get("subentry_id")) if entry else None

    def _finish(self):
        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
        return self.async_create_entry(title="", data={})

    def _finish_if_entry_removed(self) -> FlowResult | None:
        """Close the issue when its hub entry has been removed; nothing is left to fix."""
        if self._entry() is None:
            return self._finish()
        return None


class CloudCertificateRepairFlow(_CloudRepairFlow):
    """Replace the certificate and private key of a Pulse's Tibber Cloud forwarding.

    Used for certificates that are about to expire, have expired, cannot be read, or are
    rejected by Tibber Cloud. The new credentials are tested before they replace the old.
    """

    async def async_step_init(self, user_input=None) -> FlowResult:
        # Home Assistant starts a fix flow with the issue's data as input. That is not
        # form input, so it must not reach the credentials step.
        if self.issue_id == forwarding_issue_id(ISSUE_CERT_EXPIRING, self.data.get("pulse_id", "")):
            # Only the early warning can be ignored. Later stages are new issues with
            # their own IDs, and the other kinds mean forwarding is already broken.
            return self._show_menu("credentials")
        return await self.async_step_credentials()

    async def async_step_credentials(self, user_input=None) -> FlowResult:
        if (finished := self._finish_if_entry_removed()) is not None:
            return finished
        hub, subentry = self._hub(), self._subentry()
        if hub is None or subentry is None:
            return self.async_abort(reason="entry_not_loaded")

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                error = await async_replace_credentials(
                    self.hass,
                    hub,
                    subentry,
                    user_input["certificate"].strip(),
                    user_input["private_key"].strip(),
                )
            except (KeyError, TypeError, ValueError):
                error = "invalid_settings"
            if error is None:
                return self._finish()
            errors["base"] = error

        schema = _credentials_schema()
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(
            step_id="credentials",
            data_schema=schema,
            errors=errors,
            description_placeholders=self._placeholders(),
        )


class CloudConnectionRepairFlow(_CloudRepairFlow):
    """Restart a forwarding that keeps dropping, after an old bridge has been removed."""

    async def async_step_init(self, user_input=None) -> FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None) -> FlowResult:
        if user_input is None:
            return self.async_show_form(step_id="confirm")

        if (finished := self._finish_if_entry_removed()) is not None:
            return finished
        hub = self._hub()
        if hub is None:
            return self.async_abort(reason="entry_not_loaded")
        await hub.async_reset_cloud_connection(self.data["pulse_id"])
        return self._finish()


class CloudBatchingRepairFlow(_CloudRepairFlow):
    """Turn batching on for a forwarded Pulse, or ignore that it is off.

    The command is sent by the hub, so it also works when the batching list is disabled.
    """

    async def async_step_init(self, user_input=None) -> FlowResult:
        # See CloudCertificateRepairFlow: the input of the first call is the issue data.
        if (finished := self._finish_if_entry_removed()) is not None:
            return finished
        return self._show_menu("enable_batching")

    async def async_step_enable_batching(self, user_input=None) -> FlowResult:
        """Runs at once when chosen in the menu; the form is only shown to try again."""
        if (finished := self._finish_if_entry_removed()) is not None:
            return finished
        hub = self._hub()
        if hub is None:
            return self.async_abort(reason="entry_not_loaded")
        try:
            await hub.async_set_batching(self.data["pulse_id"], BatchingMode.ENABLED)
        except HomeAssistantError as err:
            _LOGGER.debug("Could not turn on batching from Repairs: %s", err)
            return self.async_show_form(
                step_id="enable_batching",
                errors={"base": "batching_not_confirmed"},
                description_placeholders=self._placeholders(),
            )
        return self._finish()


class CloudSetupRepairFlow(_CloudRepairFlow):
    """Set up Tibber Cloud forwarding for a newly discovered Pulse."""

    def _abort_unless_ready(self) -> FlowResult | None:
        """Abort when the integration is not loaded or the Pulse is already forwarded."""
        if (finished := self._finish_if_entry_removed()) is not None:
            return finished
        entry = self._entry()
        if self._hub() is None:
            return self.async_abort(reason="entry_not_loaded")
        if any(
            subentry.unique_id == self.data["pulse_id"]
            for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_CLOUD_FORWARDING)
        ):
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="already_configured")
        return None

    async def async_step_init(self, user_input=None) -> FlowResult:
        # See CloudCertificateRepairFlow: the input of the first call is the issue data.
        if (abort := self._abort_unless_ready()) is not None:
            return abort
        return self._show_menu("credentials")

    async def async_step_credentials(self, user_input=None) -> FlowResult:
        if (abort := self._abort_unless_ready()) is not None:
            return abort

        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_create(
                self._entry(), self.data["pulse_id"], self.data["topic"], user_input
            )
            if error is None:
                return self._finish()
            errors["base"] = error

        schema = _credentials_schema()
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(
            step_id="credentials",
            data_schema=schema,
            errors=errors,
            description_placeholders=self._placeholders(),
        )

    async def _async_create(self, entry, pulse_id: str, topic: str, user_input) -> str | None:
        """Test the credentials and add the forwarding. Returns an error key or None."""
        directory = credentials_dir(self.hass.config.path, pulse_id)
        try:
            template = CloudForwardingConfig(
                pulse_id=pulse_id,
                local_publish_topic=topic,
                cert_path=directory / "cert.pem",
                key_path=directory / "key.pem",
            )
        except ValueError:
            return "invalid_settings"

        stage, error = await async_stage_and_test(
            self.hass,
            template,
            user_input["certificate"].strip(),
            user_input["private_key"].strip(),
        )
        if error is not None:
            return error

        await self.hass.async_add_executor_job(commit_staged_credentials, stage, directory)
        # Adding the subentry reloads the integration, which starts the forwarding.
        self.hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType({CONF_PULSE_ID: pulse_id, CONF_LOCAL_TOPIC: topic}),
                subentry_type=SUBENTRY_TYPE_CLOUD_FORWARDING,
                title=f"Pulse {pulse_id}",
                unique_id=pulse_id,
            ),
        )
        return None


class PulseTopicRepairFlow(PulseTopicSteps, _CloudRepairFlow):
    """Set the topic a Pulse listens on when it did not answer on the expected one.

    Uses the steps of the Pulse settings subentry flow and saves the topic as that
    subentry, so the Pulse can be changed there later.
    """

    def _abort_unless_ready(self) -> FlowResult | None:
        """Abort when the integration is not loaded or the Pulse already has settings."""
        if (finished := self._finish_if_entry_removed()) is not None:
            return finished
        entry = self._entry()
        if self._hub() is None:
            return self.async_abort(reason="entry_not_loaded")
        if any(
            subentry.data.get(CONF_PULSE_ID) == self.data["pulse_id"]
            for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_PULSE_SETTINGS)
        ):
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="already_configured")
        return None

    async def async_step_init(self, user_input=None) -> FlowResult:
        # See CloudCertificateRepairFlow: the input of the first call is the issue data.
        if (abort := self._abort_unless_ready()) is not None:
            return abort
        return self._show_menu("topic")

    async def async_step_topic(self, user_input=None) -> FlowResult:
        if (abort := self._abort_unless_ready()) is not None:
            return abort
        self._pulse_id = self.data["pulse_id"]
        self._publish_topic = self.data.get("topic")
        self._form_step = "topic"
        return await self._async_topic_step(user_input, self._default_topic(self._publish_topic))

    def _async_finish(self) -> FlowResult:
        # Adding the subentry reloads the integration, which uses the new topic.
        self.hass.config_entries.async_add_subentry(
            self._entry(),
            ConfigSubentry(
                data=MappingProxyType(
                    {CONF_PULSE_ID: self._pulse_id, CONF_PULSE_RECEIVE_TOPIC: self._topic}
                ),
                subentry_type=SUBENTRY_TYPE_PULSE_SETTINGS,
                title=f"Pulse {self._pulse_id}",
                unique_id=pulse_settings_unique_id(self._pulse_id),
            ),
        )
        return self._finish()


REPAIR_FLOWS = {
    "old_raw_captures": OldCaptureCleanupRepairFlow,
    "unsupported_meter_*": CapturedMeterRepairFlow,
    "raw_capture_saved_*": CapturedMeterRepairFlow,
    "cloud_certificate_*": CloudCertificateRepairFlow,
    "cloud_auth_rejected_*": CloudCertificateRepairFlow,
    "cloud_connection_unstable_*": CloudConnectionRepairFlow,
    "cloud_batching_off_*": CloudBatchingRepairFlow,
    "cloud_pulse_discovered_*": CloudSetupRepairFlow,
    "pulse_no_answer_*": PulseTopicRepairFlow,
}

async def async_create_fix_flow(
    hass,
    issue_id: str,
    data: dict | None,
) -> RepairsFlow:
    """Create repair flow."""

    for pattern, flow_cls in REPAIR_FLOWS.items():
        if fnmatch(issue_id, pattern):
            return flow_cls(data)

    raise HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="unsupported_repair_issue",
        translation_placeholders={"issue_id": issue_id},
    )