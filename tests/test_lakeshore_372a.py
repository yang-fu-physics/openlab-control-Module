from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from pyvisa.constants import StatusCode
from pyvisa.errors import VisaIOError


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT.parent / "OpenLabControl"
MODULE = ROOT / "modules" / "lakeshore_372a"
sys.path.insert(0, str(CORE / "src"))

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from labcontrol.package_support.loading import load_source_object  # noqa: E402
from labcontrol.module_api import (  # noqa: E402
    ModuleError,
    _ModuleOperationCancelled as ModuleOperationCancelled,
)
from labcontrol.measurement.frontend_api import (  # noqa: E402
    ModuleUIAPI,
)
from module_contract import (  # noqa: E402
    TestModuleAPI,
    measurement_resources,
    measure_module,
    module_slots,
    open_module,
    read_status,
    run_action,
    run_end,
    run_start,
)
from labcontrol.measurement.manifest import (  # noqa: E402
    load_manifest,
)
from labcontrol.measurement.settings import (  # noqa: E402
    load_settings,
    save_settings,
)

LakeShore372ABackend = load_source_object(
    MODULE,
    "backend:LakeShore372ABackend",
    "test_lakeshore_372a_backend",
)
default_settings = load_source_object(
    MODULE,
    "constants:default_settings",
    "test_lakeshore_372a_constants",
)
compatible_resistance_range_indices = (
    load_source_object(
        MODULE,
        "constants:compatible_resistance_range_indices",
        "test_lakeshore_372a_compatibility",
    )
)
LakeShore372AFrontend = load_source_object(
    MODULE,
    "frontend:LakeShore372AFrontend",
    "test_lakeshore_372a_frontend",
)


class _FakeVisaState:
    def __init__(self) -> None:
        self.identity = "LSCI,MODEL372,3720001,1.3"
        self.commands: list[tuple[str, str]] = []
        self.opened: list[tuple[str, float]] = []
        self.closed = 0
        self.failures: dict[str, int] = {}
        self.query_overrides: dict[str, str] = {}
        self.frequency = 2
        self.filters: dict[int, tuple[int, int, int]] = {}
        self.insets: dict[
            int,
            tuple[int, int, int, int, int],
        ] = {}
        self.intypes: dict[
            int,
            tuple[int, int, int, int, int, int],
        ] = {}
        self.scan = (1, 0)
        self.status = {
            1: 0,
            2: 1,
            3: 16,
            4: 3,
        }

    def factory(
        self,
        resource: str,
        timeout: float,
    ):
        self.opened.append((resource, timeout))
        return _FakeTransport(self)


class _FakeTransport:
    def __init__(self, state: _FakeVisaState) -> None:
        self.state = state

    def write(self, command: str) -> None:
        self.state.commands.append(("write", command))
        self._fail(command)
        name, values = command.split(" ", 1)
        parts = tuple(
            int(part.strip(), 10)
            for part in values.split(",")
        )
        if name == "FREQ":
            self.state.frequency = parts[1]
        elif name == "FILTER":
            self.state.filters[parts[0]] = parts[1:]
        elif name == "INSET":
            self.state.insets[parts[0]] = parts[1:]
        elif name == "INTYPE":
            self.state.intypes[parts[0]] = parts[1:]
        elif name == "SCAN":
            self.state.scan = parts
        else:
            raise AssertionError(
                f"Unexpected write: {command}"
            )

    def query(self, command: str) -> str:
        self.state.commands.append(("query", command))
        self._fail(command)
        if command in self.state.query_overrides:
            return self.state.query_overrides[command]
        if command == "*IDN?":
            return self.state.identity
        if command == "FREQ? 0":
            return str(self.state.frequency)
        if command == "SCAN?":
            return ",".join(
                str(item)
                for item in self.state.scan
            )
        input_channel = int(command.rsplit(" ", 1)[1])
        if command.startswith("FILTER?"):
            return ",".join(
                str(item)
                for item in self.state.filters[
                    input_channel
                ]
            )
        if command.startswith("INSET?"):
            return ",".join(
                str(item)
                for item in self.state.insets[
                    input_channel
                ]
            )
        if command.startswith("INTYPE?"):
            return ",".join(
                str(item)
                for item in self.state.intypes[
                    input_channel
                ]
            )
        if command.startswith("RDGR?"):
            return str(3.0 * input_channel)
        if command.startswith("QRDG?"):
            return str(4.0 * input_channel)
        if command.startswith("RDGPWR?"):
            return str(
                3.0
                * input_channel
                * (100e-12 ** 2)
            )
        if command.startswith("RDGST?"):
            return str(self.state.status[input_channel])
        raise AssertionError(f"Unexpected query: {command}")

    def _fail(self, command: str) -> None:
        remaining = self.state.failures.get(command, 0)
        if remaining > 0:
            self.state.failures[command] = remaining - 1
            raise OSError(f"simulated failure: {command}")

    def close(self) -> None:
        self.state.closed += 1
        self.state.commands.append(("close", ""))


def _all_channels_settings() -> dict:
    settings = default_settings()
    settings["resource"] = "GPIB0::12::INSTR"
    for channel in settings["channels"].values():
        channel["enabled"] = True
    return settings


def _system_sample(
    timestamp: float,
    temperature: float,
    field: float,
) -> dict:
    return {
        "temperature": {
            "kind": "temperature",
            "role": "primary",
            "control_enabled": True,
            "connected": True,
            "current": temperature,
            "unit": "K",
            "timestamp": timestamp,
        },
        "field": {
            "kind": "field",
            "role": "primary",
            "control_enabled": True,
            "connected": True,
            "current": field,
            "unit": "Oe",
            "timestamp": timestamp,
        },
    }


def _samples_for_four_channels() -> list[dict]:
    samples: list[dict] = []
    for slot in range(1, 5):
        samples.extend([
            _system_sample(
                float(slot * 2 - 1),
                float(10 * slot),
                float(100 * slot),
            ),
            _system_sample(
                float(slot * 2),
                float(10 * slot + 2),
                float(100 * slot + 20),
            ),
        ])
    return samples


class LakeShore372AConstantsTests(unittest.TestCase):
    def test_manual_figure_1_16_compatibility_boundaries(
        self,
    ) -> None:
        self.assertEqual(
            compatible_resistance_range_indices(
                "current",
                22,
            ),
            tuple(range(1, 10)),
        )
        self.assertEqual(
            compatible_resistance_range_indices(
                "current",
                11,
            ),
            tuple(range(9, 21)),
        )
        self.assertEqual(
            compatible_resistance_range_indices(
                "current",
                1,
            ),
            tuple(range(19, 23)),
        )
        self.assertEqual(
            compatible_resistance_range_indices(
                "voltage",
                1,
            ),
            tuple(range(1, 20)),
        )
        self.assertEqual(
            compatible_resistance_range_indices(
                "voltage",
                12,
            ),
            tuple(range(9, 23)),
        )


class LakeShore372ABackendTests(unittest.TestCase):
    def _backend(
        self,
        state: _FakeVisaState,
        waits: list[float] | None = None,
    ) -> LakeShore372ABackend:
        return LakeShore372ABackend(
            transport_factory=state.factory,
            waiter=(
                lambda context, seconds: (
                    waits.append(seconds)
                    if waits is not None
                    else context.sleep(0)
                )
            ),
        )

    @staticmethod
    def _context(
        messages: list[tuple[str, dict]],
        samples: list[dict] | None = None,
        resources: dict[str, dict] | None = None,
    ) -> TestModuleAPI:
        iterator = iter(samples or [])
        return TestModuleAPI(
            {},
            lambda kind, values: messages.append(
                (kind, values)
            ),
            (
                (lambda _timeout: next(iterator))
                if samples is not None
                else None
            ),
            lambda _timeout: "running",
            120.0,
            resources=resources,
        )


    @staticmethod
    def _measure_enabled_slots(
        backend,
        context: TestModuleAPI,
    ) -> None:
        for logical_slot in module_slots(backend):
            measure_module(backend, context, logical_slot)

    def test_open_reads_registry_but_does_not_connect_or_apply(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state)

        status = open_module(backend, self._context(messages))

        self.assertEqual(state.opened, [])
        self.assertEqual(
            status["Applied Settings"],
            "Not applied",
        )
        self.assertNotIn("Available GPIB Resources", status)

    def test_disabled_channel_uses_safe_hardware_range_without_changing_saved_value(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state)
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        settings["channels"]["r3"].update({
            "enabled": False,
            "excitation_mode": "current",
            "excitation_range": 19,
            "resistance_range": 17,
        })
        context = self._context(messages)

        open_module(backend, context)
        self.assertEqual(state.opened, [])
        self.assertEqual(
            backend.desired_settings["channels"]["r3"][
                "resistance_range"
            ],
            17,
        )

        backend.configure(settings, context)

        # 用户保存值仍是 17；仪表端的 Disabled 输入只使用临时兼容值 12，
        # 并且必须保持 shunted=1。
        self.assertEqual(
            backend.applied_settings["channels"]["r3"][
                "resistance_range"
            ],
            17,
        )
        self.assertEqual(
            state.intypes[3],
            (1, 19, 1, 12, 1, 2),
        )
        self.assertFalse(
            any(
                action == "write"
                and command.startswith("INTYPE 3,")
                and command.endswith(",0,2")
                for action, command in state.commands
            )
        )

    def test_apply_measure_four_rows_and_shunt_each_channel(
        self,
    ) -> None:
        state = _FakeVisaState()
        waits: list[float] = []
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state, waits)
        settings = _all_channels_settings()
        context = self._context(
            messages,
            _samples_for_four_channels(),
        )
        open_module(backend, context)
        applied = backend.configure(
            settings,
            context,
        )
        run_start(backend, context)
        self._measure_enabled_slots(backend, context)
        ended = run_end(backend, "completed", context)

        rows = [
            payload["values"]
            for kind, payload in messages
            if kind == "row"
        ]
        self.assertEqual(len(rows), 4)
        expected_status_codes = [0, 2, 1, 2]
        for slot, row in enumerate(rows, start=1):
            self.assertEqual(
                row["StatusCode"],
                expected_status_codes[slot - 1],
            )
            self.assertAlmostEqual(
                row["TemperatureAverage"],
                10 * slot + 1,
            )
            self.assertAlmostEqual(
                row["FieldAverage"],
                100 * slot + 10,
            )
            for other_slot in range(1, 5):
                if (
                    other_slot == slot
                    and row["StatusCode"] == 0
                ):
                    continue
                self.assertNotIn(f"R{other_slot}", row)
                self.assertNotIn(
                    f"Phase{other_slot}",
                    row,
                )
                self.assertNotIn(
                    f"Current{other_slot}",
                    row,
                )
            if row["StatusCode"] == 0:
                self.assertAlmostEqual(
                    row[f"R{slot}"],
                    3.0,
                )
                self.assertAlmostEqual(
                    row[f"Phase{slot}"],
                    math.degrees(
                        math.atan2(4.0, 3.0)
                    ),
                )
                self.assertAlmostEqual(
                    row[f"Current{slot}"],
                    100e-12,
                )
        self.assertEqual(
            [row["StatusCode"] for row in rows],
            expected_status_codes,
        )
        self.assertEqual(
            waits,
            [3.0, 10.0] * 4,
        )
        self.assertIn(
            ("write", "FREQ 0,2"),
            state.commands,
        )
        for input_channel in range(1, 5):
            scan_index = state.commands.index(
                ("write", f"SCAN {input_channel},0")
            )
            prior = state.commands[:scan_index]
            self.assertTrue(
                any(
                    command.startswith(
                        f"INTYPE {input_channel},"
                    )
                    and command.endswith(",1,2")
                    for action, command in prior
                    if action == "write"
                )
            )
            unshunt_index = next(
                index
                for index, (action, command)
                in enumerate(
                    state.commands[
                        scan_index + 1 :
                    ],
                    start=scan_index + 1,
                )
                if (
                    action == "write"
                    and command.startswith(
                        f"INTYPE {input_channel},"
                    )
                    and command.endswith(",0,2")
                )
            )
            self.assertTrue(
                any(
                    command.startswith(
                        f"INTYPE {input_channel},"
                    )
                    and command.endswith(",1,2")
                    for action, command
                    in state.commands[unshunt_index + 1 :]
                    if action == "write"
                )
            )
        self.assertEqual(
            applied["Excitation"],
            "Shunted",
        )
        self.assertEqual(
            ended["Excitation"],
            "Shunted",
        )

    def test_system_snapshots_bracket_filter_settle(self):
        for filter_enabled in (False, True):
            with self.subTest(filter_enabled=filter_enabled):
                state = _FakeVisaState()
                timeline = []
                elapsed = 0.0

                def wait(_api, seconds):
                    nonlocal elapsed
                    timeline.append(("wait", seconds))
                    elapsed += seconds

                def sample(_timeout):
                    timeline.append(("snapshot", elapsed))
                    return _system_sample(elapsed, 10.0 + elapsed, 100.0 * elapsed)

                backend = LakeShore372ABackend(transport_factory=state.factory, waiter=wait)
                context = TestModuleAPI({}, lambda *_: None, sample, lambda _: "running", 120.0)
                settings = default_settings()
                settings.update(resource="GPIB0::12::INSTR", pause_seconds=3,
                                filter_settle_seconds=7,
                                filter_enabled=filter_enabled)
                open_module(backend, context)
                backend.configure(settings, context)
                run_start(backend, context)
                row = measure_module(backend, context)

                self.assertEqual(timeline, [
                    ("wait", 3.0), ("snapshot", 3.0),
                    ("wait", 7.0), ("snapshot", 10.0),
                ])
                self.assertAlmostEqual(row["TemperatureAverage"], 16.5)
                self.assertAlmostEqual(row["FieldAverage"], 650.0)
                self.assertEqual(backend._estimated_measure_seconds(backend.applied_settings), 22.0)
                self.assertNotIn("dwell_seconds", backend.applied_settings)
                self.assertIn(("write", "INSET 1,1,7,3,0,2"), state.commands)
                self.assertIn(("write", f"FILTER 1,{int(filter_enabled)},7,40"), state.commands)
                backend.close(context)

    def test_filter_settle_exceeding_operation_budget_fails_before_connect(self):
        state = _FakeVisaState()
        backend = self._backend(state)
        context = self._context([])
        settings = default_settings()
        settings.update(resource="GPIB0::12::INSTR", pause_seconds=3,
                        filter_settle_seconds=200)
        open_module(backend, context)
        with self.assertRaises(ModuleError) as caught:
            backend.configure(settings, context)
        self.assertEqual(caught.exception.code, "LS372_MEASURE_TIMEOUT_UNSAFE")
        self.assertEqual(state.opened, [])

    def test_reapply_shunts_old_inputs_before_closing_session(
        self,
    ) -> None:
        state = _FakeVisaState()
        backend = self._backend(state)
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        context = self._context([])
        open_module(backend, context)
        backend.configure(settings, context)

        # 模拟 Idle 期间有人从前面板解除 R1 分流。重新 Apply 必须先通过旧
        # session 把旧配置中的 Enabled 输入重新分流，之后才能关闭并换 session。
        old = state.intypes[1]
        state.intypes[1] = (*old[:4], 0, old[5])
        state.commands.clear()

        backend.configure(settings, context)

        close_index = state.commands.index(("close", ""))
        shunt_index = next(
            index
            for index, item in enumerate(state.commands)
            if item[0] == "write"
            and item[1].startswith("INTYPE 1,")
            and item[1].endswith(",1,2")
        )
        self.assertLess(shunt_index, close_index)
        self.assertEqual(state.intypes[1][4], 1)

    def test_run_start_reconfirms_shunt_after_idle_change(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        backend = self._backend(state)
        context = self._context(messages)
        open_module(backend, context)
        backend.configure(settings, context)

        # 模拟 Apply 后有人从仪表前面板解除 R1 分流。Begin 不能沿用旧状态，
        # 必须重新写入并读回安全状态。
        previous = state.intypes[1]
        state.intypes[1] = (
            *previous[:4],
            0,
            previous[5],
        )
        state.commands.clear()

        run_start(backend, context)

        self.assertEqual(state.intypes[1][4], 1)
        self.assertTrue(
            any(
                action == "write"
                and command.startswith("INTYPE 1,")
                and command.endswith(",1,2")
                for action, command in state.commands
            )
        )
        self.assertIn(
            ("query", "INTYPE? 1"),
            state.commands,
        )

    def test_invalid_measurement_marks_row_and_continues_scan(
        self,
    ) -> None:
        state = _FakeVisaState()
        state.query_overrides["RDGR? 1"] = "not-a-number"
        messages: list[tuple[str, dict]] = []
        settings = _all_channels_settings()
        settings["channels"]["r3"]["enabled"] = False
        settings["channels"]["r4"]["enabled"] = False
        backend = self._backend(state, [])
        context = self._context(messages, [
            *_samples_for_four_channels()[:4],
        ])
        open_module(backend, context)
        backend.configure(settings, context)
        run_start(backend, context)

        self._measure_enabled_slots(backend, context)

        rows = [
            payload["values"]
            for kind, payload in messages
            if kind == "row"
        ]
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            rows[0],
            {
                "TemperatureAverage": 11.0,
                "FieldAverage": 110.0,
                "StatusCode": 3,
            },
        )
        self.assertEqual(rows[1]["StatusCode"], 2)
        self.assertNotIn("R2", rows[1])
        self.assertNotIn("Phase2", rows[1])
        self.assertNotIn("Current2", rows[1])
        self.assertEqual(state.intypes[1][4], 1)
        self.assertTrue(
            any(
                kind == "warning"
                and payload["code"]
                == "LS372_READING_INVALID"
                and payload["context"] == "R1/input 1"
                for kind, payload in messages
            )
        )

    def test_uncertain_write_is_not_replayed_and_is_shunted(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        backend = self._backend(state, [])
        context = self._context(messages)
        open_module(backend, context)
        backend.configure(settings, context)
        run_start(backend, context)
        state.commands.clear()
        state.failures["SCAN 1,0"] = 1

        with self.assertRaises(ModuleError) as captured:
            measure_module(backend, context)

        self.assertEqual(
            captured.exception.code,
            "LS372_WRITE_UNCERTAIN",
        )
        self.assertEqual(
            sum(
                action == "write"
                and command == "SCAN 1,0"
                for action, command in state.commands
            ),
            1,
        )
        self.assertEqual(state.intypes[1][4], 1)
        self.assertIn(
            ("query", "INTYPE? 1"),
            state.commands,
        )

    def test_transient_read_failure_reopens_and_retries(
        self,
    ) -> None:
        state = _FakeVisaState()
        state.failures["RDGR? 1"] = 1
        messages: list[tuple[str, dict]] = []
        settings = default_settings()
        settings["resource"] = "bridge-372"
        backend = self._backend(state, [])
        context = self._context(
            messages,
            [
                _system_sample(1.0, 1.0, 10.0),
                _system_sample(2.0, 3.0, 30.0),
            ],
            measurement_resources({
                "bridge-372": "GPIB0::12::INSTR",
            }),
        )
        open_module(backend, context)
        backend.configure(settings, context)
        run_start(backend, context)

        measure_module(backend, context)

        self.assertGreaterEqual(len(state.opened), 2)
        self.assertTrue(
            all(
                resource == "GPIB0::12::INSTR"
                for resource, _timeout in state.opened
            )
        )
        self.assertEqual(
            sum(
                action == "query"
                and command == "RDGR? 1"
                for action, command in state.commands
            ),
            2,
        )
        warning_codes = [
            payload.get("code")
            for kind, payload in messages
            if kind == "warning"
        ]
        resolve_codes = [
            payload.get("code")
            for kind, payload in messages
            if kind == "resolve"
        ]
        self.assertIn("LS372_IO_RETRY", warning_codes)
        self.assertIn("LS372_IO_RETRY", resolve_codes)

    def test_driver_errors_propagate_without_reconnecting(self) -> None:
        state = _FakeVisaState()
        backend = self._backend(state)
        context = self._context([])
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        open_module(backend, context)
        backend.configure(settings, context)
        original = backend.transport
        for error in (ValueError("driver error"), ModuleError("bad reply", "LS372_INVALID_REPLY")):
            with self.subTest(error=error), patch.object(original, "query", side_effect=error):
                with self.assertRaises(type(error)) as caught:
                    backend._query_text("RDGR? 1", context)
                self.assertIs(caught.exception, error)
            with self.subTest(write_error=error), patch.object(original, "write", side_effect=error):
                with self.assertRaises(type(error)) as caught:
                    backend._write("SCAN 1,0", context)
                self.assertIs(caught.exception, error)
        self.assertEqual(len(state.opened), 1)
        self.assertEqual(state.closed, 0)
        self.assertIs(backend.transport, original)

    def test_invalid_measurement_replies_preserve_connection(self) -> None:
        for reply in ("", "invalid", "nan"):
            with self.subTest(reply=reply):
                state = _FakeVisaState()
                messages = []
                backend = self._backend(state)
                context = self._context(messages, [
                    _system_sample(1, 1, 10), _system_sample(2, 3, 30),
                ])
                settings = default_settings()
                settings["resource"] = "GPIB0::12::INSTR"
                open_module(backend, context)
                backend.configure(settings, context)
                run_start(backend, context)
                original = backend.transport
                state.query_overrides["RDGR? 1"] = reply

                measure_module(backend, context)

                rows = [payload["values"] for kind, payload in messages if kind == "row"]
                self.assertEqual(rows[0]["StatusCode"], 3)
                self.assertNotIn("R1", rows[0])
                self.assertEqual(len(state.opened), 1)
                self.assertEqual(state.closed, 0)
                self.assertIs(backend.transport, original)

    def test_reconnect_identity_error_stops_retries(self) -> None:
        state = _FakeVisaState()
        backend = self._backend(state)
        context = self._context([])
        settings = default_settings()
        settings.update(resource="GPIB0::12::INSTR", retry_attempts=5)
        open_module(backend, context)
        backend.configure(settings, context)
        state.failures["RDGR? 1"] = 1
        state.identity = "LSCI,MODEL340,0,1"

        with self.assertRaises(ModuleError) as caught:
            backend._query_text("RDGR? 1", context)

        self.assertEqual(caught.exception.code, "LS372_IDENTITY_MISMATCH")
        self.assertEqual(len(state.opened), 2)

    def test_visa_timeout_still_reconnects(self) -> None:
        state = _FakeVisaState()
        backend = self._backend(state)
        context = self._context([])
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        open_module(backend, context)
        backend.configure(settings, context)
        original = backend.transport
        with patch.object(original, "query", side_effect=VisaIOError(StatusCode.error_timeout)):
            self.assertTrue(backend._query_text("RDGR? 1", context))
        self.assertEqual(len(state.opened), 2)
        self.assertEqual(state.closed, 1)
        self.assertIsNot(backend.transport, original)

    def test_exhausted_read_retry_is_fatal_and_shunted(
        self,
    ) -> None:
        state = _FakeVisaState()
        state.failures["RDGR? 1"] = 2
        messages: list[tuple[str, dict]] = []
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        backend = self._backend(state, [])
        context = self._context(
            messages,
            [
                _system_sample(1.0, 1.0, 10.0),
                _system_sample(2.0, 3.0, 30.0),
            ],
        )
        open_module(backend, context)
        backend.configure(settings, context)
        run_start(backend, context)

        with self.assertRaises(ModuleError) as captured:
            measure_module(backend, context)

        self.assertEqual(
            captured.exception.code,
            "LS372_COMMUNICATION_FAILED",
        )
        self.assertEqual(
            state.intypes[1][4],
            1,
        )

    def test_cancel_during_channel_wait_shunts_before_exit(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"

        def cancel_wait(
            _context: TestModuleAPI,
            _seconds: float,
        ) -> None:
            raise ModuleOperationCancelled(
                "simulated stop"
            )

        backend = LakeShore372ABackend(
            transport_factory=state.factory,
            waiter=cancel_wait,
        )
        context = self._context(messages, [])
        open_module(backend, context)
        backend.configure(settings, context)
        run_start(backend, context)

        with self.assertRaises(
            ModuleOperationCancelled
        ):
            measure_module(backend, context)

        self.assertEqual(
            state.intypes[1][4],
            1,
        )

    def test_stale_second_system_snapshot_is_fatal_and_shunted(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        backend = self._backend(state, [])
        context = self._context(
            messages,
            [
                _system_sample(1.0, 1.0, 10.0),
                _system_sample(1.0, 2.0, 20.0),
            ],
        )
        open_module(backend, context)
        backend.configure(settings, context)
        run_start(backend, context)

        with self.assertRaises(ModuleError) as captured:
            measure_module(backend, context)

        self.assertEqual(
            captured.exception.code,
            "LS372_SYSTEM_SNAPSHOT_NOT_FRESH",
        )
        self.assertTrue(
            any(
                action == "write"
                and command.startswith("INTYPE 1,")
                and command.endswith(",1,2")
                for action, command in state.commands
            )
        )

    def test_invalid_identity_and_unsafe_duration_fail_closed(
        self,
    ) -> None:
        state = _FakeVisaState()
        state.identity = "OTHER,MODEL123,1,1"
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state)
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        context = self._context(messages)
        open_module(backend, context)
        with self.assertRaises(ModuleError) as identity:
            backend.configure(settings, context)
        self.assertEqual(
            identity.exception.code,
            "LS372_IDENTITY_MISMATCH",
        )
        self.assertGreaterEqual(state.closed, 1)

        unsafe = deepcopy(settings)
        unsafe["pause_seconds"] = 200
        unsafe["filter_settle_seconds"] = 200
        state.identity = "LSCI,MODEL372,1,1"
        with self.assertRaises(ModuleError) as duration:
            backend.configure(unsafe, context)
        self.assertEqual(
            duration.exception.code,
            "LS372_MEASURE_TIMEOUT_UNSAFE",
        )

    def test_settings_readback_mismatch_fails_apply(
        self,
    ) -> None:
        state = _FakeVisaState()
        state.query_overrides["INTYPE? 1"] = (
            "1,5,1,17,0,2"
        )
        messages: list[tuple[str, dict]] = []
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        backend = self._backend(state)
        context = self._context(messages)
        open_module(backend, context)

        with self.assertRaises(ModuleError) as captured:
            backend.configure(settings, context)

        self.assertEqual(
            captured.exception.code,
            "LS372_SHUNT_FAILED",
        )
        self.assertIsInstance(captured.exception.__cause__, ModuleError)
        self.assertEqual(
            captured.exception.__cause__.code,
            "LS372_SETTINGS_VERIFY_FAILED",
        )
        self.assertIsNone(backend.transport)
        self.assertEqual(backend.applied_settings, {})

    def test_incompatible_excitation_and_resistance_fail_before_connect(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        settings["channels"]["r1"].update({
            "excitation_mode": "current",
            "excitation_range": 22,
            "resistance_range": 17,
        })
        backend = self._backend(state)

        with self.assertRaises(ModuleError) as captured:
            backend.configure(
                settings,
                self._context(messages),
            )

        self.assertEqual(
            captured.exception.code,
            "LS372_INVALID_SETTINGS",
        )
        self.assertEqual(
            captured.exception.context,
            "r1.resistance_range",
        )
        self.assertEqual(state.opened, [])

    def test_test_connection_uses_unsaved_ui_settings_payload(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state)
        initial = default_settings()
        initial["resource"] = "GPIB0::12::INSTR"
        current = deepcopy(initial)
        current["resource"] = "GPIB0::7::INSTR"
        context = self._context(messages)
        open_module(backend, context)

        run_action(backend, "test_connection", {"settings": current}, context)

        self.assertEqual(
            state.opened[-1][0],
            "GPIB0::7::INSTR",
        )

    def test_test_connection_ignores_unapplied_range_compatibility(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state)
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        settings["channels"]["r1"].update({
            "excitation_mode": "current",
            "excitation_range": 22,
            "resistance_range": 17,
        })
        context = self._context(messages)

        open_module(backend, context)
        result = run_action(backend, "test_connection", {"settings": settings}, context)

        self.assertEqual(
            result["Last Action"],
            "Connection test passed",
        )
        self.assertIsNone(backend.transport)
        self.assertEqual(state.closed, 1)
        self.assertEqual(
            state.opened[-1][0],
            "GPIB0::12::INSTR",
        )
        self.assertFalse(
            any(
                command.startswith(("FREQ ", "INTYPE "))
                for action, command in state.commands
                if action == "write"
            )
        )

    def test_test_connection_preserves_the_applied_instrument(self) -> None:
        state = _FakeVisaState()
        backend = self._backend(state)
        context = self._context([])
        config = default_settings() | {"resource": "GPIB0::12::INSTR"}
        open_module(backend, context)
        backend.configure(config, context)
        transport = backend.transport
        applied = deepcopy(backend.applied_settings)

        for address in ("GPIB0::12::INSTR", "GPIB0::7::INSTR"):
            status = run_action(
                backend, "test_connection", {"settings": config | {"resource": address}}, context
            )
            self.assertEqual(status["Tested Resource"], address)
            self.assertIs(backend.transport, transport)
            self.assertEqual(backend.applied_settings, applied)
        self.assertEqual([address for address, _ in state.opened], ["GPIB0::12::INSTR", "GPIB0::7::INSTR"])
        self.assertEqual(state.closed, 1)

    def test_close_shunts_and_releases_transport(self) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state)
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        context = self._context(messages)
        open_module(backend, context)
        backend.configure(settings, context)

        status = backend.close(context)

        self.assertIsNone(backend.transport)
        self.assertGreaterEqual(state.closed, 1)
        self.assertEqual(
            status["Connection"],
            "Disconnected",
        )

    def test_close_reports_unconfirmed_shunt_after_disconnect(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state)
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        context = self._context(messages)
        open_module(backend, context)
        backend.configure(settings, context)
        backend._close_transport()

        with self.assertRaises(ModuleError) as captured:
            backend.close(context)

        self.assertEqual(
            captured.exception.code,
            "LS372_SHUNT_FAILED",
        )
        statuses = [
            payload["values"]
            for kind, payload in messages
            if kind == "status"
        ]
        self.assertEqual(
            statuses[-1]["Excitation"],
            "Shunt unconfirmed",
        )

    def test_run_end_failure_clears_running_state(
        self,
    ) -> None:
        state = _FakeVisaState()
        messages: list[tuple[str, dict]] = []
        backend = self._backend(state)
        settings = default_settings()
        settings["resource"] = "GPIB0::12::INSTR"
        context = self._context(messages)
        open_module(backend, context)
        backend.configure(settings, context)
        run_start(backend, context)
        state.failures["INTYPE? 1"] = 2

        with self.assertRaises(ModuleError):
            run_end(backend, "stopped", context)

        self.assertFalse(backend.sequence_active)
        statuses = [
            payload["values"]
            for kind, payload in messages
            if kind == "status"
        ]
        self.assertEqual(
            statuses[-1]["Excitation"],
            "Shunt unconfirmed",
        )

    def test_unit_conversion_and_voltage_mode_current(
        self,
    ) -> None:
        self.assertAlmostEqual(
            LakeShore372ABackend._temperature_kelvin(
                25.0,
                "°C",
            ),
            298.15,
        )
        self.assertAlmostEqual(
            LakeShore372ABackend._temperature_kelvin(
                250.0,
                "mK",
            ),
            0.25,
        )
        self.assertAlmostEqual(
            LakeShore372ABackend._field_oersted(
                1.25,
                "T",
            ),
            12_500.0,
        )
        self.assertAlmostEqual(
            LakeShore372ABackend._excitation_current(
                {
                    "excitation_mode": "voltage",
                    "excitation_range": 1,
                },
                resistance=3.0,
                quadrature=4.0,
                power=12.0,
            ),
            2.0,
        )


class LakeShore372AFrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = (
            QApplication.instance()
            or QApplication([])
        )

    def test_settings_round_trip_and_resource_dropdown(
        self,
    ) -> None:
        context = ModuleUIAPI(resources=measurement_resources({
            "bridge-372": "GPIB0::12::INSTR",
            "alternate-bridge": "GPIB0::5::INSTR",
        }))
        frontend = LakeShore372AFrontend(context)
        owner = QWidget()
        settings_page = frontend
        status_page = frontend.status_widget
        self.assertGreaterEqual(
            settings_page.sizeHint().width(),
            980,
        )
        self.assertGreaterEqual(
            settings_page.sizeHint().height(),
            600,
        )
        settings = _all_channels_settings()
        settings["resource"] = "bridge-372"
        settings["frequency_index"] = 5
        settings["channels"]["r3"][
            "excitation_mode"
        ] = "voltage"
        settings["channels"]["r3"][
            "excitation_range"
        ] = 7

        frontend.load(settings)
        frontend.show_status({"Connection": "Disconnected"})

        self.assertEqual(frontend.dump(), settings)
        self.assertNotIn("dwell_seconds", frontend.dump())
        self.assertFalse(hasattr(frontend, "dwell_seconds"))
        self.assertGreaterEqual(
            frontend.resource.count(),
            2,
        )
        self.assertEqual(
            frontend.status_labels[
                "Connection"
            ].text(),
            "Disconnected",
        )
        actions: list[tuple[str, dict]] = []
        context.actionRequested.connect(
            lambda action, payload: actions.append(
                (action, payload)
            )
        )
        frontend.resource.setCurrentIndex(
            frontend.resource.findData("alternate-bridge")
        )
        frontend.test_connection_button.click()
        self.application.processEvents()
        self.assertEqual(
            actions[-1][0],
            "test_connection",
        )
        self.assertEqual(
            actions[-1][1]["settings"]["resource"],
            "alternate-bridge",
        )
        settings_page.deleteLater()
        status_page.deleteLater()
        owner.deleteLater()
        self.application.processEvents()

    def test_excitation_disables_incompatible_resistance_ranges(
        self,
    ) -> None:
        frontend = LakeShore372AFrontend(
            ModuleUIAPI()
        )
        owner = QWidget()
        settings_page = frontend
        frontend.load(default_settings())
        widgets = frontend.channel_widgets["r1"]
        mode = widgets["excitation_mode"]
        excitation = widgets["excitation_range"]
        resistance = widgets["resistance_range"]
        mode.setCurrentIndex(
            mode.findData("current")
        )
        excitation.setCurrentIndex(
            excitation.findData(22)
        )
        self.application.processEvents()
        current_enabled = {
            int(resistance.itemData(row))
            for row in range(resistance.count())
            if resistance.model().item(row).isEnabled()
        }
        self.assertEqual(
            current_enabled,
            set(range(1, 10)),
        )
        self.assertEqual(
            int(resistance.currentData()),
            9,
        )
        mode.setCurrentIndex(
            mode.findData("voltage")
        )
        excitation.setCurrentIndex(
            excitation.findData(1)
        )
        self.application.processEvents()
        voltage_enabled = {
            int(resistance.itemData(row))
            for row in range(resistance.count())
            if resistance.model().item(row).isEnabled()
        }
        self.assertEqual(
            voltage_enabled,
            set(range(1, 20)),
        )
        self.assertFalse(
            resistance.model().item(
                resistance.findData(20)
            ).isEnabled()
        )
        invalid_loaded = default_settings()
        invalid_loaded["channels"]["r1"].update({
            "excitation_mode": "current",
            "excitation_range": 22,
            "resistance_range": 17,
        })
        frontend.load(invalid_loaded)
        self.assertEqual(
            int(resistance.currentData()),
            17,
        )
        self.assertFalse(
            resistance.model().item(
                resistance.findData(17)
            ).isEnabled()
        )
        self.assertEqual(
            frontend.dump(),
            invalid_loaded,
        )
        settings_page.deleteLater()
        owner.deleteLater()
        self.application.processEvents()

    def test_nested_settings_can_be_saved_as_toml(
        self,
    ) -> None:
        settings = _all_channels_settings()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.toml"
            save_settings(path, settings)
            self.assertEqual(
                load_settings(path),
                settings,
            )


class LakeShore372AManifestTests(unittest.TestCase):
    def test_minimal_manifest_and_backend_columns(
        self,
    ) -> None:
        descriptor = load_manifest(MODULE)
        self.assertTrue(
            descriptor.valid,
            descriptor.error,
        )
        self.assertEqual(
            descriptor.id,
            "lakeshore_372a",
        )
        self.assertEqual(
            descriptor.version,
            "0.1.0b11",
        )
        self.assertEqual(
            list(LakeShore372ABackend.columns),
            [
                "TemperatureAverage",
                "FieldAverage",
                "R1",
                "Phase1",
                "Current1",
                "R2",
                "Phase2",
                "Current2",
                "R3",
                "Phase3",
                "Current3",
                "R4",
                "Phase4",
                "Current4",
                "StatusCode",
            ],
        )
        self.assertEqual(descriptor.columns, ())


if __name__ == "__main__":
    unittest.main()
