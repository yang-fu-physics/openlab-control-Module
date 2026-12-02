"""Kelvinion Ultra independent inputs and all sixteen external scanner inputs."""

from copy import deepcopy
from collections.abc import Mapping

from pyvisa.errors import VisaIOError
from labcontrol.formatting import require_precision
from labcontrol.module_api import ModuleError

from . import kelvinion_ultra as instrument
from .constants import (
    CHANNELS, EXTERNAL_CHANNELS, FREQUENCIES, CURRENT_RANGES, VOLTAGE_RANGES,
    RESISTANCE_RANGES, default_channel, default_settings,
)


class Module:
    columns = {
        "R1": "Ohm", "Current1": "A", "VoltageRange1": "V", "ResistanceRange1": "Ohm",
        "R2": "Ohm", "Current2": "A", "VoltageRange2": "V", "ResistanceRange2": "Ohm",
        "R3": "Ohm", "Current3": "A", "VoltageRange3": "V", "ResistanceRange3": "Ohm",
        "R4": "Ohm", "Current4": "A", "VoltageRange4": "V", "ResistanceRange4": "Ohm",
        "R5": "Ohm", "Current5": "A", "VoltageRange5": "V", "ResistanceRange5": "Ohm",
        "R6": "Ohm", "Current6": "A", "VoltageRange6": "V", "ResistanceRange6": "Ohm",
        "R7": "Ohm", "Current7": "A", "VoltageRange7": "V", "ResistanceRange7": "Ohm",
        "R8": "Ohm", "Current8": "A", "VoltageRange8": "V", "ResistanceRange8": "Ohm",
        "R9": "Ohm", "Current9": "A", "VoltageRange9": "V", "ResistanceRange9": "Ohm",
        "R10": "Ohm", "Current10": "A", "VoltageRange10": "V", "ResistanceRange10": "Ohm",
        "R11": "Ohm", "Current11": "A", "VoltageRange11": "V", "ResistanceRange11": "Ohm",
        "R12": "Ohm", "Current12": "A", "VoltageRange12": "V", "ResistanceRange12": "Ohm",
        "R13": "Ohm", "Current13": "A", "VoltageRange13": "V", "ResistanceRange13": "Ohm",
        "R14": "Ohm", "Current14": "A", "VoltageRange14": "V", "ResistanceRange14": "Ohm",
        "R15": "Ohm", "Current15": "A", "VoltageRange15": "V", "ResistanceRange15": "Ohm",
        "R16": "Ohm", "Current16": "A", "VoltageRange16": "V", "ResistanceRange16": "Ohm",
        "R17": "Ohm", "Current17": "A", "VoltageRange17": "V", "ResistanceRange17": "Ohm",
        "R18": "Ohm", "Current18": "A", "VoltageRange18": "V", "ResistanceRange18": "Ohm",
        "R19": "Ohm", "Current19": "A", "VoltageRange19": "V", "ResistanceRange19": "Ohm",
        "StatusCode": "",
    }
    display_columns = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R19")

    def __init__(self, transport_factory=None):
        self._transport_factory = transport_factory or instrument.open_transport
        self.transport = None
        self.applied_settings = {}
        self.managed_channels = []
        self.scanner_owned = False
        self.io_timeout = 1.0
        self.deadline = 0.0
        self.identity = ""
        self.sequence_active = False

    @property
    def slots(self):
        return tuple(index for index, channel in enumerate(CHANNELS, 1)
                     if self.applied_settings and self.applied_settings["channels"][channel]["enabled"])

    def open(self, api):
        api.resources()
        return self._status(api)

    def configure(self, settings, api):
        desired = self._validate_settings(settings, api)
        self.deadline = api.active_monotonic() + api.timeout
        address = api.resource_address(desired["resource"])
        self.close(api)
        self.io_timeout = desired["io_timeout_seconds"]
        self._check_time(api)
        self.transport = self._transport_factory(address, desired["io_timeout_seconds"])
        try:
            self.identity = instrument.validate_identity(self._query(instrument.IDENTIFY, api))
            enabled = [ch for ch in CHANNELS if desired["channels"][ch]["enabled"]]
            lock = instrument.scanner_lock(self._query(instrument.SCANNER_LOCK_QUERY, api))
            external = any(ch in EXTERNAL_CHANNELS for ch in enabled)
            if external and lock is None:
                raise ModuleError("External scanner is not attached (NULL reply)", "ULTRA_SCANNER_MISSING")
            if lock is not None and "A" in enabled:
                raise ModuleError("The scanner occupies input A; select A01-A16 instead", "ULTRA_INPUT_CONFLICT")
            self.scanner_owned = external
            self.managed_channels = [ch for ch in enabled if ch not in EXTERNAL_CHANNELS]
            if external:
                # The scanner is shared hardware. Clear the whole scan list so
                # an unselected old input cannot resume excitation on unlock.
                self.managed_channels += list(EXTERNAL_CHANNELS)
            self._off_all()
            for channel in enabled:
                for command, parameter, expected in instrument.channel_commands(channel, desired["channels"][channel]):
                    self._write(command, api)
                    self._expect(parameter, channel, expected, api)
                self._settling(channel, desired, api, check_remaining=False)
            self._off_all()
        except Exception as exc:
            if isinstance(exc, ModuleError) and exc.code == "ULTRA_OFF_FAILED":
                self._release_transport()
            else:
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
            supplied = values["channels"]
            if not isinstance(supplied, Mapping) or not set(supplied) <= set(CHANNELS):
                raise ValueError("Channels must be A/B/C or A01-A16")
            channels = {ch: default_channel(ch) | dict(supplied.get(ch, {})) for ch in CHANNELS}
            values["channels"] = channels
            for channel in CHANNELS:
                item = channels[channel]
                for key in ("enabled", "filter_enabled", "common_mode_reduction"):
                    if not isinstance(item[key], bool):
                        raise ValueError(f"{channel}: {key} must be boolean")
                for key, table in (("current_range", CURRENT_RANGES), ("voltage_range", VOLTAGE_RANGES),
                                   ("resistance_range", RESISTANCE_RANGES)):
                    code = item[key]
                    if type(code) is not int:
                        raise ValueError(f"{channel}: {key} must be an integer hardware code")
                    instrument.range_value(str(code), table)
                if item["sensor_type"] not in {"NTC_RTD", "PTC_RTD"}:
                    raise ValueError(f"{channel}: invalid sensor type")
                if item["mode"] not in {"I", "V"} or item["autorange"] not in {"A", "M"}:
                    raise ValueError(f"{channel}: select I/V control and Auto/Manual resistance range")
                if item["frequency"] not in FREQUENCIES:
                    raise ValueError(f"{channel}: select a supported frequency")
                for key in ("pause_seconds", "filter_seconds", "filter_window_percent", "dwell_seconds"):
                    value = instrument.number(str(item[key]))
                    require_precision(value, 1, key)
                    if value < 0 or key == "filter_window_percent" and value > 100:
                        raise ValueError(f"{channel}: invalid {key}")
                    item[key] = value
            enabled = [ch for ch in CHANNELS if channels[ch]["enabled"]]
            if not enabled:
                raise ValueError("Enable at least one input")
            external = any(ch in EXTERNAL_CHANNELS for ch in enabled)
            if external and "A" in enabled:
                raise ValueError("A and A01-A16 share input A; disable A when using the scanner")
            direct = sum(ch not in EXTERNAL_CHANNELS for ch in enabled)
            cleanup = 2 * direct + (3 * len(EXTERNAL_CHANNELS) + 3 if external else 0)
            if (cleanup + (25 if external else 14)) * values["io_timeout_seconds"] >= api.timeout:
                raise ValueError("I/O timeout leaves insufficient operation time for reading and full cleanup; "
                                 "reduce it or increase operation_timeout_seconds")
        except (KeyError, TypeError, ValueError) as exc:
            raise ModuleError(str(exc), "ULTRA_INVALID_SETTINGS") from exc
        return deepcopy(values)

    def _require_ready(self):
        if self.transport is None or not self.applied_settings:
            raise ModuleError("Apply Settings before measurement", "ULTRA_NOT_APPLIED")

    def _write(self, command, api):
        api.checkpoint()
        self._check_time(api)
        try:
            self.transport.write(command)
        except (OSError, VisaIOError) as exc:
            raise ModuleError(f"Ultra write result uncertain; not replayed: {command}: {exc}",
                              "ULTRA_WRITE_UNCERTAIN", command) from exc

    def _query(self, command, api):
        api.checkpoint()
        self._check_time(api)
        try:
            return self.transport.query(command)
        except (OSError, VisaIOError) as exc:
            raise ModuleError(f"Ultra communication failed: {command}: {exc}",
                              "ULTRA_COMMUNICATION_FAILED", command) from exc

    def _read(self, parameter, channel, api):
        return instrument.payload(self._query(instrument.read_command(parameter, channel), api))

    def _expect(self, parameter, channel, expected, api):
        query_parameter = "F" if parameter.startswith("F:") else parameter
        try:
            actual = instrument.readback_value(parameter, self._query(instrument.read_command(query_parameter, channel), api))
        except ValueError as exc:
            raise ModuleError(f"{channel} {parameter}: invalid setting readback: {exc}",
                              "ULTRA_READBACK_INVALID", channel) from exc
        if actual != expected:
            raise ModuleError(f"{channel} {parameter}: expected {expected!r}, received {actual!r}",
                              "ULTRA_READBACK_MISMATCH", channel)

    def _cleanup_calls(self):
        return 2 * len(self.managed_channels) + (len(EXTERNAL_CHANNELS) + 3 if self.scanner_owned else 0)

    def _check_time(self, api):
        if api.active_monotonic() + (self._cleanup_calls() + 1) * self.io_timeout >= self.deadline:
            raise ModuleError("Insufficient operation time; full OFF cleanup is reserved", "ULTRA_OPERATION_TIMEOUT")

    def _settling(self, channel, settings, api, *, check_remaining=True):
        seconds = instrument.settling_seconds(self._read("CP", channel, api), self._read("F", channel, api))
        external = channel in EXTERNAL_CHANNELS
        if external:
            dwell = instrument.number(self._read("WP", channel, api))
            if dwell < 0:
                raise ValueError("Scanner dwell must be nonnegative")
            seconds += dwell
        seconds += settings["extra_settle_seconds"]
        calls = self._cleanup_calls() + (25 if external else 14)
        available = self.deadline - api.active_monotonic() if check_remaining else api.timeout
        if seconds + calls * settings["io_timeout_seconds"] >= available:
            raise ModuleError("Change Pause + Filter Settle exceed the operation budget; "
                              "adjust waiting/I/O settings or increase operation_timeout_seconds",
                              "ULTRA_SETTLE_TIMEOUT", channel)
        return seconds

    def measure(self, slot, api):
        self._require_ready()
        self.deadline = api.active_monotonic() + api.timeout
        if slot not in self.slots:
            raise ModuleError(f"Disabled or invalid Ultra slot: {slot}", "ULTRA_INVALID_SLOT")
        channel = CHANNELS[slot - 1]
        settings = self.applied_settings["channels"][channel]
        external = channel in EXTERNAL_CHANNELS
        controlled = "I" if settings["mode"] == "I" else "V"
        excitation = settings["current_range" if controlled == "I" else "voltage_range"]
        try:
            self._off_all()
            self._expect("CTRL", channel, settings["mode"], api)
            self._expect(controlled, channel, excitation, api)
            self._expect("AUTO", channel, settings["autorange"], api)
            delay = self._settling(channel, self.applied_settings, api)
            self._write(instrument.sensor_command(channel, settings["sensor_type"]), api)
            self._expect("T", channel, settings["sensor_type"], api)
            if external:
                self._write(instrument.scanner_channel_command(channel, True), api)
                self._write(instrument.scanner_lock_command(channel), api)
                self._check_scanner(channel, api, settled=False)
            api.sleep(delay)
            # Detect front-panel changes during settling before accepting a row.
            self._expect("CTRL", channel, settings["mode"], api)
            self._expect(controlled, channel, excitation, api)
            self._expect("AUTO", channel, settings["autorange"], api)
            self._expect("FREQ", channel, settings["frequency"], api)
            self._expect("T", channel, settings["sensor_type"], api)
            if settings["autorange"] == "M":
                self._expect("R", channel, settings["resistance_range"], api)
            if external:
                self._check_scanner(channel, api)
            try:
                resistance = instrument.number(self._read("S", channel, api))
                current = instrument.range_value(self._read("I", channel, api), CURRENT_RANGES)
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
                    f"Current{slot}": current,
                    f"VoltageRange{slot}": voltage_range,
                    f"ResistanceRange{slot}": resistance_range,
                    "StatusCode": 0,
                }
            if external:
                self._check_scanner(channel, api)
        finally:
            # No checkpoints here: Stop must still allow OFF and its readback.
            self._off_all()
        api.status({"Last Channel": channel, "Last Reading": row})
        return row

    def _check_scanner(self, channel, api, *, settled=True):
        lock = instrument.scanner_lock(self._query(instrument.SCANNER_LOCK_QUERY, api))
        # LOCK acknowledges the requested selection; PULL_CH may lag until the
        # switch/pause has completed. Require the actual channel after settling.
        current = instrument.payload(self._query(instrument.SCANNER_CURRENT_QUERY, api)) if settled else None
        enabled = instrument.scanner_channels(self._query(instrument.SCANNER_ON_QUERY, api))
        if lock != int(channel[1:]) or settled and current != channel or enabled != {channel}:
            raise ModuleError(f"Scanner selection mismatch: lock={lock}, current={current!r}, enabled={sorted(enabled)}",
                              "ULTRA_SCANNER_STATE_CHANGED", channel)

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
            if channel in EXTERNAL_CHANNELS:
                try:
                    self.transport.write(instrument.scanner_channel_command(channel, False))
                except Exception as exc:
                    errors.append(f"{channel} CHOFF: {type(exc).__name__}: {exc}")
        if self.scanner_owned:
            try:
                enabled = instrument.scanner_channels(self.transport.query(instrument.SCANNER_ON_QUERY))
                if enabled:
                    raise ValueError(f"scan channels still enabled: {sorted(enabled)}")
            except Exception as exc:
                errors.append(f"scan list: {type(exc).__name__}: {exc}")
            try:
                # Unlock only after attempting OFF for every scanner input.
                self.transport.write(instrument.SCANNER_UNLOCK)
                lock = instrument.scanner_lock(self.transport.query(instrument.SCANNER_LOCK_QUERY))
                if lock != 0:
                    raise ValueError(f"expected unlocked (0), received {lock!r}")
            except Exception as exc:
                errors.append(f"unlock: {type(exc).__name__}: {exc}")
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
            "Scanner": "Controlled; A01-A16" if self.scanner_owned else "Not controlled",
        }
        api.status(status)
        return status

    def close(self, api):
        self.sequence_active = False
        try:
            self._off_all()
        finally:
            self._release_transport()
        return self._status(api)

    def _release_transport(self):
        transport = self.transport
        self.transport = None
        self.applied_settings = {}
        self.managed_channels = []
        self.scanner_owned = False
        self.identity = ""
        if transport is not None:
            transport.close()
