from __future__ import annotations

import os
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / "OpenLabControl" / "src"))

from PySide6.QtWidgets import QApplication
from labcontrol.package_support.loading import load_source_object
from labcontrol.module_api import ModuleError, _ModuleOperationCancelled
from labcontrol.measurement.frontend_api import ModuleUIAPI
from module_contract import TestModuleAPI, measurement_resources

MODULE = ROOT / "modules" / "kelvinion_ultra"
Backend = load_source_object(MODULE, "backend:Module", "test_ultra_backend")
Frontend = load_source_object(MODULE, "frontend:Frontend", "test_ultra_frontend")
defaults = load_source_object(MODULE, "constants:default_settings", "test_ultra_constants")
protocol = sys.modules[Backend.__module__].instrument
constants = sys.modules[defaults.__module__]


class FakeBridge:
    """Manual-shaped replies and independent SET:T / SET:I state."""

    def __init__(self):
        self.commands = []
        self.opens = []
        self.closed = 0
        self.overrides = {}
        self.failures = {}
        self.identity = "[MultiFields Technologies,Kelvinion Ultra,1010,V1.0.4b8.5]"
        self.channels = {channel: {"CTRL": "I", "I": "17", "T": "OFF",
                                   "CP": "3", "F": "1,10.000,50.000",
                                   "S": "123.456789012", "V": "9", "R": "7"}
                         for channel in "ABC"}

    def factory(self, address, timeout):
        self.opens.append((address, timeout))
        return self

    def _record(self, kind, command):
        self.commands.append((kind, command))
        failure = self.failures.pop(command, None)
        if failure is not None:
            raise failure

    def write(self, command):
        self._record("write", command)
        prefix, parameter, channel, value = command[1:-1].split(":")
        assert prefix == "SET" and parameter in {"T", "I"}, command
        self.channels[channel][parameter] = value

    def query(self, command):
        self._record("query", command)
        if command in self.overrides:
            return self.overrides[command]
        if command == "[*IDN?]":
            return self.identity
        prefix, parameter, channel = command[1:-1].split(":")
        assert prefix == "READ", command
        return f"[{self.channels[channel][parameter]}]"

    def close(self):
        self.closed += 1


class UltraTests(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeBridge()
        self.backend = Backend(self.bridge.factory)
        self.events = []
        self.api = TestModuleAPI({}, lambda *event: self.events.append(event),
                                 resources=measurement_resources({"bridge": "ASRL8::INSTR"}))
        self.api.sleep = lambda seconds: self.waits.append(seconds)
        self.waits = []
        self.settings = defaults()
        self.settings["resource"] = "bridge"

    def apply(self, all_channels=False):
        if all_channels:
            for item in self.settings["channels"].values():
                item["enabled"] = True
        self.backend.configure(self.settings, self.api)

    def assert_off(self):
        for channel in self.backend.managed_channels:
            self.assertEqual(self.bridge.channels[channel]["T"], "OFF")

    def test_open_does_not_connect_and_measure_requires_apply(self):
        self.backend.open(self.api)
        self.assertEqual(self.bridge.opens, [])
        with self.assertRaises(ModuleError):
            self.backend.measure(1, self.api)

    def test_apply_checks_identity_mode_and_current_and_keeps_off(self):
        self.apply()
        self.assertEqual(self.bridge.opens, [("ASRL8::INSTR", 3.0)])
        self.assertEqual(self.bridge.commands[:6], [
            ("query", "[*IDN?]"), ("query", "[READ:CTRL:A]"),
            ("write", "[SET:T:A:OFF]"), ("query", "[READ:T:A]"),
            ("write", "[SET:I:A:17]"), ("query", "[READ:I:A]"),
        ])
        self.assertEqual(self.backend.slots, (1,))
        self.assert_off()

    def test_wrong_model_or_mode_is_rejected_without_writes(self):
        for wrong in ("model", "mode"):
            with self.subTest(wrong=wrong):
                self.setUp()
                if wrong == "model":
                    self.bridge.identity = "[MultiFields Technologies,Kelvinion Mini,1010,V1]"
                else:
                    self.bridge.channels["A"]["CTRL"] = "V"
                with self.assertRaises((ValueError, ModuleError)):
                    self.apply()
                self.assertFalse(any(kind == "write" for kind, _ in self.bridge.commands))
                self.assertEqual(self.bridge.closed, 1)

    def test_range_codes_are_not_lakeshore_indices(self):
        # Manual pp.55–56: Ultra 0 = highest, 10 is already sub-uA;
        # LS372 current 1 = 1 pA, while Ultra uses 21 = 1 pA.
        self.assertEqual(protocol.range_value("0", constants.CURRENT_RANGES), .0316)
        self.assertEqual(protocol.range_value("10", constants.CURRENT_RANGES), 316e-9)
        self.assertEqual(protocol.range_value("21", constants.CURRENT_RANGES), 1e-12)
        self.assertEqual(protocol.range_value("0", constants.VOLTAGE_RANGES), .632)
        self.assertEqual(protocol.range_value("11", constants.VOLTAGE_RANGES), 2e-6)
        self.assertEqual(protocol.range_value("0", constants.RESISTANCE_RANGES), 63.2e6)
        self.assertEqual(protocol.range_value("21", constants.RESISTANCE_RANGES), .002)
        for table in (constants.CURRENT_RANGES, constants.VOLTAGE_RANGES, constants.RESISTANCE_RANGES):
            self.assertTrue(all(left[2] > right[2] for left, right in zip(table, table[1:])))
        with self.assertRaises(ValueError):
            protocol.range_value("1", constants.CURRENT_RANGES)

    def test_invalid_settings_are_rejected_before_io(self):
        cases = [({"current_range": 1}, None), ({"current_range": -1}, None),
                 ({"current_range": 22}, None), ({"current_range": 17.5}, None),
                 ({"current_range": True}, None), ({"enabled": "false"}, None),
                 ({"sensor_type": "OFF"}, None), ({}, {"io_timeout_seconds": float("nan")}),
                 ({}, {"io_timeout_seconds": .01}), ({}, {"io_timeout_seconds": 20}),
                 ({}, {"extra_settle_seconds": .11})]
        for channel_values, values in cases:
            with self.subTest(channel_values=channel_values, values=values):
                settings = deepcopy(self.settings)
                settings["channels"]["A"].update(channel_values)
                settings.update(values or {})
                with self.assertRaises(ModuleError):
                    self.backend.configure(settings, self.api)
        self.assertEqual(self.bridge.commands, [])

    def test_sparse_slots_and_actual_physical_ranges(self):
        self.settings["channels"]["A"]["enabled"] = False
        self.settings["channels"]["C"]["enabled"] = True
        self.settings["channels"]["C"]["current_range"] = 21
        self.apply()
        self.assertEqual(self.backend.slots, (3,))
        row = self.backend.measure(3, self.api)
        self.assertEqual(row, {"R3": 123.456789012, "Current3": 1e-12,
                               "VoltageRange3": 20e-6, "ResistanceRange3": 20000., "StatusCode": 0})
        self.assertEqual(self.waits, [13.0])
        self.assertNotIn("R1", row)
        self.assert_off()
        with self.assertRaises(ModuleError):
            self.backend.measure(1, self.api)

    def test_filter_off_uses_change_pause_plus_extra_settling(self):
        self.bridge.channels["A"]["F"] = "0,50.000,50.000"
        self.settings["extra_settle_seconds"] = 1.2
        self.apply()
        self.backend.measure(1, self.api)
        self.assertEqual(self.waits, [4.2])

    def test_long_or_invalid_filter_fails_with_outputs_off(self):
        for reply in ("1,1000,50", "1,nan,50", "1,-1,50", "7,10,50", "1,10,101", "broken"):
            with self.subTest(reply=reply):
                self.setUp()
                self.bridge.channels["A"]["F"] = reply
                with self.assertRaises((ValueError, ModuleError)):
                    self.apply()
                self.assertEqual(self.bridge.channels["A"]["T"], "OFF")
                self.assertFalse(self.backend.applied_settings)

    def test_invalid_data_warns_and_next_measurement_uses_same_connection(self):
        self.apply()
        for reply in ("[----]", "[NULL]", "[NaN]", "[inf]", "garbage", "[1][2]", "[]"):
            with self.subTest(reply=reply):
                self.bridge.overrides["[READ:S:A]"] = reply
                self.assertEqual(self.backend.measure(1, self.api), {"StatusCode": 1})
                self.assert_off()
        self.bridge.overrides.clear()
        self.assertEqual(self.backend.measure(1, self.api)["StatusCode"], 0)
        self.assertEqual(len(self.bridge.opens), 1)
        self.assertEqual(self.bridge.closed, 0)
        warnings = [data for name, data in self.events if name == "warning"]
        self.assertTrue(warnings)

    def test_unknown_voltage_or_resistance_range_is_invalid_data(self):
        self.apply()
        for parameter in ("V", "R"):
            self.bridge.overrides[f"[READ:{parameter}:A]"] = "[99]"
            self.assertEqual(self.backend.measure(1, self.api), {"StatusCode": 1})
            self.bridge.overrides.clear()
        self.assertEqual(len(self.bridge.opens), 1)

    def test_mode_or_excitation_change_stops_without_reconnect(self):
        self.apply()
        for parameter, reply in (("CTRL", "V"), ("I", "----")):
            self.bridge.overrides[f"[READ:{parameter}:A]"] = f"[{reply}]"
            with self.assertRaises(ModuleError):
                self.backend.measure(1, self.api)
            self.bridge.overrides.clear()
            self.assert_off()
        self.assertEqual(len(self.bridge.opens), 1)

    def test_front_panel_change_during_wait_is_detected(self):
        self.apply()
        self.api.sleep = lambda seconds: self.bridge.channels["A"].update(I="0")
        with self.assertRaises(ModuleError):
            self.backend.measure(1, self.api)
        self.assert_off()

    def test_write_timeout_is_not_replayed(self):
        self.apply()
        self.bridge.failures["[SET:T:A:NTC_RTD]"] = OSError("timeout after write")
        with self.assertRaises(ModuleError) as error:
            self.backend.measure(1, self.api)
        self.assertEqual(error.exception.code, "ULTRA_WRITE_UNCERTAIN")
        self.assertEqual(self.bridge.commands.count(("write", "[SET:T:A:NTC_RTD]")), 1)
        self.assertEqual(len(self.bridge.opens), 1)
        self.assert_off()

    def test_input_turned_off_during_wait_cannot_be_logged_as_zero_resistance(self):
        self.apply()
        self.api.sleep = lambda seconds: self.bridge.channels["A"].update(T="OFF", S="0.000000000")
        with self.assertRaises(ModuleError) as error:
            self.backend.measure(1, self.api)
        self.assertEqual(error.exception.code, "ULTRA_READBACK_MISMATCH")
        self.assertNotIn(("query", "[READ:S:A]"), self.bridge.commands)
        self.assertEqual(len(self.bridge.opens), 1)
        self.assert_off()

    def test_query_io_error_stops_instead_of_becoming_bad_data(self):
        self.apply()
        self.bridge.failures["[READ:S:A]"] = OSError("link lost")
        with self.assertRaises(ModuleError) as error:
            self.backend.measure(1, self.api)
        self.assertEqual(error.exception.code, "ULTRA_COMMUNICATION_FAILED")
        self.assert_off()

    def test_apply_readback_mismatch_never_publishes_partial_settings(self):
        self.bridge.overrides["[READ:I:A]"] = "[0]"
        with self.assertRaises(ModuleError):
            self.apply()
        self.assertFalse(self.backend.applied_settings)
        self.assertEqual(self.bridge.closed, 1)
        self.assertEqual(self.bridge.commands.count(("write", "[SET:I:A:17]")), 1)

    def test_stop_during_settling_turns_all_managed_channels_off(self):
        self.apply(all_channels=True)
        def stop(seconds):
            raise _ModuleOperationCancelled("stop")
        self.api.sleep = stop
        with self.assertRaises(_ModuleOperationCancelled):
            self.backend.measure(1, self.api)
        self.assert_off()

    def test_run_end_all_reasons_and_repeated_close(self):
        self.apply(all_channels=True)
        for reason in ("completed", "stopped", "error"):
            self.backend.on_event("run_start", {}, self.api)
            for channel in "ABC":
                self.bridge.channels[channel]["T"] = "NTC_RTD"
            self.backend.on_event("run_end", {"reason": reason}, self.api)
            self.assertFalse(self.backend.sequence_active)
            self.assert_off()
        self.backend.close(self.api)
        self.backend.close(self.api)
        self.assertEqual(self.bridge.closed, 1)

    def test_cleanup_reports_failure_and_still_turns_other_channels_off(self):
        self.apply(all_channels=True)
        for channel in "ABC":
            self.bridge.channels[channel]["T"] = "NTC_RTD"
        self.bridge.overrides["[READ:T:A]"] = "[NTC_RTD]"
        with self.assertRaises(ModuleError) as error:
            self.backend.close(self.api)
        self.assertEqual(error.exception.code, "ULTRA_OFF_FAILED")
        self.assertEqual(self.bridge.channels["B"]["T"], "OFF")
        self.assertEqual(self.bridge.channels["C"]["T"], "OFF")
        self.assertEqual(self.bridge.closed, 1)

    def test_serial_transport_uses_vendor_termination_and_speed(self):
        with patch.object(protocol, "VisaSession") as session:
            protocol.open_transport("ASRL8::INSTR", 2.0)
        self.assertEqual(session.call_args.kwargs["read_termination"], "\r\n")
        self.assertEqual(session.call_args.kwargs["write_termination"], "\r\n")
        self.assertEqual(session.call_args.kwargs["baud_rate"], 115200)
        with patch.object(protocol, "VisaSession") as session:
            protocol.open_transport("GPIB0::1::INSTR", 2.0)
        self.assertNotIn("baud_rate", session.call_args.kwargs)


class UltraFrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_load_preserves_hardware_codes_and_does_not_apply(self):
        api = ModuleUIAPI(resources=measurement_resources({"bridge": "ASRL8::INSTR"}))
        actions = []
        api.actionRequested.connect(lambda *args: actions.append(args))
        frontend = Frontend(api)
        settings = defaults()
        settings["resource"] = "bridge"
        settings["channels"]["A"]["current_range"] = 0
        frontend.load(settings)
        self.assertEqual(frontend.dump(), settings)
        combo = frontend.channels["A"]["current_range"]
        self.assertEqual(combo.itemData(0), 21)
        self.assertEqual(combo.itemData(combo.count() - 1), 0)
        self.assertNotEqual(combo.currentIndex(), combo.currentData())
        self.assertEqual(actions, [])
        frontend.close()

    def test_unverified_saved_code_and_missing_resource_are_not_silently_replaced(self):
        frontend = Frontend(ModuleUIAPI())
        settings = defaults()
        settings["resource"] = "missing"
        settings["channels"]["A"]["current_range"] = 1
        frontend.load(settings)
        self.assertEqual(frontend.dump(), settings)
        frontend.close()


if __name__ == "__main__":
    unittest.main()
