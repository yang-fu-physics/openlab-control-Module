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
    """Manual-shaped state, including the scanner's lock and active scan list."""

    def __init__(self):
        self.commands = []
        self.opens = []
        self.closed = 0
        self.overrides = {}
        self.failures = {}
        self.identity = "[MultiFields Technologies,Kelvinion Ultra,1010,V1.0.4b8.5]"
        self.scanner_attached = False
        self.lock = 0
        self.scan_enabled = set()
        self.current_channel = "A01"
        self.on_query = None
        self.on_write = None
        self.channels = {channel: {"CTRL": "I", "I": "17", "T": "OFF",
                                   "CP": "3", "F": "1,10.000,50.000",
                                   "S": "123.456789012", "V": "9", "R": "7",
                                   "AUTO": "A", "FREQ": "9.8", "HW_CMR": "ON", "WP": "10"}
                         for channel in constants.CHANNELS}
        for index in range(1, 17):
            self.channels[f"A{index:02}"]["S"] = str(1000 + index)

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
        parts = command[1:-1].split(":")
        assert parts.pop(0) == "SET", command
        external = parts[0] == "EXT"
        if external:
            parts.pop(0)
            assert self.scanner_attached, command
        parameter = parts.pop(0)
        if parameter == "UNLOCK":
            self.lock = 0
            return
        channel = parts.pop(0)
        if parameter == "LOCK":
            self.lock = int(channel[1:])
            self.current_channel = channel
        elif parameter == "CHON":
            self.scan_enabled.add(channel)
            self.current_channel = channel
        elif parameter == "CHOFF":
            self.scan_enabled.discard(channel)
        elif parameter == "F":
            values = self.channels[channel]["F"].split(",")
            key = parts.pop(0)
            if key in ("S", "W"):
                values[1 if key == "S" else 2] = parts[0]
            else:
                assert parts == ([] if external else [""]), command
                values[0] = "1" if key == "ON" else "0"
            self.channels[channel]["F"] = ",".join(values)
        else:
            assert parameter in {"T", "I", "V", "R", "CTRL", "AUTO", "CP", "FREQ", "CMR", "HW_CMR", "WP"}, command
            if parameter == "CTRL":
                assert len(parts) == (1 if external else 2), command
                if not external:
                    assert parts[1] == "", command
            self.channels[channel]["HW_CMR" if parameter == "CMR" else parameter] = parts[0]
        if self.on_write is not None:
            self.on_write(command)

    def query(self, command):
        self._record("query", command)
        if self.on_query is not None:
            self.on_query(command)
        if command in self.overrides:
            return self.overrides[command]
        if command == "[*IDN?]":
            return self.identity
        parts = command[1:-1].split(":")
        assert parts.pop(0) == "READ", command
        external = parts[0] == "EXT"
        if external:
            parts.pop(0)
            if not self.scanner_attached:
                return "[NULL]"
        parameter = parts.pop(0)
        if parameter == "LOCK":
            return f"[{self.lock}]"
        if parameter == "PULL_CH":
            return f"[{self.current_channel}]"
        if parameter == "ON_CH":
            return "[" + ",".join(sorted(self.scan_enabled)) + "]"
        channel = parts.pop(0)
        if external:
            parameter = {"R_RANGE": "R", "R": "S", "CMR": "HW_CMR"}.get(parameter, parameter)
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
            for channel in "ABC":
                self.settings["channels"][channel]["enabled"] = True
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
        self.assertEqual(self.bridge.opens, [("ASRL8::INSTR", 1.0)])
        self.assertEqual(self.bridge.commands[:6], [
            ("query", "[*IDN?]"), ("query", "[READ:EXT:LOCK]"),
            ("write", "[SET:T:A:OFF]"), ("query", "[READ:T:A]"),
            ("write", "[SET:CTRL:A:I:]"), ("query", "[READ:CTRL:A]"),
        ])
        self.assertEqual(self.backend.slots, (1,))
        self.assert_off()

    def test_wrong_model_is_rejected_without_writes(self):
        self.bridge.identity = "[MultiFields Technologies,Kelvinion Mini,1010,V1]"
        with self.assertRaises(ValueError):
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
        self.settings["channels"]["A"].update(filter_enabled=False, filter_seconds=50.0)
        self.settings["extra_settle_seconds"] = 1.2
        self.apply()
        self.backend.measure(1, self.api)
        self.assertEqual(self.waits, [4.2])

    def test_long_or_invalid_filter_fails_with_outputs_off(self):
        for reply in ("1,1000,50", "1,nan,50", "1,-1,50", "7,10,50", "1,10,101", "broken"):
            with self.subTest(reply=reply):
                self.setUp()
                self.bridge.overrides["[READ:F:A]"] = f"[{reply}]"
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

    def scanner_settings(self, *channels):
        self.settings["channels"]["A"]["enabled"] = False
        for channel in channels:
            self.settings["channels"][channel]["enabled"] = True

    def test_mode_range_frequency_and_filter_are_applied_without_front_panel_setup(self):
        self.bridge.channels["A"].update(CTRL="V", AUTO="A")
        self.settings["channels"]["A"].update(
            mode="I", autorange="M", resistance_range=21, frequency=18.2,
            pause_seconds=1.5, filter_seconds=2.5, filter_window_percent=30.0,
            common_mode_reduction=False,
        )
        self.apply()
        for command in ("[SET:CTRL:A:I:]", "[SET:AUTO:A:M]", "[SET:R:A:21]",
                        "[SET:FREQ:A:18.2]", "[SET:CP:A:1.5]", "[SET:HW_CMR:A:OFF]",
                        "[SET:F:A:S:2.5]", "[SET:F:A:W:30]", "[SET:F:A:ON:]"):
            self.assertIn(("write", command), self.bridge.commands)
        self.assertEqual(self.bridge.channels["A"]["CTRL"], "I")
        self.assertEqual(self.bridge.channels["A"]["F"], "1,2.5,30")
        self.assert_off()

    def test_voltage_mode_controls_voltage_and_records_actual_current_range(self):
        self.settings["channels"]["A"].update(mode="V", voltage_range=3)
        self.apply()
        self.bridge.channels["A"]["I"] = "21"
        row = self.backend.measure(1, self.api)
        self.assertIn(("write", "[SET:CTRL:A:V:]"), self.bridge.commands)
        self.assertIn(("write", "[SET:V:A:3]"), self.bridge.commands)
        self.assertNotIn(("write", "[SET:I:A:17]"), self.bridge.commands)
        self.assertEqual(row["VoltageRange1"], .02)
        self.assertEqual(row["Current1"], 1e-12)
        self.assert_off()

    def test_all_scanner_inputs_and_b_c_have_slots_without_a_four_input_limit(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("B", "C", *constants.EXTERNAL_CHANNELS)
        self.apply()
        self.assertEqual(self.backend.slots, tuple(range(2, 20)))
        self.assertEqual(set(self.backend.managed_channels), {"B", "C", *constants.EXTERNAL_CHANNELS})
        for index in range(1, 17):
            channel = f"A{index:02}"
            row = self.backend.measure(index + 3, self.api)
            self.assertEqual(row[f"R{index + 3}"], 1000 + index)
            self.assertEqual({key for key in row if key.startswith("R")}, {f"R{index + 3}", f"ResistanceRange{index + 3}"})
            self.assertIn(("write", f"[SET:EXT:LOCK:{channel}]"), self.bridge.commands)
            self.assertEqual(self.bridge.lock, 0)
            self.assertEqual(self.bridge.scan_enabled, set())
            self.assert_off()
        self.assertEqual(len(self.bridge.opens), 1)

    def test_scanner_uses_distinct_commands_for_resistance_and_range(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A16")
        self.settings["channels"]["A16"].update(mode="V", voltage_range=11, autorange="M", resistance_range=7)
        self.apply()
        self.assertIn(("write", "[SET:EXT:CTRL:A16:V]"), self.bridge.commands)
        self.assertIn(("write", "[SET:EXT:V:A16:11]"), self.bridge.commands)
        self.assertIn(("write", "[SET:EXT:R:A16:7]"), self.bridge.commands)
        self.assertIn(("write", "[SET:EXT:F:A16:ON]"), self.bridge.commands)
        row = self.backend.measure(19, self.api)
        self.assertEqual(row["R19"], 1016.)
        self.assertEqual(row["ResistanceRange19"], 20000.)
        self.assertIn(("query", "[READ:EXT:R:A16]"), self.bridge.commands)
        self.assertIn(("query", "[READ:EXT:R_RANGE:A16]"), self.bridge.commands)

    def test_scanner_wait_includes_pause_filter_dwell_and_extra(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01")
        self.settings["channels"]["A01"].update(pause_seconds=1.5, filter_seconds=2.5, dwell_seconds=4.)
        self.settings["extra_settle_seconds"] = .5
        self.apply()
        self.backend.measure(4, self.api)
        self.assertEqual(self.waits, [8.5])
        self.assertIn(("write", "[SET:EXT:WP:A01:4.0]"), self.bridge.commands)

    def test_scanner_rejects_missing_hardware_without_reconnecting(self):
        self.scanner_settings("A01")
        with self.assertRaises(ModuleError) as error:
            self.apply()
        self.assertEqual(error.exception.code, "ULTRA_SCANNER_MISSING")
        self.assertFalse(any(kind == "write" for kind, _command in self.bridge.commands))
        self.assertEqual(len(self.bridge.opens), 1)
        self.assertEqual(self.bridge.closed, 1)

    def test_a_and_scanner_cannot_be_enabled_as_independent_inputs(self):
        self.settings["channels"]["A01"]["enabled"] = True
        with self.assertRaises(ModuleError) as error:
            self.apply()
        self.assertEqual(error.exception.code, "ULTRA_INVALID_SETTINGS")
        self.assertEqual(self.bridge.opens, [])
        self.settings["channels"]["A01"]["enabled"] = False
        self.bridge.scanner_attached = True
        with self.assertRaises(ModuleError) as error:
            self.apply()
        self.assertEqual(error.exception.code, "ULTRA_INPUT_CONFLICT")
        self.assertFalse(any(kind == "write" for kind, _command in self.bridge.commands))

    def test_apply_clears_old_unselected_scanner_excitation_and_scan_list(self):
        self.bridge.scanner_attached = True
        self.bridge.scan_enabled = {"A02", "A16"}
        self.bridge.lock, self.bridge.current_channel = 16, "A16"
        self.bridge.channels["A02"]["T"] = "NTC_RTD"
        self.bridge.channels["A16"]["T"] = "NTC_RTD"
        self.scanner_settings("A01")
        self.apply()
        self.assert_off()
        self.assertEqual(self.bridge.scan_enabled, set())
        self.assertEqual(self.bridge.lock, 0)
        self.assertNotIn(("write", "[SET:T:A:OFF]"), self.bridge.commands)

    def test_changed_scanner_selection_during_wait_aborts_without_mislabeled_row(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01")
        self.apply()
        self.api.sleep = lambda seconds: setattr(self.bridge, "current_channel", "A16")
        with self.assertRaises(ModuleError) as error:
            self.backend.measure(4, self.api)
        self.assertEqual(error.exception.code, "ULTRA_SCANNER_STATE_CHANGED")
        self.assertEqual(self.bridge.scan_enabled, set())
        self.assertEqual(self.bridge.lock, 0)
        self.assert_off()
        self.assertEqual(len(self.bridge.opens), 1)

    def test_lock_acknowledgement_can_precede_actual_channel_switch(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01")
        self.apply()
        def begin_switch(command):
            if command == "[SET:EXT:LOCK:A01]":
                self.bridge.current_channel = "A16"
        self.bridge.on_write = begin_switch
        def finish_switch(seconds):
            self.waits.append(seconds)
            self.bridge.current_channel = "A01"
        self.api.sleep = finish_switch
        self.assertEqual(self.backend.measure(4, self.api)["R4"], 1001.)
        self.assertEqual(self.waits, [23.0])

    def test_changed_lock_during_resistance_read_is_rejected_after_the_read(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01")
        self.apply()
        def change(command):
            if command == "[READ:EXT:R:A01]":
                self.bridge.lock, self.bridge.current_channel = 16, "A16"
        self.bridge.on_query = change
        with self.assertRaises(ModuleError) as error:
            self.backend.measure(4, self.api)
        self.assertEqual(error.exception.code, "ULTRA_SCANNER_STATE_CHANGED")
        self.assertEqual(self.bridge.lock, 0)
        self.assert_off()

    def test_invalid_scanner_resistance_warns_and_next_point_keeps_connection(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A16")
        self.apply()
        self.bridge.overrides["[READ:EXT:R:A16]"] = "[----]"
        self.assertEqual(self.backend.measure(19, self.api), {"StatusCode": 1})
        self.bridge.overrides.clear()
        self.assertEqual(self.backend.measure(19, self.api)["R19"], 1016)
        self.assertEqual(len(self.bridge.opens), 1)
        self.assert_off()

    def test_scanner_lock_write_uncertainty_is_not_replayed_and_is_cleaned_up(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01")
        self.apply()
        self.bridge.failures["[SET:EXT:LOCK:A01]"] = OSError("write outcome unknown")
        with self.assertRaises(ModuleError) as error:
            self.backend.measure(4, self.api)
        self.assertEqual(error.exception.code, "ULTRA_WRITE_UNCERTAIN")
        self.assertEqual(self.bridge.commands.count(("write", "[SET:EXT:LOCK:A01]")), 1)
        self.assertEqual(self.bridge.scan_enabled, set())
        self.assertEqual(self.bridge.lock, 0)
        self.assert_off()

    def test_stop_during_scanner_wait_closes_every_scanner_input_and_unlocks(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01", "A16")
        self.apply()
        def stop(seconds):
            raise _ModuleOperationCancelled("stop")
        self.api.sleep = stop
        with self.assertRaises(_ModuleOperationCancelled):
            self.backend.measure(4, self.api)
        self.assert_off()
        self.assertEqual(self.bridge.scan_enabled, set())
        self.assertEqual(self.bridge.lock, 0)

    def test_scanner_cleanup_continues_after_a_failed_input_and_reports_failure(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01", "A16")
        self.apply()
        self.bridge.overrides["[READ:EXT:T:A01]"] = "[NTC_RTD]"
        with self.assertRaises(ModuleError) as error:
            self.backend.close(self.api)
        self.assertEqual(error.exception.code, "ULTRA_OFF_FAILED")
        self.assertEqual(self.bridge.channels["A16"]["T"], "OFF")
        self.assertEqual(self.bridge.scan_enabled, set())
        self.assertEqual(self.bridge.lock, 0)
        self.assertEqual(self.bridge.closed, 1)

    def test_scanner_on_list_or_unlock_readback_failure_is_not_declared_safe(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01")
        self.apply()
        self.bridge.overrides["[READ:EXT:ON_CH]"] = "[A16]"
        self.bridge.overrides["[READ:EXT:LOCK]"] = "[16]"
        with self.assertRaises(ModuleError) as error:
            self.backend.close(self.api)
        self.assertEqual(error.exception.code, "ULTRA_OFF_FAILED")
        self.assertIn("scan list", str(error.exception))
        self.assertIn("unlock", str(error.exception))
        self.assertEqual(self.bridge.closed, 1)

    def test_all_scanner_run_end_reasons_and_repeat_close_remain_off(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01", "A16")
        self.apply()
        for reason in ("completed", "stopped", "error"):
            self.backend.on_event("run_start", {}, self.api)
            self.bridge.scan_enabled = {"A01", "A16"}
            self.bridge.lock = 16
            self.bridge.channels["A16"]["T"] = "NTC_RTD"
            self.backend.on_event("run_end", {"reason": reason}, self.api)
            self.assert_off()
            self.assertEqual(self.bridge.lock, 0)
            self.assertEqual(self.bridge.scan_enabled, set())
        self.backend.close(self.api)
        self.backend.close(self.api)
        self.assertEqual(self.bridge.closed, 1)

    def test_scanner_budget_error_occurs_before_excitation_is_enabled(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01")
        self.settings["channels"]["A01"]["dwell_seconds"] = 100.
        with self.assertRaises(ModuleError) as error:
            self.apply()
        self.assertEqual(error.exception.code, "ULTRA_SETTLE_TIMEOUT")
        self.assertNotIn(("write", "[SET:EXT:T:A01:NTC_RTD]"), self.bridge.commands)
        self.assertEqual(self.bridge.closed, 1)

    def test_elapsed_operation_budget_reserves_cleanup_and_does_not_skip_off(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A01")
        self.apply()
        clock = [0.]
        self.api.active_monotonic = lambda: clock[0]
        def delay(command):
            if command == "[READ:EXT:LOCK]":
                clock[0] = 80.
        self.bridge.on_query = delay
        with self.assertRaises(ModuleError) as error:
            self.backend.measure(4, self.api)
        self.assertEqual(error.exception.code, "ULTRA_OPERATION_TIMEOUT")
        self.assertNotIn(("write", "[SET:EXT:T:A01:NTC_RTD]"), self.bridge.commands)
        self.assert_off()
        self.assertEqual(self.bridge.scan_enabled, set())
        self.assertEqual(self.bridge.lock, 0)

    def test_apply_setting_write_is_not_replayed_on_failure_and_no_partial_apply_is_published(self):
        self.bridge.scanner_attached = True
        self.scanner_settings("A16")
        self.bridge.failures["[SET:EXT:FREQ:A16:9.8]"] = OSError("uncertain setting")
        with self.assertRaises(ModuleError) as error:
            self.apply()
        self.assertEqual(error.exception.code, "ULTRA_WRITE_UNCERTAIN")
        self.assertEqual(self.bridge.commands.count(("write", "[SET:EXT:FREQ:A16:9.8]")), 1)
        self.assertFalse(self.backend.applied_settings)
        self.assertEqual(self.bridge.closed, 1)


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

    def test_all_sixteen_scanner_controls_and_full_settings_round_trip(self):
        frontend = Frontend(ModuleUIAPI())
        self.addCleanup(frontend.close)
        self.addCleanup(frontend.status_widget.close)
        settings = defaults()
        settings["channels"]["A"]["enabled"] = False
        for channel in constants.EXTERNAL_CHANNELS:
            settings["channels"][channel].update(enabled=True, mode="V", voltage_range=10, autorange="M",
                                                  resistance_range=15, frequency=18.2, filter_enabled=False,
                                                  pause_seconds=1.5, dwell_seconds=4.2)
        frontend.load(settings)
        self.assertEqual(frontend.dump(), settings)
        self.assertEqual(frontend.selector.count(), 19)
        self.assertEqual(frontend.selector.itemData(18), "A16")
        self.assertIn("A16", frontend.summary.text())
        controls = frontend.channels["A16"]
        self.assertTrue(controls["voltage_range"].isEnabled())
        self.assertFalse(controls["current_range"].isEnabled())
        self.assertTrue(controls["resistance_range"].isEnabled())
        self.assertFalse(controls["filter_seconds"].isEnabled())


if __name__ == "__main__":
    unittest.main()
