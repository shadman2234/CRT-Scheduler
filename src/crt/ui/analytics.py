"""Analytics page: will show weekly review counts, time spent and topic performance."""

from PySide6.QtWidgets import QWidget

from crt.ui.placeholder import PlaceholderPage


class AnalyticsPage(PlaceholderPage):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            "Analytics",
            "Weekly review counts, time spent, and performance by topic will appear here.",
            parent,
        )
