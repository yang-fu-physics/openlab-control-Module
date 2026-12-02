"""Kelvinion Ultra A/B/C current-mode resistance measurements.

Only verified SET:T / SET:I commands are used. Select current mode on the
instrument before Apply; other instrument settings are read, never guessed.
"""

from copy import deepcopy
from collections.abc import Mapping

from pyvisa.errors import VisaIOError
from labcontrol.formatting import require_precision
from labcontrol.module_api import ModuleError

from . import kelvinion_ultra as instrument
from .constants import CURRENT_RANGES, VOLTAGE_RANGES, RESISTANCE_RANGES, default_settings


class Module:
    columns = {
        "R1": "Ohm", "Current1": "A", "VoltageRange1": "V", "ResistanceRange1": "Ohm",
        "R2": "Ohm", "Current2": "A", "VoltageRange2": "V", "ResistanceRange2": "Ohm",
        "R3": "Ohm", "Current3": "A", "VoltageRange3": "V", "ResistanceRange3": "Ohm",
        "StatusCode": "",
    }
    display_columns = ("R1", "R2", "R3")

    def __init__(self, transport_factory=None):
        self._transport_factory = transport_factory or instrument.open_transport
        self.transport = None
        self.applied_settings = {}
        self.managed_channels = []
        self.identity = ""
        self.sequence_active = False

    @property
    def slots(self):
        return tuple(index for index, channel in enumerate("ABC", 1)
                     if self.applied_settings and self.applied_settings["channels"][channel]["enabled"])

    def open(self, api):
        api.resources()
        return self._status(api)

    def configure(self, settings, api):
        desired = self._validate_settings(settings, api)
        address = api.resource_address(desired["resource"])
        self.close(api)
        self.transport = self._transport_factory(address, desired["io_timeout_seconds"])
        try:
            self.identity = instrument.validate_identity(self._query(instrument.IDENTIFY, api))
            enabled = [ch for ch in "ABC" if desired["channels"][ch]["enabled"]]
            # Establish mode before changing any settings; mode SET syntax is not
            # specified in the supplied manual. Voltage mode cannot guarantee I.
            for channel in enabled:
                self._expect("CTRL", channel, "I", api)
            self.managed_channels = enabled
            self._off_all()
            for channel in enabled:
                settings = desired["channels"][channel]
                self._write(instrument.current_command(channel, settings["current_range"]), api)
                self._expect("I", channel, str(settings["current_range"]), api)
                self._settling(channel, desired, api)
        except Exception:
            self.close(api)
            raise
        self.applied_settings = deepcopy(desired)
        return self._status(api)

    def _validate_settings(self, settings, api):
        values = default_settings()
        values.update(settings)
        try:
            if not isinstance(values["resource"], str) or not values["resource"].strip():
                raise ValueError("Select a Measurement resource")
            for key, low, high in (("io_timeout_seconds", .1, 30), ("extra_settle_seconds", 0, 300)):
                value = instrument.number(str(values[key]))
                require_precision(value, 1, key)
                if not low <= value <= high:
                    raise ValueError(f"{key} must be between {low} and {high}")
                values[key] = value
            channels = values["channels"]
            if not isinstance(channels, Mapping) or set(channels) != set("ABC"):
                raise ValueError("channels must contain A, B and C")
            for channel in "ABC":
                item = channels[channel]
                if not isinstance(item["enabled"], bool):
                    raise ValueError(f"{channel}: enabled must be boolean")
                code = item["current_range"]
                if isinstance(code, bool) or not isinstance(code, int):
                    raise ValueError(f"{channel}: current_range must be an integer hardware code")
                instrument.range_value(str(code), CURRENT_RANGES)
                if item["sensor_type"] not in {"NTC_RTD", "PTC_RTD"}:
                    raise ValueError(f"{channel}: invalid sensor type")
            count = sum(item["enabled"] for item in channels.values())
            if not count:
                raise ValueError("Enable at least one input")
            # Configure: IDN, mode, OFF+readback, I+readback, CP and F;
            # reserve another OFF+readback per channel for failure cleanup.
            if (1 + 9 * count) * values["io_timeout_seconds"] >= api.timeout:
                raise ValueError("I/O timeout does not leave time for Apply and cleanup")
        except (KeyError, TypeError, ValueError) as exc:
            raise ModuleError(str(exc), "ULTRA_INVALID_SETTINGS") from exc
        return deepcopy(values)

    def _require_ready(self):
        if self.transport is None or not self.applied_settings:
            raise ModuleError("Apply Settings before measurement", "ULTRA_NOT_APPLIED")

    def _write(self, command, api):
        api.checkpoint()
        try:
            self.transport.write(command)
        except (OSError, VisaIOError) as exc:
            raise ModuleError(f"Ultra write result uncertain; not replayed: {command}: {exc}",
                              "ULTRA_WRITE_UNCERTAIN", command) from exc

    def _query(self, command, api):
        api.checkpoint()
        try:
            return self.transport.query(command)
        except (OSError, VisaIOError) as exc:
            raise ModuleError(f"Ultra communication failed: {command}: {exc}",
                              "ULTRA_COMMUNICATION_FAILED", command) from exc

    def _read(self, parameter, channel, api):
        return instrument.payload(self._query(instrument.read_command(parameter, channel), api))

    def _expect(self, parameter, channel, expected, api):
        actual = self._read(parameter, channel, api)
        if actual != expected:
            raise ModuleError(f"{channel} {parameter}: expected {expected!r}, received {actual!r}",
                              "ULTRA_READBACK_MISMATCH", channel)

    def _settling(self, channel, settings, api):
        seconds = instrument.settling_seconds(self._read("CP", channel, api), self._read("F", channel, api))
        seconds += settings["extra_settle_seconds"]
        # Include OFF/readback for every managed channel before and after a row.
        calls = 12 + 4 * sum(item["enabled"] for item in settings["channels"].values())
        if seconds + calls * settings["io_timeout_seconds"] >= api.timeout:
            raise ModuleError("Change Pause + Filter Settle exceed the operation budget; "
                              "adjust the instrument filter or the module timeout",
                              "ULTRA_SETTLE_TIMEOUT", channel)
        return seconds

    def measure(self, slot, api):
        self._require_ready()
        if slot not in self.slots:
            raise ModuleError(f"Disabled or invalid Ultra slot: {slot}", "ULTRA_INVALID_SLOT")
        channel = "ABC"[slot - 1]
        settings = self.applied_settings["channels"][channel]
        try:
            self._off_all()
            self._expect("CTRL", channel, "I", api)
            self._expect("I", channel, str(settings["current_range"]), api)
            delay = self._settling(channel, self.applied_settings, api)
            self._write(instrument.sensor_command(channel, settings["sensor_type"]), api)
            self._expect("T", channel, settings["sensor_type"], api)
            api.sleep(delay)
            # Detect front-panel changes during settling before accepting a row.
            self._expect("CTRL", channel, "I", api)
            self._expect("I", channel, str(settings["current_range"]), api)
            self._expect("T", channel, settings["sensor_type"], api)
            try:
                resistance = instrument.number(self._read("S", channel, api))
                voltage_range = instrument.range_value(self._read("V", channel, api), VOLTAGE_RANGES)
                resistance_range = instrument.range_value(self._read("R", channel, api), RESISTANCE_RANGES)
            except ValueError as exc:
                # A complete invalid reading is a data error, not a lost link.
                api.warn("ULTRA_INVALID_READING", str(exc), channel)
                row = {"StatusCode": 1}
            else:
                api.warn("ULTRA_INVALID_READING", None, channel)
                row = {
                    f"R{slot}": resistance,
                    f"Current{slot}": instrument.range_value(str(settings["current_range"]), CURRENT_RANGES),
                    f"VoltageRange{slot}": voltage_range,
                    f"ResistanceRange{slot}": resistance_range,
                    "StatusCode": 0,
                }
        finally:
            # No checkpoints here: Stop must still allow OFF and its readback.
            self._off_all()
        api.status({"Last Channel": channel, "Last Reading": row})
        return row

    def _off_all(self):
        errors = []
        for channel in self.managed_channels:
            try:
                self.transport.write(instrument.sensor_command(channel, "OFF"))
                actual = instrument.payload(self.transport.query(instrument.read_command("T", channel)))
                if actual != "OFF":
                    raise ValueError(f"expected OFF, received {actual!r}")
            except Exception as exc:
                # Continue cleanup of other inputs; report every failure.
                errors.append(f"{channel}: {type(exc).__name__}: {exc}")
        if errors:
            raise ModuleError("Ultra excitation OFF unconfirmed: " + "; ".join(errors), "ULTRA_OFF_FAILED")

    def on_event(self, event, data, api):
        if event == "run_start":
            self._require_ready()
            self._off_all()
            self.sequence_active = True
        elif event == "run_end":
            self.sequence_active = False
            self._off_all()
        elif event != "status":
            return {}
        return self._status(api)

    def _status(self, api):
        status = {
            "Connection": "Connected" if self.transport is not None else "Disconnected",
            "Identity": self.identity,
            "Applied Settings": "Applied" if self.applied_settings else "Not applied",
            "Sequence": "Running" if self.sequence_active else "Idle",
        }
        api.status(status)
        return status

    def close(self, api):
        self.sequence_active = False
        try:
            self._off_all()
        finally:
            transport = self.transport
            self.transport = None
            self.applied_settings = {}
            self.managed_channels = []
            self.identity = ""
            if transport is not None:
                transport.close()
        return self._status(api)
