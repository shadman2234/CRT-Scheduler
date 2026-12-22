"""Application entry point."""

import sys

from PySide6.QtWidgets import QApplication

from crt.ui.main_window import MainWindow

APP_NAME = "CRT Scheduler"


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
