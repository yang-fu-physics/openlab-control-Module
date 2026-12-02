from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / "OpenLabControl" / "src"))

from PySide6.QtWidgets import QApplication
from labcontrol.module_api import ModuleError, _ModuleOperationCancelled
from labcontrol.measurement.frontend_api import ModuleUIAPI
from labcontrol.module_commands import normalize_module_commands
from labcontrol.package_support.loading import load_source_object
from module_contract import TestModuleAPI, measurement_resources

PATH = ROOT / "modules" / "sr830_lockin"
Module = load_source_object(PATH, "backend:Module", "test_sr830")
defaults = load_source_object(PATH, "backend:default_settings", "test_sr830")
Frontend = load_source_object(PATH, "frontend:Frontend", "test_sr830")
driver = sys.modules[Module.__module__].LockIn

# Independent manual values used by the fake instrument's overload model.
FULL_SCALES = (2e-9, 5e-9, 10e-9, 20e-9, 50e-9, 100e-9, 200e-9, 500e-9,
               1e-6, 2e-6, 5e-6, 10e-6, 20e-6, 50e-6, 100e-6, 200e-6, 500e-6,
               .001, .002, .005, .01, .02, .05, .1, .2, .5, 1.)


class Instrument:
    def __init__(self):
        self.values = {
            "*IDN?": "Stanford_Research_Systems,SR830,s/n001,ver1.07",
            "OUTX?": "1", "FMOD?": "0", "ISRC?": "1", "HARM?": "1", "FREQ?": "137.77",
            "IGND?": "0", "ICPL?": "1", "ILIN?": "0", "SENS?": "23", "RMOD?": "1",
            "OFSL?": "2", "OFLT?": "8", "SYNC?": "0", "RSLP?": "1", "PHAS?": "0",
        }
        self.history = []
        self.closed = 0
        self.signal = .002
        self.latched = self.forced_status = 0
        self.overload_floor = 0
        self.bad_reserves = set()
        self.overrides = {}
        self.failures = {}
        self.on_query = None
        self.on_write = None

    def write(self, command):
        self.history.append(("write", command))
        name, value = command.split(" ")
        assert name in {"OUTX", "FMOD", "RSLP", "HARM", "PHAS", "ISRC", "IGND", "ICPL",
                        "ILIN", "SENS", "RMOD", "OFSL", "OFLT", "SYNC"}, command
        self.values[name + "?"] = value
        if self.on_write is not None:
            self.on_write(command)
        if command in self.failures:
            raise self.failures.pop(command)

    def query(self, command):
        self.history.append(("query", command))
        if self.on_query is not None:
            self.on_query(command)
        if command in self.failures:
            raise self.failures.pop(command)
        if command in self.overrides:
            return self.overrides[command]
        if command == "LIAS?":
            result = self.latched | self.forced_status
            self.latched = 0
            sensitivity = int(self.values["SENS?"])
            if (self.signal > FULL_SCALES[sensitivity] or sensitivity < self.overload_floor
                    or int(self.values["RMOD?"]) in self.bad_reserves):
                result |= 1
            return str(result)
        if command == "SNAP? 1,2,3,4,9":
            return f".0018,.0008,{self.signal},24,{self.values['FREQ?']}"
        return self.values[command]

    def close(self):
        self.closed += 1

    @property
    def writes(self):
        return [command for kind, command in self.history if kind == "write"]


class SR830Tests(unittest.TestCase):
    def setUp(self):
        self.instrument = Instrument()
        self.manager = Mock()
        self.manager.open_resource.return_value = self.instrument
        self.enterContext(patch("pyvisa.ResourceManager", return_value=self.manager))
        self.events = []
        self.api = TestModuleAPI({}, lambda *event: self.events.append(event), resources=measurement_resources({
            "lock": "GPIB0::8::INSTR", "serial": "ASRL7::INSTR", "other": "GPIB0::9::INSTR",
            "unsupported": "TCPIP0::host::INSTR",
        }))
        self.clock = 0.
        self.waits = []
        self.api.active_monotonic = lambda: self.clock
        self.api.sleep = self.sleep
        self.module = Module()
        self.addCleanup(self.module.close, self.api)
        self.settings = defaults() | {"resource": "lock"}

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.clock += seconds

    def start(self):
        self.module.configure(self.settings, self.api)
        self.module.on_event("run_start", {}, self.api)

    def auto_range(self, optimize=True):
        return self.module.execute_sequence_command("auto_range", {"auto_reserve": optimize}, self.api)

    def test_enable_does_not_connect_and_measure_requires_sequence(self):
        self.module.open(self.api)
        self.manager.open_resource.assert_not_called()
        self.assertEqual(self.instrument.history, [])
        self.assertEqual(normalize_module_commands("sr830_lockin", self.module.sequence_commands)[0].command_id, "auto_range")
        with self.assertRaises(ModuleError):
            self.module.measure(1, self.api)

    def test_apply_routes_replies_before_identity_and_uses_sr830_commands(self):
        self.start()
        self.assertEqual(self.instrument.history[:3], [
            ("write", "OUTX 1"), ("query", "OUTX?"), ("query", "*IDN?"),
        ])
        self.assertEqual(self.instrument.writes, [
            "OUTX 1", "FMOD 0", "RSLP 1", "PHAS 0.0", "HARM 1", "ISRC 1", "IGND 0", "ICPL 1",
            "ILIN 0", "SENS 23", "RMOD 1", "OFSL 2", "OFLT 8", "SYNC 0",
        ])
        self.assertEqual(self.instrument.read_termination, "\n")
        self.assertEqual(self.instrument.write_termination, "\n")
        self.assertEqual(self.instrument.timeout, 500)
        self.assertFalse(any(command.startswith(("SLVL", "FREQ", "*RST", "*CLS")) for command in self.instrument.writes))

    def test_serial_has_its_own_framing_speed_and_parity(self):
        self.settings.update(resource="serial", baud=19200, parity="even")
        self.start()
        self.assertEqual(self.instrument.writes[0], "OUTX 0")
        self.assertEqual(self.instrument.read_termination, "\r")
        self.assertEqual(self.instrument.write_termination, "\n")
        self.assertEqual(self.instrument.baud_rate, 19200)
        self.assertEqual(self.instrument.data_bits, 8)
        from pyvisa.constants import Parity
        self.assertEqual(self.instrument.parity, Parity.even)

    def test_wrong_model_only_changes_reply_route_then_closes_handle(self):
        self.instrument.values["*IDN?"] = "Stanford_Research_Systems,SR860,s/n001,ver1.0"
        with self.assertRaises(ModuleError) as error:
            self.start()
        self.assertEqual(error.exception.code, "SR830_IDENTITY")
        self.assertEqual(self.instrument.writes, ["OUTX 1"])
        self.assertEqual(self.instrument.closed, 1)
        self.manager.close.assert_not_called()

    def test_invalid_settings_fail_before_connecting(self):
        for change in ({"sensitivity": 27}, {"sensitivity": -1}, {"sensitivity": True},
                       {"time_constant": 20}, {"reserve": 3}, {"harmonic": 32767},
                       {"harmonic": 1.5}, {"phase": 180}, {"phase": .001},
                       {"reference_slope": 3}, {"io_timeout": .11}, {"io_timeout": 5},
                       {"input": 2}, {"baud": 921600}, {"parity": "invalid"}, {"resource": "unsupported"}):
            with self.subTest(change=change), self.assertRaises(ModuleError):
                self.module.configure(self.settings | change, self.api)
        self.manager.open_resource.assert_not_called()

    def test_coerced_harmonic_fails_readback_without_replay(self):
        self.settings["harmonic"] = 2
        self.instrument.overrides["HARM?"] = "1"
        with self.assertRaises(ModuleError) as error:
            self.start()
        self.assertEqual(error.exception.code, "SR830_READBACK_MISMATCH")
        self.assertEqual(self.instrument.writes.count("HARM 2"), 1)
        self.assertIsNone(self.module.settings)
        self.assertEqual(self.instrument.closed, 1)

    def test_write_timeout_does_not_replay_or_reconnect(self):
        self.instrument.failures["SENS 23"] = OSError("result uncertain")
        with self.assertRaises(OSError):
            self.start()
        self.assertEqual(self.instrument.writes.count("SENS 23"), 1)
        self.assertEqual(self.manager.open_resource.call_count, 1)
        self.assertEqual(self.instrument.closed, 1)

    def test_single_snapshot_selected_harmonic_and_fixed_range_measurements(self):
        self.settings["harmonic"] = 2
        self.start()
        writes = list(self.instrument.writes)
        row = self.module.measure(1, self.api)
        self.assertEqual(row["Harmonic"], 2)
        self.assertEqual(row["ReferenceFrequency"], 137.77)
        self.assertAlmostEqual(row["DetectionFrequency"], 275.54)
        self.assertEqual(row["X"], .0018)
        self.assertEqual(row["Y"], .0008)
        self.assertEqual(row["R"], .002)
        self.assertEqual(row["Sensitivity"], .1)
        self.assertEqual(row["StatusCode"], 0)
        self.assertEqual(self.instrument.history.count(("query", "SNAP? 1,2,3,4,9")), 1)
        self.module.measure(1, self.api)
        self.assertEqual(self.instrument.writes, writes)
        self.assertEqual(len(self.waits), 1)
        self.assertAlmostEqual(self.waits[0], .9)

    def test_overload_and_unlock_are_data_status_without_reconnect(self):
        self.start()
        self.instrument.forced_status = 9
        self.instrument.values["FREQ?"] = "0"
        row = self.module.measure(1, self.api)
        self.assertEqual(row["LIAStatus"], 9)
        self.assertEqual(row["StatusCode"], 9)
        self.assertEqual(row["X"], .0018)
        self.assertNotIn("DetectionFrequency", row)
        self.assertEqual(self.manager.open_resource.call_count, 1)
        self.assertEqual(self.instrument.closed, 0)

    def test_invalid_complete_replies_keep_connection_and_recover(self):
        self.start()
        for reply in ("----", "NULL", "nan,0,0,0,137", "1,2,3,4,inf", "1,2,3", "1,2,-3,4,137", "\0.001,0,0,0,137"):
            with self.subTest(reply=reply):
                self.instrument.overrides["SNAP? 1,2,3,4,9"] = reply
                self.assertEqual(self.module.measure(1, self.api), {"StatusCode": 256})
        self.instrument.overrides.clear()
        self.instrument.overrides["SENS?"] = "----"
        self.assertEqual(self.module.measure(1, self.api), {"StatusCode": 256})
        self.instrument.overrides.clear()
        self.assertEqual(self.module.measure(1, self.api)["StatusCode"], 0)
        self.assertEqual(self.manager.open_resource.call_count, 1)
        self.assertEqual(self.instrument.closed, 0)

    def test_io_error_is_fatal_and_is_not_an_invalid_reading(self):
        self.start()
        self.instrument.failures["SNAP? 1,2,3,4,9"] = OSError("link lost")
        with self.assertRaises(OSError):
            self.module.measure(1, self.api)
        self.assertEqual(self.manager.open_resource.call_count, 1)

    def test_invalid_point_clears_stale_valid_status_values(self):
        self.start()
        self.module.measure(1, self.api)
        self.assertIn("R", self.module.latest)
        self.instrument.overrides["SNAP? 1,2,3,4,9"] = "----"
        self.module.measure(1, self.api)
        self.assertEqual(self.module.latest["StatusCode"], 256)
        self.assertNotIn("R", self.module.latest)

    def test_measure_budget_includes_reads_before_initial_wait(self):
        self.start()
        self.api._operation_timeout_seconds = 11
        def delay(command):
            self.clock += .5
        self.instrument.on_query = delay
        with self.assertRaises(ModuleError) as error:
            self.module.measure(1, self.api)
        self.assertEqual(error.exception.code, "SR830_SETTLE_TIMEOUT")
        self.assertEqual(self.waits, [])

    def test_actual_harmonic_is_reported_without_reprogramming_it(self):
        self.start()
        self.instrument.values["HARM?"] = "2"
        row = self.module.measure(1, self.api)
        self.assertEqual(row["Harmonic"], 2)
        self.assertEqual(row["StatusCode"], 512)
        self.assertAlmostEqual(row["DetectionFrequency"], 275.54)
        self.assertEqual(self.instrument.writes.count("HARM 1"), 1)

    def test_harmonic_change_during_snapshot_invalidates_the_point(self):
        self.start()
        def change(command):
            if command.startswith("SNAP?"):
                self.instrument.values["HARM?"] = "2"
        self.instrument.on_query = change
        self.assertEqual(self.module.measure(1, self.api), {"StatusCode": 256})
        self.assertEqual(self.manager.open_resource.call_count, 1)

    def test_reference_or_current_input_change_is_not_written_as_voltage(self):
        self.start()
        for key, value, code in (("FMOD?", "1", "SR830_REFERENCE_CHANGED"), ("ISRC?", "2", "SR830_INPUT_CHANGED")):
            with self.subTest(key=key):
                original = self.instrument.values[key]
                self.instrument.values[key] = value
                with self.assertRaises(ModuleError) as error:
                    self.module.measure(1, self.api)
                self.assertEqual(error.exception.code, code)
                self.instrument.values[key] = original

    def test_sr830_ranges_and_reserve_order_differ_from_oe(self):
        protocol = sys.modules[driver.__module__]
        self.assertEqual(protocol.SENSITIVITY_VOLTS[0], 2e-9)
        self.assertEqual(protocol.SENSITIVITY_VOLTS[17], .001)
        self.assertEqual(protocol.SENSITIVITY_VOLTS[26], 1.)
        self.assertEqual(len(protocol.SENSITIVITY_VOLTS), 27)
        self.assertEqual(protocol.TIME_CONSTANT_SECONDS[19], 30000.)
        self.assertEqual((protocol.HIGH_RESERVE, protocol.NORMAL_RESERVE, protocol.LOW_NOISE), (0, 1, 2))

    def test_auto_range_converges_and_optimizes_high_normal_low(self):
        self.start()
        initial = len(self.instrument.writes)
        self.auto_range()
        writes = self.instrument.writes[initial:]
        self.assertEqual([command for command in writes if command.startswith("RMOD")], ["RMOD 0", "RMOD 1", "RMOD 2"])
        self.assertEqual(self.module.settings["sensitivity"], 19)
        self.assertEqual(self.module.settings["reserve"], 2)
        self.assertTrue(self.module.auto_ranged)
        self.assertTrue(all(abs(wait - .9) < 1e-9 for wait in self.waits))
        self.assertFalse(any(command.startswith(("OFLT", "OFSL", "SYNC", "AGAN", "ARSV", "*CLS")) for command in writes))
        before_measure = list(self.instrument.writes)
        self.assertEqual(self.module.measure(1, self.api)["StatusCode"], 0)
        self.assertEqual(self.instrument.writes, before_measure)

    def test_auto_reserve_can_be_disabled_and_keeps_high_code_zero(self):
        self.start()
        count = len(self.instrument.writes)
        self.auto_range(False)
        self.assertEqual(self.module.settings["reserve"], 0)
        self.assertEqual([write for write in self.instrument.writes[count:] if write.startswith("RMOD")], ["RMOD 0"])

    def test_overload_enlarges_physical_range_and_does_not_cycle_failed_ranges(self):
        self.settings["sensitivity"] = 0
        self.instrument.overload_floor = 19
        self.start()
        self.auto_range(False)
        self.assertTrue(self.module.auto_ranged)
        self.assertEqual(self.module.settings["sensitivity"], 19)
        commands = [int(command.split()[1]) for command in self.instrument.writes if command.startswith("SENS")]
        self.assertEqual(commands[:4], [0, 3, 6, 9])
        self.assertNotIn(18, commands[commands.index(21) + 1:])

    def test_bad_low_noise_reserve_restores_normal_and_waits_again(self):
        self.start()
        self.instrument.bad_reserves = {2}
        self.auto_range()
        self.assertTrue(self.module.auto_ranged)
        self.assertEqual(self.module.settings["reserve"], 1)
        self.assertEqual(self.instrument.writes[-1], "RMOD 1")
        self.assertGreaterEqual(len(self.waits), 7)

    def test_unconverged_range_warns_and_keeps_actual_settings(self):
        self.start()
        self.instrument.signal = 0
        self.auto_range(False)
        self.assertFalse(self.module.auto_ranged)
        self.assertEqual(self.module.settings["sensitivity"], int(self.instrument.values["SENS?"]))
        self.assertTrue(self.module.settle_pending)
        self.assertEqual(self.module.measure(1, self.api)["R"], 0)
        warnings = [payload for event, payload in self.events if event == "warning"]
        self.assertTrue(any(warning["code"] == "SR830_AUTO_RANGE_UNCONVERGED" for warning in warnings))

    def test_maximum_range_overload_does_not_claim_success(self):
        self.start()
        self.instrument.signal = 2.
        self.auto_range(False)
        self.assertFalse(self.module.auto_ranged)
        self.assertEqual(self.module.settings["sensitivity"], 26)
        self.assertEqual(self.module.measure(1, self.api)["StatusCode"] & 1, 1)

    def test_unlock_aborts_auto_range_before_gain_writes(self):
        self.start()
        self.instrument.forced_status = 8
        writes = list(self.instrument.writes)
        with self.assertRaises(ModuleError) as error:
            self.auto_range()
        self.assertEqual(error.exception.code, "SR830_REFERENCE_UNLOCKED")
        self.assertEqual(self.instrument.writes, writes)

    def test_indirect_time_constant_change_aborts_without_rewriting_filter(self):
        self.start()
        def change(command):
            if command == "RMOD 0":
                self.instrument.values["OFLT?"] = "9"
        self.instrument.on_write = change
        with self.assertRaises(ModuleError) as error:
            self.auto_range()
        self.assertEqual(error.exception.code, "SR830_FILTER_CHANGED")
        self.assertFalse(self.module.auto_ranged)
        self.assertEqual(self.instrument.writes.count("OFLT 8"), 1)

    def test_budget_failure_happens_before_gain_writes(self):
        self.settings["time_constant"] = 13
        self.start()
        writes = list(self.instrument.writes)
        with self.assertRaises(ModuleError) as error:
            self.auto_range()
        self.assertEqual(error.exception.code, "SR830_SETTLE_TIMEOUT")
        self.assertEqual(self.instrument.writes, writes)
        self.assertEqual(self.waits, [])

    def test_sync_wait_includes_a_detection_period(self):
        self.settings.update(sync=1, harmonic=2)
        self.start()
        self.module.measure(1, self.api)
        self.assertAlmostEqual(self.waits[0], .9 + 1 / 275.54)

    def test_stop_interrupts_wait_without_more_gain_writes(self):
        self.start()
        def stop(seconds):
            raise _ModuleOperationCancelled("stop")
        self.api.sleep = stop
        with self.assertRaises(_ModuleOperationCancelled):
            self.auto_range()
        self.assertFalse(self.module.auto_ranged)
        self.assertEqual(self.instrument.writes[-1], "RMOD 0")

    def test_changes_after_successful_auto_range_stop_measurement(self):
        self.start()
        self.auto_range()
        for key, value, code in (("SENS?", "20", "SR830_RANGE_CHANGED"),
                                 ("OFLT?", "9", "SR830_FILTER_CHANGED")):
            original = self.instrument.values[key]
            self.instrument.values[key] = value
            with self.subTest(key=key), self.assertRaises(ModuleError) as error:
                self.module.measure(1, self.api)
            self.assertEqual(error.exception.code, code)
            self.instrument.values[key] = original
        self.instrument.forced_status = 1
        with self.assertRaises(ModuleError) as error:
            self.module.measure(1, self.api)
        self.assertEqual(error.exception.code, "SR830_RANGE_STATUS_CHANGED")

    def test_latched_events_are_recorded_and_no_clear_command_is_sent(self):
        self.start()
        self.instrument.latched = 32
        self.module.measure(1, self.api)
        self.assertTrue(any(event == "status" and payload["values"].get("LIA Events Before Settling") == 32
                            for event, payload in self.events))
        self.assertNotIn("*CLS", self.instrument.writes)

    def test_all_run_end_reasons_and_repeated_close_do_not_touch_sine_out(self):
        self.start()
        writes = list(self.instrument.writes)
        for reason in ("completed", "stopped", "error"):
            self.module.on_event("run_end", {"reason": reason}, self.api)
            self.assertFalse(self.module.active)
            self.module.on_event("run_start", {}, self.api)
        self.module.close(self.api)
        self.module.close(self.api)
        self.assertEqual(self.instrument.closed, 1)
        self.assertEqual(self.instrument.writes, writes)
        self.manager.close.assert_not_called()


class FrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_sr830_choices_round_trip_without_applying(self):
        api = ModuleUIAPI(resources=measurement_resources({"lock": "GPIB0::8::INSTR"}))
        actions = []
        api.actionRequested.connect(lambda *args: actions.append(args))
        ui = Frontend(api)
        self.addCleanup(ui.close)
        self.addCleanup(ui.status_widget.close)
        settings = defaults() | {"resource": "lock", "sensitivity": 0, "reserve": 0, "time_constant": 19}
        ui.load(settings)
        self.assertEqual(ui.dump(), settings)
        self.assertEqual(ui.controls["sensitivity"].currentText(), "2 nV")
        self.assertEqual(ui.controls["reserve"].currentText(), "High reserve")
        self.assertEqual(ui.controls["time_constant"].currentText(), "30 ks")
        self.assertEqual(actions, [])

    def test_missing_resource_is_preserved_and_bad_enum_rejected(self):
        ui = Frontend(ModuleUIAPI())
        self.addCleanup(ui.close)
        self.addCleanup(ui.status_widget.close)
        settings = defaults() | {"resource": "missing"}
        ui.load(settings)
        self.assertEqual(ui.dump(), settings)
        with self.assertRaises(ValueError):
            ui.load(settings | {"sensitivity": 27})


if __name__ == "__main__":
    unittest.main()
