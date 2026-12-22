import pytest

from crt.ui.analytics import AnalyticsPage
from crt.ui.dashboard import DashboardPage
from crt.ui.main_window import MainWindow
from crt.ui.review import ReviewPage
from crt.ui.task_manager import TaskManagerPage


@pytest.fixture
def window(qapp):
    win = MainWindow()
    yield win
    win.close()
    win.deleteLater()


def test_sidebar_lists_all_pages(window):
    labels = [window.sidebar.item(i).text() for i in range(window.sidebar.count())]
    assert labels == ["Dashboard", "Tasks", "Review", "Analytics"]
    assert window.pages.count() == len(labels)


def test_starts_on_dashboard(window):
    assert window.sidebar.currentRow() == 0
    assert isinstance(window.current_page(), DashboardPage)


@pytest.mark.parametrize(
    ("label", "page_type"),
    [
        ("Tasks", TaskManagerPage),
        ("Review", ReviewPage),
        ("Analytics", AnalyticsPage),
        ("Dashboard", DashboardPage),
    ],
)
def test_navigate_to_shows_matching_page(window, label, page_type):
    window.navigate_to(label)
    assert isinstance(window.current_page(), page_type)


def test_clicking_sidebar_row_switches_page(window):
    window.sidebar.setCurrentRow(2)
    assert isinstance(window.current_page(), ReviewPage)


def test_navigate_to_unknown_page_raises(window):
    with pytest.raises(ValueError):
        window.navigate_to("Nope")
