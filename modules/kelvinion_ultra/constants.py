"""Ultra v1.3 pp.55–56: explicit hardware codes and SI values.

These codes DECREASE in physical range, unlike Lake Shore 372. Never use a
combo-box position or a Lake Shore index as an Ultra command value.
"""

EXTERNAL_CHANNELS = tuple(f"A{index:02}" for index in range(1, 17))
CHANNELS = ("A", "B", "C") + EXTERNAL_CHANNELS
FREQUENCIES = (9.8, 11.6, 13.7, 16.2, 18.2)

CURRENT_RANGES = (
    (0, "31.6 mA", 31.6e-3),
    # Code 1 is duplicated as 3.16 mA in the supplied manual; omit until verified.
    (2, "3.16 mA", 3.16e-3),
    (3, "1 mA", 1e-3),
    (4, "316 uA", 316e-6),
    (5, "100 uA", 100e-6),
    (6, "31.6 uA", 31.6e-6),
    (7, "10 uA", 10e-6),
    (8, "3.16 uA", 3.16e-6),
    (9, "1 uA", 1e-6),
    (10, "316 nA", 316e-9),
    (11, "100 nA", 100e-9),
    (12, "31.6 nA", 31.6e-9),
    (13, "10 nA", 10e-9),
    (14, "3.16 nA", 3.16e-9),
    (15, "1 nA", 1e-9),
    (16, "316 pA", 316e-12),
    (17, "100 pA", 100e-12),
    (18, "31.6 pA", 31.6e-12),
    (19, "10 pA", 10e-12),
    (20, "3.16 pA", 3.16e-12),
    (21, "1 pA", 1e-12),
)

VOLTAGE_RANGES = (
    (0, "632 mV", .632), (1, "200 mV", .2),
    (2, "63.2 mV", .0632), (3, "20 mV", .02),
    (4, "6.32 mV", .00632), (5, "2 mV", .002),
    (6, "632 uV", 632e-6), (7, "200 uV", 200e-6),
    (8, "63.2 uV", 63.2e-6), (9, "20 uV", 20e-6),
    (10, "6.32 uV", 6.32e-6), (11, "2 uV", 2e-6),
)

RESISTANCE_RANGES = (
    (0, "63.2 MOhm", 63.2e6), (1, "20 MOhm", 20e6),
    (2, "6.32 MOhm", 6.32e6), (3, "2 MOhm", 2e6),
    (4, "632 kOhm", 632e3), (5, "200 kOhm", 200e3),
    (6, "63.2 kOhm", 63.2e3), (7, "20 kOhm", 20e3),
    (8, "6.32 kOhm", 6.32e3), (9, "2 kOhm", 2e3),
    (10, "632 Ohm", 632.), (11, "200 Ohm", 200.),
    (12, "63.2 Ohm", 63.2), (13, "20 Ohm", 20.),
    (14, "6.32 Ohm", 6.32), (15, "2 Ohm", 2.),
    (16, "632 mOhm", .632), (17, "200 mOhm", .2),
    (18, "63.2 mOhm", .0632), (19, "20 mOhm", .02),
    (20, "6.32 mOhm", .00632), (21, "2 mOhm", .002),
)


def default_channel(channel):
    return {
        "enabled": channel == "A", "current_range": 17, "voltage_range": 11,
        "resistance_range": 7, "sensor_type": "NTC_RTD", "mode": "I",
        "autorange": "A", "frequency": 9.8, "pause_seconds": 3.0,
        "filter_enabled": True, "filter_seconds": 10.0, "filter_window_percent": 50.0,
        "dwell_seconds": 10.0, "common_mode_reduction": True,
    }


def default_settings():
    return {
        "resource": "",
        "io_timeout_seconds": 1.0,
        "extra_settle_seconds": 0.0,
        "channels": {
            channel: default_channel(channel) for channel in CHANNELS
        },
    }
