"""One SR830 per instance: external reference, selected harmonic, software ranging.

The instrument's Sine Out cannot be switched off or set to zero. This module
does not own that output; use an independent source such as the 6221 AC module.
"""

from copy import deepcopy

from labcontrol.formatting import require_precision
from labcontrol.module_api import ModuleError

from .sr830 import (
    BAUD_RATES, FILTER_WAIT_MULTIPLIERS, HIGH_RESERVE, LOW_NOISE, NORMAL_RESERVE,
    OVERLOAD_BITS, PARITIES, SETTINGS, SENSITIVITY_VOLTS, TIME_CONSTANT_SECONDS,
    UNLOCK_BIT, LockIn,
)


def default_settings():
    return {
        "resource": "", "baud": 9600, "parity": "none", "io_timeout": .5,
        "reference_slope": 1, "phase": 0., "harmonic": 1,
        **{key: default for key, _command, _label, _choices, default in SETTINGS},
    }


class Module:
    columns = {
        "X": "V", "Y": "V", "R": "V", "Theta": "degree",
        "Harmonic": "", "ReferenceFrequency": "Hz", "DetectionFrequency": "Hz",
        "Sensitivity": "V", "Reserve": "", "LIAStatus": "", "StatusCode": "",
    }
    display_columns = ("X", "Y", "R", "Theta")
    slots = 1
    sequence_commands = [{
        "id": "auto_range", "label": "Auto Range", "kind": "command",
        "description": "Search sensitivity at fixed excitation and filter settings; optionally optimize dynamic reserve. Measure keeps the selected range.",
        "fields": [{"name": "auto_reserve", "label": "Optimize dynamic reserve after ranging", "type": "bool", "default": True}],
    }]

    def __init__(self, lockin_factory=LockIn):
        self.lockin_factory = lockin_factory
        self.lockin = None
        self.settings = None
        self.identity = ""
        self.active = False
        self.auto_ranged = False
        self.range_filter = None
        self.settle_pending = False
        self.latest = {}

    def open(self, api):
        api.resources()
        return self._status()

    def configure(self, settings, api):
        values = default_settings() | dict(settings)
        try:
            timeout = require_precision(values["io_timeout"], 1, "I/O timeout")
            if not .1 <= timeout <= 5 or 40 * timeout >= api.timeout:
                raise ValueError("I/O timeout must be 0.1–5.0 s and leave time for Apply")
            values["io_timeout"] = timeout
            if values["baud"] not in BAUD_RATES or values["parity"] not in PARITIES:
                raise ValueError("Select a supported RS-232 baud rate and parity")
            for key, _command, label, options, _default in SETTINGS:
                if type(values[key]) is not int or not 0 <= values[key] < len(options):
                    raise ValueError(f"Invalid {label}")
            if type(values["reference_slope"]) is not int or values["reference_slope"] not in (0, 1, 2):
                raise ValueError("Select Sine, TTL rising or TTL falling reference")
            phase = require_precision(values["phase"], 2, "Phase")
            if not -180 <= phase < 180:
                raise ValueError("Phase must be at least −180° and below 180°")
            values["phase"] = phase
            if type(values["harmonic"]) is not int or not 1 <= values["harmonic"] <= 19999:
                raise ValueError("Harmonic must be an integer from 1 to 19999")
            address = api.resource_address(values["resource"])
            if not address.upper().startswith(("GPIB", "ASRL")):
                raise ValueError("Select the SR830 GPIB or RS-232 VISA resource")
        except (KeyError, TypeError, ValueError) as exc:
            raise ModuleError(str(exc), "SR830_INVALID_SETTINGS") from exc
        self.close(api)
        try:
            self.lockin = self.lockin_factory(address, timeout, values["baud"], values["parity"])
            self.identity = self.lockin.identify()
            self.lockin.configure(values, api.checkpoint)
        except Exception:
            self.close(api)
            raise
        self.settings = deepcopy(values)
        self.settle_pending = True
        api.warn("SR830_AUTO_RANGE_UNCONVERGED", None)
        return self._status()

    def on_event(self, event, data, api):
        if event == "run_start":
            if self.settings is None:
                raise ModuleError("Apply settings before starting SEQ", "SR830_NOT_CONFIGURED")
            self.active = True
            self.auto_ranged = False
            self.settle_pending = True
        elif event == "run_end":
            self.active = False
            self.auto_ranged = False
        return self._status()

    def _require_active(self):
        if not self.active:
            raise ModuleError("Start a sequence with applied settings first", "SR830_NOT_READY")

    def _wait_seconds(self, filters):
        time_constant, slope, sync = filters
        wait = TIME_CONSTANT_SECONDS[time_constant] * FILTER_WAIT_MULTIPLIERS[slope]
        if sync:
            frequency = self.lockin.read_frequency()
            harmonic = self.lockin.read_harmonic()
            # A synchronous filter averages one detection period, in series with LPF.
            wait += 1 / (frequency * harmonic)
        return wait

    def _wait(self, seconds, deadline, api):
        if api.active_monotonic() + seconds + 20 * self.settings["io_timeout"] >= deadline:
            raise ModuleError("Insufficient operation time for full SR830 filter settling; "
                              "increase operation_timeout_seconds", "SR830_SETTLE_TIMEOUT")
        api.sleep(seconds)

    def _check_range(self, filters, deadline, api):
        if self.lockin.read_filter() != filters:
            raise ModuleError("SR830 time constant, slope or sync changed during ranging", "SR830_FILTER_CHANGED")
        # LIAS? reads necessarily clear the latch. Record the old events, then
        # inspect a new, fully settled interval; never send *CLS to hide overload.
        baseline = self.lockin.status_code()
        api.status({"LIA Events Before Settling": baseline})
        if baseline & UNLOCK_BIT:
            raise ModuleError("Auto Range requires a locked external reference", "SR830_REFERENCE_UNLOCKED")
        self._wait(self._wait_seconds(filters), deadline, api)
        if self.lockin.read_filter() != filters:
            raise ModuleError("SR830 filter changed while settling", "SR830_FILTER_CHANGED")
        sample = self.lockin.read_sample()
        status = sample[-1]
        api.status({"LIA Events After Settling": status})
        if status & UNLOCK_BIT:
            raise ModuleError("Reference unlocked during Auto Range", "SR830_REFERENCE_UNLOCKED")
        if status & 48 or self.lockin.read_filter() != filters:
            raise ModuleError("Detection frequency range/filter changed during sampling", "SR830_FILTER_CHANGED")
        if sample[-2] != self.settings["harmonic"]:
            raise ModuleError("Detection harmonic changed during Auto Range", "SR830_HARMONIC_CHANGED")
        return None if status & OVERLOAD_BITS else sample[2]

    def _search_range(self, filters, deadline, optimize, api):
        _reserve, sensitivity = self.lockin.read_gain()
        api.checkpoint()
        self.lockin.set_reserve(HIGH_RESERVE)
        floor, last_safe, confirmed = 0, None, None
        for _ in range(10):
            magnitude = self._check_range(filters, deadline, api)
            if magnitude is None:
                floor = max(floor, sensitivity + 1)
                if sensitivity == len(SENSITIVITY_VOLTS) - 1:
                    raise ModuleError("Overload at maximum sensitivity range", "SR830_AUTO_RANGE_UNCONVERGED")
                target = sensitivity + 1
                if last_safe is None:
                    target = next((index for index in range(target, len(SENSITIVITY_VOLTS))
                                   if SENSITIVITY_VOLTS[index] >= 10 * SENSITIVITY_VOLTS[sensitivity]),
                                  len(SENSITIVITY_VOLTS) - 1)
            else:
                last_safe = sensitivity
                occupancy = magnitude / SENSITIVITY_VOLTS[sensitivity]
                if .2 <= occupancy <= .8:
                    if confirmed == sensitivity:
                        break
                    confirmed = sensitivity
                    continue
                if occupancy > .8:
                    if sensitivity == len(SENSITIVITY_VOLTS) - 1:
                        raise ModuleError("Signal exceeds 80% of maximum range", "SR830_AUTO_RANGE_UNCONVERGED")
                    target = sensitivity + 1
                else:
                    candidates = [index for index in range(floor, len(SENSITIVITY_VOLTS))
                                  if .2 <= magnitude / SENSITIVITY_VOLTS[index] <= .8]
                    if not candidates:
                        raise ModuleError("No range meets 20–80% occupancy", "SR830_AUTO_RANGE_UNCONVERGED")
                    target = min(candidates, key=lambda index: abs(magnitude / SENSITIVITY_VOLTS[index] - .55))
            confirmed = None
            api.checkpoint()
            self.lockin.set_sensitivity(target)
            sensitivity = target
        else:
            raise ModuleError("Range search exceeded ten checks", "SR830_AUTO_RANGE_UNCONVERGED")
        reserve = HIGH_RESERVE
        if optimize:
            for candidate in (NORMAL_RESERVE, LOW_NOISE):
                api.checkpoint()
                self.lockin.set_reserve(candidate)
                magnitude = self._check_range(filters, deadline, api)
                if magnitude is None or not .2 <= magnitude / SENSITIVITY_VOLTS[sensitivity] <= .8:
                    self.lockin.set_reserve(reserve)
                    magnitude = self._check_range(filters, deadline, api)
                    if magnitude is None or not .2 <= magnitude / SENSITIVITY_VOLTS[sensitivity] <= .8:
                        raise ModuleError("Previous safe reserve no longer passes", "SR830_AUTO_RANGE_UNCONVERGED")
                    break
                reserve = candidate
        return reserve, sensitivity

    def execute_sequence_command(self, command_id, parameters, api):
        self._require_active()
        if command_id != "auto_range":
            raise ModuleError(f"Unsupported SR830 command: {command_id}", "SR830_UNKNOWN_COMMAND")
        optimize = parameters["auto_reserve"]
        if type(optimize) is not bool:
            raise ModuleError("Optimize reserve must be boolean", "SR830_INVALID_AUTO_RANGE")
        self.auto_ranged = False
        self.settle_pending = True
        deadline = api.active_monotonic() + api.timeout
        filters = self.lockin.read_filter()
        wait = self._wait_seconds(filters)
        status = self.lockin.status_code()
        api.status({"LIA Events Before Ranging": status})
        if status & UNLOCK_BIT:
            raise ModuleError("Auto Range requires a locked external reference", "SR830_REFERENCE_UNLOCKED")
        checks = 5 if optimize else 3
        if checks * (wait + 22 * self.settings["io_timeout"]) + 10 * self.settings["io_timeout"] >= api.timeout:
            raise ModuleError("Auto Range needs more time for unchanged filter settling; "
                              "increase operation_timeout_seconds", "SR830_SETTLE_TIMEOUT")
        try:
            expected = self._search_range(filters, deadline, optimize, api)
            if self.lockin.read_gain() != expected:
                raise ModuleError("SR830 range changed during search", "SR830_RANGE_CHANGED")
            magnitude = self._check_range(filters, deadline, api)
            if magnitude is None or not .2 <= magnitude / SENSITIVITY_VOLTS[expected[1]] <= .8:
                raise ModuleError("Final range verification failed", "SR830_AUTO_RANGE_UNCONVERGED")
        except ModuleError as exc:
            if exc.code != "SR830_AUTO_RANGE_UNCONVERGED":
                raise
            api.warn("SR830_AUTO_RANGE_UNCONVERGED", str(exc) + "; keeping actual settings")
        else:
            self.auto_ranged = True
            self.range_filter = filters
            self.settle_pending = False
            api.warn("SR830_AUTO_RANGE_UNCONVERGED", None)
        reserve, sensitivity = self.lockin.read_gain()
        if self.auto_ranged and (reserve, sensitivity) != expected:
            self.auto_ranged = False
            raise ModuleError("Range changed during final verification", "SR830_RANGE_CHANGED")
        self.settings.update(reserve=reserve, sensitivity=sensitivity)
        self.latest.update({"Sensitivity (V)": SENSITIVITY_VOLTS[sensitivity], "Reserve": reserve})
        api.status(self._status())
        return self._status()

    def measure(self, slot, api):
        self._require_active()
        deadline = api.active_monotonic() + api.timeout
        api.checkpoint()
        if self.auto_ranged:
            if self.lockin.read_gain() != (self.settings["reserve"], self.settings["sensitivity"]):
                raise ModuleError("Sensitivity/reserve changed after Auto Range", "SR830_RANGE_CHANGED")
            if self.lockin.read_filter() != self.range_filter:
                raise ModuleError("Filter changed after Auto Range", "SR830_FILTER_CHANGED")
        if self.settle_pending:
            filters = self.lockin.read_filter()
            baseline = self.lockin.status_code()
            api.status({"LIA Events Before Settling": baseline})
            self._wait(self._wait_seconds(filters), deadline, api)
            self.settle_pending = False
        try:
            x, y, magnitude, theta, frequency, harmonic, status = self.lockin.read_sample()
            reserve, sensitivity = self.lockin.read_gain()
        except ModuleError as exc:
            if exc.code != "SR830_BAD_REPLY":
                raise
            api.warn("SR830_INVALID_READING", str(exc))
            self.latest = {"StatusCode": 256, "Last Read Error": str(exc)}
            api.status(self._status())
            return {"StatusCode": 256}
        if self.auto_ranged and (status & 63 or harmonic != self.settings["harmonic"]):
            raise ModuleError("Overload, reference or filter/harmonic change after Auto Range", "SR830_RANGE_STATUS_CHANGED")
        if self.auto_ranged and (reserve, sensitivity) != (self.settings["reserve"], self.settings["sensitivity"]):
            raise ModuleError("Range changed during measurement", "SR830_RANGE_CHANGED")
        code = status & 63
        if harmonic != self.settings["harmonic"]:
            code |= 512
        api.warn("SR830_INVALID_READING", None)
        api.warn("SR830_READING_STATUS", f"SR830 status {code}" if code else None)
        row = {
            "X": x, "Y": y, "R": magnitude, "Theta": theta,
            "Harmonic": harmonic, "ReferenceFrequency": frequency,
            "Sensitivity": SENSITIVITY_VOLTS[sensitivity], "Reserve": reserve,
            "LIAStatus": status, "StatusCode": code,
        }
        if not status & UNLOCK_BIT:
            row["DetectionFrequency"] = frequency * harmonic
        self.latest = dict(row)
        api.status(self._status())
        return row

    def _status(self):
        return {"State": "Running" if self.active else "Ready" if self.settings else "Not applied",
                "SR830": self.identity, "Auto Range": "Fixed" if self.auto_ranged else "Not confirmed",
                **self.latest}

    def close(self, api):
        lockin = self.lockin
        self.lockin = None
        self.settings = None
        self.identity = ""
        self.active = self.auto_ranged = self.settle_pending = False
        self.range_filter = None
        self.latest.clear()
        if lockin is not None:
            lockin.close()
