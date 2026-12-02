"""Settings only; loading a file never connects or applies it."""

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QLabel, QPushButton,
    QScrollArea, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)
from labcontrol.ui.widgets import PrecisionDoubleSpinBox

from .constants import (
    CHANNELS, EXTERNAL_CHANNELS, FREQUENCIES, CURRENT_RANGES, VOLTAGE_RANGES,
    RESISTANCE_RANGES, default_channel, default_settings,
)


class Frontend(QWidget):
    def __init__(self, api):
        super().__init__()
        self.api = api
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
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
        note = QLabel(
            "A/B/C without a scanner; with a scanner, B/C plus A01-A16 (the scanner occupies A). "
            "Set each input below. Apply keeps excitation OFF. Each measurement holds one selected scanner "
            "input through Change Pause + enabled Filter Settle + scanner Dwell + Extra settling, "
            "then closes all scanner inputs and unlocks. Current code 1 is unverified in the supplied manual."
        )
        note.setWordWrap(True)
        form.addRow(note)
        tabs.addTab(content, "Communication")
        input_page = QWidget()
        input_layout = QVBoxLayout(input_page)
        self.selector = QComboBox()
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        input_layout.addWidget(self.selector)
        input_layout.addWidget(self.summary)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.pages = QStackedWidget()
        scroll.setWidget(self.pages)
        input_layout.addWidget(scroll)
        self.selector.currentIndexChanged.connect(self.pages.setCurrentIndex)
        self.channels = {}
        for slot, channel in enumerate(CHANNELS, 1):
            self.selector.addItem(f"R{slot} - {channel}", channel)
            group = QGroupBox(f"R{slot} — Input {channel}")
            channel_form = QFormLayout(group)
            enabled = QCheckBox("Enabled")
            widgets = {
                "enabled": enabled,
                "sensor_type": self._choice((("NTC_RTD", "NTC_RTD"), ("PTC_RTD", "PTC_RTD"))),
                "mode": self._choice((("Current", "I"), ("Voltage", "V"))),
                "autorange": self._choice((("Auto", "A"), ("Manual", "M"))),
                "frequency": self._choice((f"{frequency:g} Hz", frequency) for frequency in FREQUENCIES),
                "filter_enabled": QCheckBox("Enabled"),
                "common_mode_reduction": QCheckBox("Enabled"),
            }
            for key, table in (("current_range", CURRENT_RANGES), ("voltage_range", VOLTAGE_RANGES),
                               ("resistance_range", RESISTANCE_RANGES)):
                # Physical order is independent of hardware code order.
                widgets[key] = self._choice((f"{label} (code {code})", code)
                                            for code, label, _ in sorted(table, key=lambda item: item[2]))
            for key in ("pause_seconds", "filter_seconds", "filter_window_percent", "dwell_seconds"):
                widget = PrecisionDoubleSpinBox(group)
                widget.setDecimals(1)
                widget.setRange(0, 100 if key == "filter_window_percent" else 1e6)
                widget.setSuffix(" %" if key == "filter_window_percent" else " s")
                widgets[key] = widget
                if key == "dwell_seconds" and channel not in EXTERNAL_CHANNELS:
                    widget.hide()
            channel_form.addRow(enabled)
            for key, label in (
                ("sensor_type", "Sensor type while measuring"), ("mode", "Excitation mode"),
                ("current_range", "Current excitation"), ("voltage_range", "Voltage excitation"),
                ("autorange", "Resistance range selection"), ("resistance_range", "Manual resistance range"),
                ("frequency", "Frequency"), ("pause_seconds", "Change Pause"),
                ("filter_enabled", "Filter"), ("filter_seconds", "Filter Settle"),
                ("filter_window_percent", "Filter window"), ("common_mode_reduction", "Common-mode reduction"),
            ):
                channel_form.addRow(label, widgets[key])
            if channel in EXTERNAL_CHANNELS:
                channel_form.addRow("Scanner Dwell", widgets["dwell_seconds"])
            self.channels[channel] = widgets
            for key in ("mode", "autorange"):
                widgets[key].currentIndexChanged.connect(self._update_controls)
            widgets["filter_enabled"].toggled.connect(self._update_controls)
            enabled.toggled.connect(self._update_controls)
            self.pages.addWidget(group)
        tabs.addTab(input_page, "Inputs")
        self.status_widget = QWidget()
        status_form = QFormLayout(self.status_widget)
        self.status_labels = {}
        for name in ("Connection", "Identity", "Applied Settings", "Sequence", "Scanner", "Last Channel", "Last Reading"):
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
                channel: {key: widget.isChecked() if isinstance(widget, QCheckBox)
                          else widget.currentData() if isinstance(widget, QComboBox) else widget.value()
                          for key, widget in widgets.items()}
                for channel, widgets in self.channels.items()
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
            item = default_channel(channel) | values["channels"].get(channel, {})
            for key, widget in channel_widgets.items():
                value = item[key]
                if isinstance(widget, QCheckBox):
                    widget.setChecked(value)
                elif isinstance(widget, QComboBox):
                    if widget.findData(value) < 0:
                        widget.addItem(f"Unsupported saved value: {value}", value)
                    widget.setCurrentIndex(widget.findData(value))
                else:
                    widget.setValue(value)
        del blockers
        self._update_controls()

    @staticmethod
    def _choice(options):
        combo = QComboBox()
        for label, code in options:
            combo.addItem(label, code)
        return combo

    def _update_controls(self):
        enabled = []
        for index, (channel, widgets) in enumerate(self.channels.items()):
            selected = widgets["enabled"].isChecked()
            if selected:
                enabled.append(channel)
            self.selector.setItemText(index, f"R{index + 1} - {channel}" + (" (Enabled)" if selected else ""))
            widgets["current_range"].setEnabled(widgets["mode"].currentData() == "I")
            widgets["voltage_range"].setEnabled(widgets["mode"].currentData() == "V")
            widgets["resistance_range"].setEnabled(widgets["autorange"].currentData() == "M")
            for key in ("filter_seconds", "filter_window_percent"):
                widgets[key].setEnabled(widgets["filter_enabled"].isChecked())
        self.summary.setText("Enabled inputs: " + (", ".join(enabled) if enabled else "None"))

    def show_status(self, status):
        for name, value in status.items():
            if name in self.status_labels:
                self.status_labels[name].setText(str(value))
