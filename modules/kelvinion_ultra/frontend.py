"""Settings only; loading a file never connects or applies it."""

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QLabel, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)
from labcontrol.ui.widgets import PrecisionDoubleSpinBox

from .constants import CURRENT_RANGES, default_settings


class Frontend(QWidget):
    def __init__(self, api):
        super().__init__()
        self.api = api
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        self.resource = QComboBox()
        self.resource.addItem("Select instrument…", "")
        for resource_id, info in sorted(api.resources().items()):
            self.resource.addItem(f"{resource_id} — {info['address']}", resource_id)
        self.io_timeout = PrecisionDoubleSpinBox()
        self.io_timeout.setRange(.1, 30)
        self.io_timeout.setDecimals(1)
        self.io_timeout.setSuffix(" s")
        self.extra_settle = PrecisionDoubleSpinBox()
        self.extra_settle.setRange(0, 300)
        self.extra_settle.setDecimals(1)
        self.extra_settle.setSuffix(" s")
        form.addRow("Measurement resource", self.resource)
        form.addRow("I/O timeout", self.io_timeout)
        form.addRow("Extra settling", self.extra_settle)
        self.channels = {}
        for slot, channel in enumerate("ABC", 1):
            group = QGroupBox(f"R{slot} — Input {channel}")
            channel_form = QFormLayout(group)
            enabled = QCheckBox("Enabled")
            current = QComboBox()
            # Hardware code is itemData, never the row number. Display in
            # increasing physical current; Ultra codes therefore decrease.
            for code, label, _value in sorted(CURRENT_RANGES, key=lambda item: item[2]):
                current.addItem(f"{label} (code {code})", code)
            sensor = QComboBox()
            for value in ("NTC_RTD", "PTC_RTD"):
                sensor.addItem(value, value)
            channel_form.addRow(enabled)
            channel_form.addRow("Excitation current", current)
            channel_form.addRow("Sensor type while measuring", sensor)
            self.channels[channel] = {"enabled": enabled, "current_range": current, "sensor_type": sensor}
            form.addRow(group)
        note = QLabel(
            "A/B/C inputs only. Set each enabled input to current mode (I) on the instrument before Apply. "
            "Voltage/resistance range, auto-range, frequency and filter remain instrument settings. "
            "The module reads their actual ranges and waits Change Pause + enabled Filter Settle + Extra settling. "
            "Apply keeps excitation OFF; each measurement ends OFF. "
            "Current code 1 is unavailable: the supplied manual duplicates its value with code 2."
        )
        note.setWordWrap(True)
        form.addRow(note)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        self.status_widget = QWidget()
        status_form = QFormLayout(self.status_widget)
        self.status_labels = {}
        for name in ("Connection", "Identity", "Applied Settings", "Sequence", "Last Channel", "Last Reading"):
            label = QLabel("—")
            label.setWordWrap(True)
            self.status_labels[name] = label
            status_form.addRow(name, label)
        refresh = QPushButton("Refresh Status")
        refresh.clicked.connect(api.refresh)
        status_form.addRow(refresh)
        self.load({})

    def dump(self):
        return {
            "resource": self.resource.currentData(),
            "io_timeout_seconds": self.io_timeout.value(),
            "extra_settle_seconds": self.extra_settle.value(),
            "channels": {
                channel: {
                    "enabled": widgets["enabled"].isChecked(),
                    "current_range": widgets["current_range"].currentData(),
                    "sensor_type": widgets["sensor_type"].currentData(),
                } for channel, widgets in self.channels.items()
            },
        }

    def load(self, settings):
        values = default_settings()
        values.update(settings)
        widgets = [self.resource, self.io_timeout, self.extra_settle]
        widgets += [widget for channel in self.channels.values() for widget in channel.values()]
        blockers = [QSignalBlocker(widget) for widget in widgets]
        resource = values["resource"]
        if self.resource.findData(resource) < 0:
            self.resource.addItem(f"{resource} (unavailable)", resource)
        self.resource.setCurrentIndex(self.resource.findData(resource))
        self.io_timeout.setValue(values["io_timeout_seconds"])
        self.extra_settle.setValue(values["extra_settle_seconds"])
        for channel, channel_widgets in self.channels.items():
            item = values["channels"][channel]
            channel_widgets["enabled"].setChecked(item["enabled"])
            for key in ("current_range", "sensor_type"):
                combo = channel_widgets[key]
                value = item[key]
                if combo.findData(value) < 0:
                    combo.addItem(f"Unsupported saved value: {value}", value)
                combo.setCurrentIndex(combo.findData(value))
        del blockers

    def show_status(self, status):
        for name, value in status.items():
            if name in self.status_labels:
                self.status_labels[name].setText(str(value))
