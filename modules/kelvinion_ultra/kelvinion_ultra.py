"""Kelvinion Ultra protocol; no framework lifecycle or retry policy here.

READ commands: Kelvinion Ultra v1.3 pp.51–66. SET commands: supplied
vendor Ultra subvi.zip, including its EXT/SET VIs.
"""

import math
from labcontrol.measurement.visa import VisaSession
from pyvisa.constants import ControlFlow, Parity, StopBits

IDENTIFY = "[*IDN?]"
SCANNER_LOCK_QUERY = "[READ:EXT:LOCK]"
SCANNER_CURRENT_QUERY = "[READ:EXT:PULL_CH]"
SCANNER_ON_QUERY = "[READ:EXT:ON_CH]"
SCANNER_UNLOCK = "[SET:EXT:UNLOCK]"


def open_transport(address, timeout_seconds):
    attributes = {
        "baud_rate": 115200, "data_bits": 8, "parity": Parity.none,
        "stop_bits": StopBits.one, "flow_control": ControlFlow.none,
    } if address.upper().startswith("ASRL") else {}
    return VisaSession(address, timeout_seconds, read_termination="\r\n",
                       write_termination="\r\n", **attributes)


def read_command(parameter, channel):
    external = len(channel) == 3
    # Main R is a range and S is resistance. EXT uses R_RANGE and R instead.
    if external:
        parameter = {"R": "R_RANGE", "S": "R", "HW_CMR": "CMR"}.get(parameter, parameter)
    return f"[READ:{'EXT:' if external else ''}{parameter}:{channel}]"


def setting_command(parameter, channel, value):
    return f"[SET:{'EXT:' if len(channel) == 3 else ''}{parameter}:{channel}:{value}]"


def current_command(channel, code):
    return setting_command("I", channel, code)


def sensor_command(channel, sensor_type):
    return setting_command("T", channel, sensor_type)


def channel_commands(channel, settings):
    """Writes and matching query payloads, preserving vendor's exact suffixes."""
    external = len(channel) == 3
    mode = settings["mode"]
    yield setting_command("CTRL", channel, mode if external else mode + ":"), "CTRL", mode
    yield setting_command("AUTO", channel, settings["autorange"]), "AUTO", settings["autorange"]
    parameter = "I" if mode == "I" else "V"
    code = settings["current_range" if mode == "I" else "voltage_range"]
    yield setting_command(parameter, channel, code), parameter, code
    if settings["autorange"] == "M":
        yield setting_command("R", channel, settings["resistance_range"]), "R", settings["resistance_range"]
    yield setting_command("FREQ", channel, settings["frequency"]), "FREQ", settings["frequency"]
    yield setting_command("CP", channel, settings["pause_seconds"]), "CP", settings["pause_seconds"]
    cmr = "ON" if settings["common_mode_reduction"] else "OFF"
    yield setting_command("CMR" if external else "HW_CMR", channel, cmr), "HW_CMR", cmr
    if external:
        yield setting_command("WP", channel, settings["dwell_seconds"]), "WP", settings["dwell_seconds"]
    yield setting_command("F", channel, f"S:{settings['filter_seconds']:g}"), "F:S", settings["filter_seconds"]
    yield setting_command("F", channel, f"W:{settings['filter_window_percent']:g}"), "F:W", settings["filter_window_percent"]
    enabled = "ON" if settings["filter_enabled"] else "OFF"
    yield setting_command("F", channel, enabled if external else enabled + ":"), "F:ON", int(settings["filter_enabled"])


def scanner_lock_command(channel):
    return f"[SET:EXT:LOCK:{channel}]"


def scanner_channel_command(channel, enabled):
    return f"[SET:EXT:{'CHON' if enabled else 'CHOFF'}:{channel}]"


def scanner_lock(reply):
    value = payload(reply)
    if value == "NULL":
        return None
    lock = int(value)
    if not 0 <= lock <= 16:
        raise ValueError(f"Invalid scanner lock: {reply!r}")
    return lock


def scanner_channels(reply):
    value = payload(reply)
    channels = value.split(",") if value else []
    allowed = {f"A{index:02}" for index in range(1, 17)}
    if len(set(channels)) != len(channels) or not set(channels) <= allowed:
        raise ValueError(f"Invalid scanner channel list: {reply!r}")
    return set(channels)


def readback_value(parameter, reply):
    value = payload(reply)
    if parameter.startswith("F:"):
        enabled, seconds, window = value.split(",")
        return number({"F:ON": enabled, "F:S": seconds, "F:W": window}[parameter])
    if parameter in {"I", "V", "R", "FREQ", "CP", "WP"}:
        return number(value)
    return value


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
