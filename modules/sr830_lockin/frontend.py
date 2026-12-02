"""One instrument and one selected harmonic per module instance."""

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QLabel, QScrollArea, QSpinBox, QTabWidget,
    QVBoxLayout, QWidget,
)
from labcontrol.ui.widgets import PrecisionDoubleSpinBox

from .backend import default_settings
from .sr830 import BAUD_RATES, PARITIES, SETTINGS


class Frontend(QWidget):
    def __init__(self, api):
        super().__init__()
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        communication = QWidget()
        form = QFormLayout(communication)
        resources = [("Select a VISA resource…", "")] + [
            (f"{key} — {item['address']}", key) for key, item in api.resources().items()
            if item["address"].upper().startswith(("GPIB", "ASRL"))
        ]
        self.controls = {
            "resource": self._choice(resources),
            "baud": self._choice([(str(value), value) for value in BAUD_RATES]),
            "parity": self._choice([(value.title(), value) for value in PARITIES]),
            "io_timeout": PrecisionDoubleSpinBox(),
        }
        self.io_timeout = self.controls["io_timeout"]
        self.io_timeout.setDecimals(1)
        self.io_timeout.setRange(.1, 5.)
        for key, label in (("resource", "SR830 resource"), ("baud", "RS-232 baud rate"),
                           ("parity", "RS-232 parity"), ("io_timeout", "I/O timeout (s)")):
            form.addRow(label, self.controls[key])
        note = QLabel(
            "One SR830 per instance, one selected harmonic, voltage input and external reference. "
            "Use multiple instances for multiple instruments. Connect an independent excitation source. "
            "This module does not control Sine Out, whose minimum output is 4 mV RMS."
        )
        note.setWordWrap(True)
        form.addRow(note)
        tabs.addTab(communication, "Instrument")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        signal = QWidget()
        signal_form = QFormLayout(signal)
        self.controls["reference_slope"] = self._choice([("Sine", 0), ("TTL rising", 1), ("TTL falling", 2)])
        self.controls["phase"] = PrecisionDoubleSpinBox()
        self.controls["phase"].setDecimals(2)
        self.controls["phase"].setRange(-180, 179.99)
        self.controls["harmonic"] = QSpinBox()
        self.controls["harmonic"].setRange(1, 19999)
        for key, label in (("reference_slope", "External reference trigger"),
                           ("phase", "Reference phase (°)"), ("harmonic", "Detection harmonic")):
            signal_form.addRow(label, self.controls[key])
        for key, _command, label, options, _default in SETTINGS:
            self.controls[key] = self._choice([(label, index) for index, label in enumerate(options)])
            signal_form.addRow(label, self.controls[key])
        scroll.setWidget(signal)
        tabs.addTab(scroll, "Signal")
        self.status_widget = QLabel("No measurement yet")
        self.status_widget.setWordWrap(True)
        self.load({})

    @staticmethod
    def _choice(items):
        combo = QComboBox()
        for label, code in items:
            combo.addItem(label, code)
        return combo

    def load(self, settings):
        values = default_settings() | dict(settings)
        blockers = [QSignalBlocker(widget) for widget in self.controls.values()]
        for key, widget in self.controls.items():
            value = values[key]
            if isinstance(widget, QComboBox):
                index = widget.findData(value)
                if index < 0 and key == "resource":
                    widget.addItem(f"Unavailable — {value}", value)
                    index = widget.count() - 1
                if index < 0:
                    raise ValueError(f"{key}: unsupported value {value!r}")
                widget.setCurrentIndex(index)
            else:
                widget.setValue(value)
        del blockers

    def dump(self):
        return {key: widget.currentData() if isinstance(widget, QComboBox) else widget.value()
                for key, widget in self.controls.items()}

    def show_status(self, status):
        self.status_widget.setText("\n".join(f"{key}: {value}" for key, value in status.items()))
