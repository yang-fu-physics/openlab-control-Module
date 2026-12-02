"""SR830 rev.2.5 manual, §§5-1–5-7, 5-10, 5-15 and 5-23.

https://www.thinksrs.com/downloads/pdfs/manuals/SR830m.pdf
Independent of OE1022D: different enums, framing and latched status bits.
"""

import math

from pyvisa.constants import ControlFlow, Parity, StopBits
from labcontrol.measurement.visa import VisaSession
from labcontrol.module_api import ModuleError


SENSITIVITY_VOLTS = (
    2e-9, 5e-9, 10e-9, 20e-9, 50e-9, 100e-9, 200e-9, 500e-9,
    1e-6, 2e-6, 5e-6, 10e-6, 20e-6, 50e-6, 100e-6, 200e-6, 500e-6,
    1e-3, 2e-3, 5e-3, 10e-3, 20e-3, 50e-3, 100e-3, 200e-3, 500e-3, 1.,
)
TIME_CONSTANT_SECONDS = (
    10e-6, 30e-6, 100e-6, 300e-6, 1e-3, 3e-3, 10e-3, 30e-3,
    .1, .3, 1., 3., 10., 30., 100., 300., 1000., 3000., 10000., 30000.,
)
FILTER_WAIT_MULTIPLIERS = (5, 7, 9, 10)
HIGH_RESERVE, NORMAL_RESERVE, LOW_NOISE = 0, 1, 2
OVERLOAD_BITS, UNLOCK_BIT = 7, 8
PARITIES = {"none": Parity.none, "even": Parity.even, "odd": Parity.odd}
BAUD_RATES = (300, 600, 1200, 2400, 4800, 9600, 19200)

SETTINGS = (
    ("input", "ISRC", "Voltage input", ("A", "A − B"), 1),
    ("ground", "IGND", "Input shield", ("Float", "Ground"), 0),
    ("coupling", "ICPL", "Coupling", ("AC", "DC"), 1),
    ("notch", "ILIN", "Line notch", ("Off", "Line", "2 × Line", "Both"), 0),
    ("sensitivity", "SENS", "Sensitivity", (
        "2 nV", "5 nV", "10 nV", "20 nV", "50 nV", "100 nV", "200 nV", "500 nV",
        "1 µV", "2 µV", "5 µV", "10 µV", "20 µV", "50 µV", "100 µV", "200 µV", "500 µV",
        "1 mV", "2 mV", "5 mV", "10 mV", "20 mV", "50 mV", "100 mV", "200 mV", "500 mV", "1 V",
    ), 23),
    ("reserve", "RMOD", "Dynamic reserve", ("High reserve", "Normal", "Low noise"), 1),
    # Write slope before time constant: slope/reserve can indirectly change OFLT.
    ("slope", "OFSL", "Filter slope", ("6 dB/oct", "12 dB/oct", "18 dB/oct", "24 dB/oct"), 2),
    ("time_constant", "OFLT", "Time constant", (
        "10 µs", "30 µs", "100 µs", "300 µs", "1 ms", "3 ms", "10 ms", "30 ms",
        "100 ms", "300 ms", "1 s", "3 s", "10 s", "30 s", "100 s", "300 s",
        "1 ks", "3 ks", "10 ks", "30 ks",
    ), 8),
    ("sync", "SYNC", "Synchronous filter", ("Off", "On below 200 Hz"), 0),
)


class LockIn(VisaSession):
    def __init__(self, address, timeout, baud, parity):
        self.serial = address.upper().startswith("ASRL")
        attributes = {
            "baud_rate": baud, "data_bits": 8, "parity": PARITIES[parity],
            "stop_bits": StopBits.one, "flow_control": ControlFlow.none,
        } if self.serial else {}
        super().__init__(address, timeout, read_termination="\r" if self.serial else "\n",
                         write_termination="\n", **attributes)

    def identify(self):
        # The instrument directs all replies to one interface. This must precede IDN.
        self.setting("OUTX", 0 if self.serial else 1)
        identity = self.query("*IDN?").strip()
        fields = identity.split(",")
        if len(fields) != 4 or fields[1].strip().upper() != "SR830":
            raise ModuleError(f"Expected SR830, received {identity!r}", "SR830_IDENTITY")
        return identity

    def numbers(self, command, count=1):
        response = self.query(command)
        try:
            values = tuple(float(part) for part in response.split(","))
        except ValueError as exc:
            raise ModuleError(f"{command}: invalid reply {response!r}", "SR830_BAD_REPLY", command) from exc
        if len(values) != count or not all(math.isfinite(value) for value in values):
            raise ModuleError(f"{command}: expected {count} finite numbers, received {response!r}",
                              "SR830_BAD_REPLY", command)
        return values

    def integer(self, command, low, high):
        value = self.numbers(command)[0]
        if not value.is_integer() or not low <= value <= high:
            raise ModuleError(f"{command}: expected integer {low}–{high}, received {value:g}",
                              "SR830_BAD_REPLY", command)
        return int(value)

    def setting(self, command, value):
        self.write(f"{command} {value}")
        actual = self.numbers(f"{command}?")[0]
        if not math.isclose(actual, value, rel_tol=1e-8, abs_tol=1e-10):
            raise ModuleError(f"{command}: requested {value:g}, received {actual:g}",
                              "SR830_READBACK_MISMATCH", command)

    def configure(self, settings, checkpoint):
        commands = [("FMOD", 0), ("RSLP", settings["reference_slope"]),
                    ("PHAS", settings["phase"]), ("HARM", settings["harmonic"])]
        commands += [(command, settings[key]) for key, command, *_ in SETTINGS]
        for command, value in commands:
            checkpoint()
            self.setting(command, value)
        # Later writes may indirectly alter an earlier field. Check the final state.
        if self.read_gain() != (settings["reserve"], settings["sensitivity"]) or self.read_filter() != (
                settings["time_constant"], settings["slope"], settings["sync"]):
            raise ModuleError("SR830 gain/filter changed indirectly during Apply", "SR830_READBACK_MISMATCH")

    def read_gain(self):
        return self.integer("RMOD?", 0, 2), self.integer("SENS?", 0, 26)

    def read_filter(self):
        return self.integer("OFLT?", 0, 19), self.integer("OFSL?", 0, 3), self.integer("SYNC?", 0, 1)

    def set_reserve(self, value):
        self.setting("RMOD", value)

    def set_sensitivity(self, value):
        self.setting("SENS", value)

    def status_code(self):
        # LIAS? is read-to-clear, unlike OE's live overload/PLL queries.
        return self.integer("LIAS?", 0, 255)

    def read_frequency(self):
        value = self.numbers("FREQ?")[0]
        if not .001 <= value <= 102000:
            raise ModuleError(f"Invalid reference frequency: {value:g}", "SR830_BAD_REPLY", "FREQ?")
        return value

    def read_harmonic(self):
        return self.integer("HARM?", 1, 19999)

    def read_sample(self):
        if self.integer("FMOD?", 0, 1) != 0:
            raise ModuleError("SR830 reference changed from external to internal", "SR830_REFERENCE_CHANGED")
        if self.integer("ISRC?", 0, 3) > 1:
            raise ModuleError("SR830 input changed from voltage to current", "SR830_INPUT_CHANGED")
        before = self.status_code()
        harmonic = self.read_harmonic()
        x, y, magnitude, theta, frequency = self.numbers("SNAP? 1,2,3,4,9", 5)
        after_harmonic = self.read_harmonic()
        status = before | self.status_code()
        if (harmonic != after_harmonic or magnitude < 0 or not 0 <= frequency <= 102000
                or frequency < .001 and not status & UNLOCK_BIT):
            raise ModuleError("SR830 snapshot has invalid magnitude/frequency or changing harmonic", "SR830_BAD_REPLY")
        return x, y, magnitude, theta, frequency, harmonic, status
