"""Kelvinion Ultra protocol; no framework lifecycle or retry policy here.

READ commands: Kelvinion Ultra v1.3 pp.51–59. SET:T and SET:I: supplied
vendor Ultra subvi.zip, Ultra set SensorType.vi / Ultra SET IGEAR.vi.
"""

import math
from labcontrol.measurement.visa import VisaSession
from pyvisa.constants import ControlFlow, Parity, StopBits

IDENTIFY = "[*IDN?]"


def open_transport(address, timeout_seconds):
    attributes = {
        "baud_rate": 115200, "data_bits": 8, "parity": Parity.none,
        "stop_bits": StopBits.one, "flow_control": ControlFlow.none,
    } if address.upper().startswith("ASRL") else {}
    return VisaSession(address, timeout_seconds, read_termination="\r\n",
                       write_termination="\r\n", **attributes)


def read_command(parameter, channel):
    return f"[READ:{parameter}:{channel}]"


def current_command(channel, code):
    return f"[SET:I:{channel}:{code}]"


def sensor_command(channel, sensor_type):
    return f"[SET:T:{channel}:{sensor_type}]"


def payload(reply):
    value = reply.strip()
    if not value.startswith("[") or not value.endswith("]") or value.count("[") != 1 or value.count("]") != 1:
        raise ValueError(f"Malformed Ultra reply: {reply!r}")
    return value[1:-1]


def validate_identity(reply):
    fields = payload(reply).split(",")
    if len(fields) != 4 or fields[0].strip() != "MultiFields Technologies" or fields[1].strip() != "Kelvinion Ultra":
        raise ValueError(f"Expected MultiFields Kelvinion Ultra, received {reply!r}")
    return ",".join(fields)


def number(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Non-finite Ultra reading: {value!r}")
    return result


def range_value(value, table):
    code = int(value)
    for expected, _label, physical in table:
        if code == expected:
            return physical
    raise ValueError(f"Unknown or unverified Ultra range code: {value!r}")


def settling_seconds(pause, filter_reply):
    enabled, seconds, window = filter_reply.split(",")
    pause_value, settle, width = number(pause), number(seconds), number(window)
    if enabled not in {"0", "1"} or pause_value < 0 or settle < 0 or not 0 <= width <= 100:
        raise ValueError(f"Invalid change pause/filter: {pause!r}, {filter_reply!r}")
    return pause_value + (settle if enabled == "1" else 0)
