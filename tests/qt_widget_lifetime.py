"""Lifetime fixture for legacy tests that construct complete Qt widget trees."""

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication


@pytest.fixture
def qt_application():
    app = QApplication.instance() or QApplication(["aura-widget-test"])
    existing = set(app.topLevelWidgets())
    yield app
    # close() hides a QWidget. Signal connections can keep it and its entire
    # child tree alive until an unrelated test allocates more native objects.
    for widget in app.topLevelWidgets():
        if widget not in existing:
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
