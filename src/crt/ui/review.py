"""Review page: will run timed review sessions and record ratings."""

from PySide6.QtWidgets import QWidget

from crt.ui.placeholder import PlaceholderPage


class ReviewPage(PlaceholderPage):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            "Review",
            "Review sessions with an optional timer and Again / Hard / Good / Easy ratings "
            "will run here.",
            parent,
        )
