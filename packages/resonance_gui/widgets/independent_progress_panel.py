"""Compact read-only inspector for the selected independent task."""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QProgressBar, QScrollArea, QSizePolicy, QStackedWidget, QTextBrowser,
    QVBoxLayout, QWidget,
)
from .disclosure_section import DisclosureSection


class IndependentProgressPanel(QFrame):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("smallTaskPanel")
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 10)
        heading = QHBoxLayout()
        self.title = QLabel("任务进度", self)
        self.title.setObjectName("workflowTitle")
        self.title.setWordWrap(True)
        self.status = QLabel(self)
        self.status.setObjectName("smallTaskRunStatus")
        heading.addWidget(self.title, 1)
        heading.addWidget(self.status)
        root.addLayout(heading)
        self.headline = QLabel(self)
        self.headline.setTextFormat(Qt.TextFormat.PlainText)
        self.headline.setWordWrap(True)
        root.addWidget(self.headline)
        self.meter = QProgressBar(self)
        root.addWidget(self.meter)
        self.details = QTextBrowser(self)
        self.details.setReadOnly(True)
        self.details.setOpenLinks(False)
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.details.setAccessibleName("任务进度明细")
        self.details.setMinimumSize(0, 0)
        self.details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        root.addWidget(self.details, 1)
        self.more = DisclosureSection("运行详情", self)
        self.more_scroll = QScrollArea(self.more.body)
        self.more_scroll.setWidgetResizable(True)
        self.more_scroll.setMaximumHeight(160)
        self.more_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.more_pages = QStackedWidget(self.more_scroll)
        self.more_scroll.setWidget(self.more_pages)
        self.more.body_layout.addWidget(self.more_scroll)
        root.addWidget(self.more)
        self._original_details: dict[str, QWidget] = {}
        self._task = ""

    def attach_details(self, title: str, *widgets: QWidget) -> None:
        page = QWidget(self.more_pages)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        for widget in widgets:
            widget.setParent(page)
            layout.addWidget(widget)
            widget.show()
        layout.addStretch(1)
        self.more_pages.addWidget(page)
        self._original_details[title] = page

    def display(self, title: str, view: Mapping[str, Any], state: str) -> None:
        self.title.setText(title + "进度")
        badge = {"idle": "待运行", "running": "运行中", "success": "已完成",
                 "failed": "失败", "cancelled": "已停止", "stopping": "停止中"}
        self.status.setText(str(view.get("badge") or badge.get(state, state)))
        self.status.setProperty("status", {"failed": "error", "idle": "waiting"}.get(state, state))
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.headline.setText(str(view.get("headline") or ""))
        meter = view.get("meter")
        self.meter.hide()
        if (isinstance(meter, (list, tuple)) and len(meter) == 4
                and isinstance(meter[1], (int, float)) and isinstance(meter[2], (int, float))
                and meter[2] > 0):
            label, current, total, unit = meter
            self.meter.setRange(0, 1000)
            self.meter.setValue(round(max(0, min(1, current / total)) * 1000))
            self.meter.setFormat(f"{label}  {current} / {total} {unit}")
            self.meter.show()

        def safe(value: Any) -> str:
            return escape(str(value)).replace("\n", "<br>")

        def table(rows: Any) -> str:
            cells = []
            for row in rows or ():
                if isinstance(row, (tuple, list)) and len(row) == 2:
                    cells.append(f'<tr><td style="color:#706a60">{safe(row[0])}</td>'
                                 f'<td><b>{safe(row[1])}</b></td></tr>')
            return '<table width="100%" cellspacing="3">' + "".join(cells) + '</table>' if cells else ""

        body = []
        focus = view.get("focus")
        if isinstance(focus, (tuple, list)) and len(focus) >= 2:
            body.append(f'<p style="background:#e4ebdc">{safe(focus[0])}<br>'
                        f'<b style="font-size:16px">{safe(focus[1])}</b>'
                        + (f'<br>{safe(focus[2])}' if len(focus) > 2 and focus[2] else "") + '</p>')
        body.append(table(view.get("rows")))
        for group in view.get("groups") or ():
            if isinstance(group, Mapping):
                body.append('<p><b>' + safe(group.get("title", "")) + '</b></p>')
                body.append(table(group.get("rows")))
        if view.get("note"):
            body.append('<p>' + safe(view["note"]) + '</p>')
        scroll = self.details.verticalScrollBar()
        position = scroll.value() if self._task == title else 0
        if self._task != title:
            self.more.toggle.setChecked(False)
        self._task = title
        page = self._original_details.get(title)
        self.more.setVisible(page is not None and state != "idle")
        if page is not None:
            self.more_pages.setCurrentWidget(page)
        self.details.setHtml("".join(body))
        scroll.setValue(position)
