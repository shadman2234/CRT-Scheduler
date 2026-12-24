"""Review session page: timed cold-recall workflow and FSRS grading."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
import json
import logging
from pathlib import Path
import re

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from crt.models import DueTask, ReviewRating, utc_now
from crt.repositories.sqlite_repository import RepositoryError
from crt.services.mutator import BaseTaskSpec, DEFAULT_MODEL, MutatedTask, mutate_task

logger = logging.getLogger(__name__)
from crt.services.review_service import (
    ReviewService,
    ReviewServiceError,
    is_eligible_for_mutation,
    pack_review_session,
)


class _MutationWorkerSignals(QObject):
    """Signals emitted from the background mutation worker to the GUI thread."""

    finished = Signal(int, object)


class _MutationWorker(QRunnable):
    """Background task invoking `mutator_fn` off the Qt GUI thread."""

    def __init__(
        self,
        request_id: int,
        base_task: BaseTaskSpec,
        mutator_fn: Callable[..., MutatedTask | None],
        mutation_hint: str | None = None,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.base_task = base_task
        self.mutator_fn = mutator_fn
        self.mutation_hint = mutation_hint
        self.signals = _MutationWorkerSignals()

    def run(self) -> None:
        try:
            if self.mutation_hint:
                result = self.mutator_fn(
                    self.base_task, mutation_hint=self.mutation_hint
                )
            else:
                result = self.mutator_fn(self.base_task)
        except Exception:
            result = None
        try:
            self.signals.finished.emit(self.request_id, result)
        except RuntimeError:
            pass


def _due_task_to_base_spec(due_task: DueTask) -> BaseTaskSpec:
    return BaseTaskSpec(
        domain=due_task.concept.domain,
        topic=due_task.concept.topic,
        concept=due_task.concept.name,
        task_type=due_task.task.task_type.value,
        title=due_task.task.title,
        prompt=due_task.task.prompt,
        expected_minutes=due_task.task.expected_minutes,
        success_criteria=due_task.task.success_criteria,
    )


class ReviewState(StrEnum):
    """Explicit state machine for a single-task review session."""

    EMPTY = "empty"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    GRADING = "grading"
    COMPLETED = "completed"


_HINT_MARKER_RE = re.compile(r"(?:^|\s+)(\d+)\s*\.\s*")


_LINE_NUMBER_RE = re.compile(r"^\s*(\d+)\s*\.\s*")

_LATEX_SYMBOL_MAP: dict[str, str] = {
    r"\Theta": "Θ",
    r"\theta": "θ",
    r"\Omega": "Ω",
    r"\omega": "ω",
    r"\Sigma": "Σ",
    r"\sigma": "σ",
    r"\Delta": "Δ",
    r"\delta": "δ",
    r"\Lambda": "Λ",
    r"\lambda": "λ",
    r"\alpha": "α",
    r"\beta": "β",
    r"\gamma": "γ",
    r"\epsilon": "ε",
    r"\varepsilon": "ε",
    r"\mu": "μ",
    r"\pi": "π",
    r"\phi": "φ",
    r"\Phi": "Φ",
    r"\infty": "∞",
    r"\leq": "≤",
    r"\le": "≤",
    r"\geq": "≥",
    r"\ge": "≥",
    r"\neq": "≠",
    r"\ne": "≠",
    r"\approx": "≈",
    r"\times": "×",
    r"\cdot": "·",
    r"\pm": "±",
    r"\sqrt": "√",
    r"\rightarrow": "→",
    r"\to": "→",
    r"\leftarrow": "←",
    r"\Rightarrow": "⇒",
    r"\notin": "∉",
    r"\in": "∈",
    r"\subseteq": "⊆",
    r"\subset": "⊂",
    r"\cup": "∪",
    r"\cap": "∩",
    r"\forall": "∀",
    r"\exists": "∃",
    r"\sum": "∑",
    r"\prod": "∏",
    r"\log": "log",
    r"\not": "¬",
}
_LATEX_TOKEN_RE = re.compile(
    "|".join(re.escape(k) for k in sorted(_LATEX_SYMBOL_MAP, key=len, reverse=True))
    + r"(?![A-Za-z])"
)
_SUPERSCRIPT_MAP = str.maketrans(
    "0123456789+-=()nijkabcmpxyz",
    "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱʲᵏᵃᵇᶜᵐᵖˣʸᶻ",
)
_SUBSCRIPT_MAP = str.maketrans(
    "0123456789+-=()aeijknmox",
    "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑᵢⱼₖₙₘₒₓ",
)
_SUP_RE = re.compile(r"\^\{([0-9+\-=()nijkabcmpxyz]+)\}|\^([0-9+\-=()nijkabcmpxyz]+)")
_SUB_RE = re.compile(r"_\{([0-9+\-=()aeijknmox]+)\}|_([0-9aeijknmox])")


def format_math_symbols(text: str) -> str:
    """Convert common LaTeX commands, `^exp`, and `_sub` notation into Unicode math."""
    converted = _LATEX_TOKEN_RE.sub(lambda m: _LATEX_SYMBOL_MAP[m.group(0)], text)
    converted = _SUP_RE.sub(
        lambda m: (m.group(1) or m.group(2)).translate(_SUPERSCRIPT_MAP), converted
    )
    converted = _SUB_RE.sub(
        lambda m: (m.group(1) or m.group(2)).translate(_SUBSCRIPT_MAP), converted
    )
    return converted


class _NotesTextEdit(QPlainTextEdit):
    """Multiline notes editor with optional auto-numbering on Enter and Unicode math paste."""

    def __init__(
        self,
        auto_number_enabled: Callable[[], bool],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._auto_number_enabled = auto_number_enabled

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, value: str) -> None:
        self.setPlainText(value)

    def insertFromMimeData(self, source) -> None:  # type: ignore[override]
        if source.hasText():
            self.insertPlainText(format_math_symbols(source.text()))
            return
        super().insertFromMimeData(source)

    def focusInEvent(self, event) -> None:  # type: ignore[override]
        super().focusInEvent(event)
        if self._auto_number_enabled() and not self.toPlainText():
            cursor = self.textCursor()
            cursor.insertText("1. ")
            self.setTextCursor(cursor)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            and self._auto_number_enabled()
        ):
            cursor = self.textCursor()
            current_line = cursor.block().text()
            match = _LINE_NUMBER_RE.match(current_line)
            next_num = int(match.group(1)) + 1 if match else 1
            cursor.insertText(f"\n{next_num}. ")
            self.setTextCursor(cursor)
            return
        super().keyPressEvent(event)


def parse_numbered_hints(notes: str | None) -> list[str]:
    """Parse sequential numbered hint items from freeform notes.

    Supports both multi-line lists (`1. first\\n2. second`) and inline items
    (`1 .first  2. second`). Returns an empty list if no numbered items exist.
    """
    if not notes or not isinstance(notes, str):
        return []
    matches = list(_HINT_MARKER_RE.finditer(notes))
    if not matches:
        return []

    hints: list[str] = []
    for idx, match in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(notes)
        item = notes[match.end() : end].strip()
        if item:
            hints.append(item)
    return hints


def format_countdown(seconds: int) -> str:
    """Format non-negative seconds as MM:SS."""
    clamped = max(0, seconds)
    minutes, secs = divmod(clamped, 60)
    return f"{minutes:02d}:{secs:02d}"


def format_local_datetime(dt: datetime) -> str:
    """Convert an aware UTC datetime to local time for display."""
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


def _normalize_notes(text: str) -> str:
    stripped = text.strip()
    return "" if stripped == "1." else stripped


_START_TIMER_NOTICE = "Start timer to see the task."
_RESUME_TIMER_NOTICE = "Resume timer to see the full task."


def preview_prompt(prompt: str, *, notice: str = _START_TIMER_NOTICE) -> str:
    """Return roughly the first 50% of `prompt` with a start/resume-timer notice."""
    text = prompt.strip()
    if not text:
        return ""
    cutoff = max(1, len(text) // 2)
    space_idx = text.rfind(" ", 0, cutoff)
    snippet = text[:space_idx].rstrip() if space_idx > 0 else text[:cutoff]
    return f"{snippet}...\n\n{notice}"


class ReviewPage(QWidget):
    """Run one-task-at-a-time timed cold-recall reviews and submit FSRS ratings."""

    review_completed = Signal()

    def __init__(
        self,
        review_service: ReviewService | None = None,
        *,
        now_provider: Callable[[], datetime] = utc_now,
        mutator_fn: Callable[..., MutatedTask | None] | None = mutate_task,
        enable_mutation: bool = True,
        confirm_mutation: Callable[[int], bool | tuple[bool, str | None]] | None = None,
        thread_pool: QThreadPool | None = None,
        timer_state_path: Path | str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._review_service = review_service
        self._now_provider = now_provider
        self._mutator_fn = mutator_fn
        self._enable_mutation = enable_mutation and mutator_fn is not None
        self._confirm_mutation = confirm_mutation
        self._thread_pool = thread_pool if thread_pool is not None else QThreadPool.globalInstance()
        self._timer_state_path = Path(timer_state_path) if timer_state_path is not None else None

        self._due_tasks: list[DueTask] = []
        self._current_index: int = 0
        self._state: ReviewState = ReviewState.EMPTY
        self._remaining_seconds: int = 0
        self._elapsed_seconds: int = 0
        self._is_paused: bool = False
        self._restored_paused: bool = False
        self._is_submitting: bool = False
        self._is_mutating: bool = False
        self._active_mutation_request_id: int = 0
        self._available_hints: list[str] = []
        self._hint_count: int = 0
        self._saved_notes: str = ""
        self._full_prompt: str = ""

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_timer_tick)

        self._build_ui()
        self._connect_signals()

        if self._review_service is not None:
            self.refresh()
        else:
            self._apply_empty_state("Review service is not configured.")

    # ------------------------------------------------------------------ Properties

    @property
    def state(self) -> ReviewState:
        return self._state

    @property
    def remaining_seconds(self) -> int:
        return self._remaining_seconds

    @property
    def elapsed_seconds(self) -> int:
        return self._elapsed_seconds

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def current_due_task(self) -> DueTask | None:
        if 0 <= self._current_index < len(self._due_tasks):
            return self._due_tasks[self._current_index]
        return None

    # ------------------------------------------------------------------ UI construction

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(12)

        header_row = QHBoxLayout()
        heading = QLabel("Review")
        heading.setObjectName("pageHeading")
        font = heading.font()
        font.setPointSize(font.pointSize() + 8)
        font.setBold(True)
        heading.setFont(font)
        header_row.addWidget(heading)

        self.queue_label = QLabel("0 due tasks")
        self.queue_label.setObjectName("queueLabel")
        header_row.addWidget(self.queue_label)
        header_row.addStretch(1)

        self.use_original_button = QPushButton("Use Original")
        self.use_original_button.setObjectName("useOriginalButton")
        self.use_original_button.setVisible(False)
        header_row.addWidget(self.use_original_button)

        self.refresh_button = QPushButton("Refresh Queue")
        header_row.addWidget(self.refresh_button)
        root.addLayout(header_row)

        self.status_label = QLabel("")
        self.status_label.setObjectName("reviewStatusLabel")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        # Task metadata & prompt
        self.task_group = QGroupBox("Current Task")
        task_layout = QVBoxLayout(self.task_group)
        task_layout.setSpacing(8)

        meta_row = QHBoxLayout()
        self.task_type_label = QLabel("")
        self.task_type_label.setObjectName("taskTypeLabel")
        type_font = self.task_type_label.font()
        type_font.setPointSize(type_font.pointSize() + 4)
        type_font.setBold(True)
        self.task_type_label.setFont(type_font)
        self.task_type_label.setStyleSheet("color: #4dd0e1;")

        self.task_code_label = QLabel("")
        self.task_code_label.setObjectName("taskCodeLabel")
        code_font = self.task_code_label.font()
        code_font.setPointSize(code_font.pointSize() + 1)
        code_font.setBold(True)
        self.task_code_label.setFont(code_font)
        self.task_code_label.setStyleSheet("color: #80deea;")

        self.task_title_label = QLabel("No due tasks")
        self.task_title_label.setObjectName("taskTitleLabel")
        title_font = self.task_title_label.font()
        title_font.setPointSize(title_font.pointSize() + 5)
        title_font.setBold(True)
        self.task_title_label.setFont(title_font)

        self.concept_label = QLabel("")
        self.concept_label.setObjectName("conceptLabel")
        concept_font = self.concept_label.font()
        concept_font.setPointSize(concept_font.pointSize() + 1)
        self.concept_label.setFont(concept_font)

        self.due_info_label = QLabel("")
        self.due_info_label.setObjectName("dueInfoLabel")
        due_font = self.due_info_label.font()
        due_font.setPointSize(due_font.pointSize() + 1)
        self.due_info_label.setFont(due_font)
        self.due_info_label.setStyleSheet("color: #ffb74d;")

        self.variant_badge_label = QLabel("")
        self.variant_badge_label.setObjectName("variantBadgeLabel")
        badge_font = self.variant_badge_label.font()
        badge_font.setPointSize(badge_font.pointSize())
        badge_font.setBold(True)
        self.variant_badge_label.setFont(badge_font)
        self.variant_badge_label.setStyleSheet("color: #b0bec5;")

        meta_row.addWidget(self.task_type_label)
        meta_row.addWidget(self.task_code_label)
        meta_row.addWidget(self.task_title_label, stretch=1)
        meta_row.addWidget(self.variant_badge_label)
        meta_row.addWidget(self.concept_label)
        meta_row.addWidget(self.due_info_label)
        task_layout.addLayout(meta_row)

        prompt_header = QHBoxLayout()
        prompt_label = QLabel("Prompt:")
        prompt_label_font = prompt_label.font()
        prompt_label_font.setPointSize(prompt_label_font.pointSize() + 2)
        prompt_label_font.setBold(True)
        prompt_label.setFont(prompt_label_font)
        prompt_header.addWidget(prompt_label)
        prompt_header.addStretch(1)
        self.copy_prompt_button = QPushButton("Copy Prompt")
        self.copy_prompt_button.setObjectName("copyPromptButton")
        self.copy_prompt_button.setStyleSheet("padding: 4px 12px; min-height: 26px;")
        prompt_header.addWidget(self.copy_prompt_button)
        task_layout.addLayout(prompt_header)

        self.prompt_view = QPlainTextEdit()
        self.prompt_view.setReadOnly(True)
        self.prompt_view.setMinimumHeight(140)
        prompt_font = self.prompt_view.font()
        prompt_font.setPointSize(17)
        self.prompt_view.setFont(prompt_font)
        self.prompt_view.setStyleSheet(
            "QPlainTextEdit { font-size: 17pt; padding: 14px; }"
        )
        task_layout.addWidget(self.prompt_view, stretch=3)

        self.show_hint_button = QPushButton("Show Hint")
        self.show_hint_button.setObjectName("showHintButton")
        self.show_hint_button.setVisible(False)
        hint_row = QHBoxLayout()
        hint_row.addWidget(self.show_hint_button)
        hint_row.addStretch(1)
        task_layout.addLayout(hint_row)

        self.hints_label = QLabel("")
        self.hints_label.setObjectName("hintsLabel")
        self.hints_label.setWordWrap(True)
        self.hints_label.setStyleSheet("color: #ffe082; font-size: 13pt; padding: 4px 2px;")
        self.hints_label.setVisible(False)
        task_layout.addWidget(self.hints_label)

        self.criteria_heading = QLabel("Success Criteria:")
        criteria_label_font = self.criteria_heading.font()
        criteria_label_font.setPointSize(criteria_label_font.pointSize() + 2)
        criteria_label_font.setBold(True)
        self.criteria_heading.setFont(criteria_label_font)

        self.criteria_view = QPlainTextEdit()
        self.criteria_view.setReadOnly(True)
        self.criteria_view.setMinimumHeight(110)
        criteria_font = self.criteria_view.font()
        criteria_font.setPointSize(14)
        self.criteria_view.setFont(criteria_font)
        self.criteria_view.setStyleSheet("QPlainTextEdit { padding: 12px; }")
        task_layout.addWidget(self.criteria_heading)
        task_layout.addWidget(self.criteria_view, stretch=2)
        root.addWidget(self.task_group, stretch=3)

        # Compact timer bar
        timer_group = QGroupBox("Session Timer")
        timer_layout = QHBoxLayout(timer_group)
        timer_layout.setContentsMargins(14, 10, 14, 10)
        timer_layout.setSpacing(10)

        self.timer_label = QLabel("00:00")
        self.timer_label.setObjectName("timerLabel")
        timer_font = self.timer_label.font()
        timer_font.setPointSize(16)
        timer_font.setBold(True)
        self.timer_label.setFont(timer_font)
        self.timer_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.start_button = QPushButton("Start Timer")
        self.pause_resume_button = QPushButton("Pause")
        self.finish_button = QPushButton("Finish Early")
        for timer_btn in (self.start_button, self.pause_resume_button, self.finish_button):
            timer_btn.setStyleSheet("padding: 6px 14px; min-height: 30px;")

        timer_layout.addWidget(self.timer_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        timer_layout.addSpacing(12)
        timer_layout.addWidget(self.start_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        timer_layout.addWidget(self.pause_resume_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        timer_layout.addWidget(self.finish_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        timer_layout.addStretch(1)
        root.addWidget(timer_group)

        # Larger, easier-to-use grading section
        grading_group = QGroupBox("Grading")
        grading_layout = QVBoxLayout(grading_group)
        grading_layout.setContentsMargins(16, 14, 16, 14)
        grading_layout.setSpacing(12)

        feedback_header = QHBoxLayout()
        feedback_label = QLabel("Notes (optional):")
        feedback_label_font = feedback_label.font()
        feedback_label_font.setPointSize(feedback_label_font.pointSize() + 1)
        feedback_label.setFont(feedback_label_font)
        feedback_header.addWidget(feedback_label)
        feedback_header.addStretch(1)

        self.auto_number_toggle = QCheckBox("Auto-number")
        self.auto_number_toggle.setObjectName("autoNumberToggle")
        self.auto_number_toggle.setChecked(True)
        feedback_header.addWidget(self.auto_number_toggle)
        grading_layout.addLayout(feedback_header)

        self.feedback_input = _NotesTextEdit(self.auto_number_toggle.isChecked)
        self.feedback_input.setPlaceholderText(
            "1. First hint...\n2. Second hint... (press Enter for a new line)"
        )
        self.feedback_input.setMinimumHeight(110)
        feedback_font = self.feedback_input.font()
        feedback_font.setPointSize(12)
        self.feedback_input.setFont(feedback_font)
        self.feedback_input.setStyleSheet("QPlainTextEdit { padding: 8px; }")
        grading_layout.addWidget(self.feedback_input)

        notes_footer = QHBoxLayout()
        notes_footer.addStretch(1)
        self.format_math_button = QPushButton("Format Math")
        self.format_math_button.setObjectName("formatMathButton")
        notes_footer.addWidget(self.format_math_button)
        self.save_notes_button = QPushButton("Save Notes")
        self.save_notes_button.setObjectName("saveNotesButton")
        notes_footer.addWidget(self.save_notes_button)
        grading_layout.addLayout(notes_footer)

        rating_row = QHBoxLayout()
        rating_row.setSpacing(12)
        self.again_button = QPushButton("Again")
        self.hard_button = QPushButton("Hard")
        self.good_button = QPushButton("Good")
        self.easy_button = QPushButton("Easy")
        self.rating_buttons: dict[ReviewRating, QPushButton] = {
            ReviewRating.AGAIN: self.again_button,
            ReviewRating.HARD: self.hard_button,
            ReviewRating.GOOD: self.good_button,
            ReviewRating.EASY: self.easy_button,
        }
        rating_colors = {
            ReviewRating.AGAIN: "#c62828",
            ReviewRating.HARD: "#ef6c00",
            ReviewRating.GOOD: "#2e7d32",
            ReviewRating.EASY: "#0277bd",
        }
        for rating_key, btn in self.rating_buttons.items():
            btn.setMinimumHeight(52)
            btn_font = btn.font()
            btn_font.setPointSize(12)
            btn_font.setBold(True)
            btn.setFont(btn_font)
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {rating_colors[rating_key]}; "
                "color: white; border-radius: 6px; padding: 6px; } "
                "QPushButton:disabled { background-color: #3a3a3a; color: #888888; "
                "border-radius: 6px; padding: 6px; }"
            )
            rating_row.addWidget(btn)
        grading_layout.addLayout(rating_row)

        footer_row = QHBoxLayout()
        self.next_review_label = QLabel("")
        self.next_review_label.setObjectName("nextReviewLabel")
        next_font = self.next_review_label.font()
        next_font.setPointSize(11)
        next_font.setBold(True)
        self.next_review_label.setFont(next_font)

        self.skip_task_button = QPushButton("Skip Task")
        self.skip_task_button.setObjectName("skipTaskButton")
        self.skip_task_button.setMinimumHeight(40)
        self.skip_task_button.setMinimumWidth(140)
        skip_btn_font = self.skip_task_button.font()
        skip_btn_font.setPointSize(11)
        skip_btn_font.setBold(True)
        self.skip_task_button.setFont(skip_btn_font)

        self.next_task_button = QPushButton("Next Task")
        self.next_task_button.setMinimumHeight(40)
        self.next_task_button.setMinimumWidth(140)
        next_btn_font = self.next_task_button.font()
        next_btn_font.setPointSize(11)
        next_btn_font.setBold(True)
        self.next_task_button.setFont(next_btn_font)

        footer_row.addWidget(self.next_review_label, stretch=1)
        footer_row.addWidget(self.skip_task_button)
        footer_row.addWidget(self.next_task_button)
        grading_layout.addLayout(footer_row)

        root.addWidget(grading_group)

    def _connect_signals(self) -> None:
        self.refresh_button.clicked.connect(self.refresh)
        self.use_original_button.clicked.connect(self._on_use_original)
        self.copy_prompt_button.clicked.connect(self._on_copy_prompt)
        self.start_button.clicked.connect(self._on_start_timer)
        self.pause_resume_button.clicked.connect(self._on_toggle_pause)
        self.finish_button.clicked.connect(self._on_finish_early)
        self.show_hint_button.clicked.connect(self._on_show_hint)
        self.format_math_button.clicked.connect(self._on_format_math)
        self.save_notes_button.clicked.connect(self._on_save_notes)
        self.skip_task_button.clicked.connect(self._on_skip_task)
        self.next_task_button.clicked.connect(self._on_next_task)

        for rating, button in self.rating_buttons.items():
            button.clicked.connect(
                lambda _checked=False, r=rating: self._on_submit_rating(r)
            )

    # ------------------------------------------------------------------ Queue & states

    def refresh(self) -> None:
        """Load due and overdue tasks from `ReviewService` and enter READY or EMPTY."""
        self._timer.stop()
        self._is_paused = False
        self._is_submitting = False

        if self._review_service is None:
            self._apply_empty_state("Review service is not configured.")
            return

        try:
            now = self._now_provider()
            all_due = self._review_service.get_due_tasks(as_of=now)
            plan = pack_review_session(
                all_due,
                scheduler=self._review_service.scheduler,
                as_of=now,
            )
            self._due_tasks = list(plan.session_items)
        except (RepositoryError, ReviewServiceError, ValueError) as exc:
            self._due_tasks = []
            self._current_index = 0
            self._apply_empty_state(f"Could not load due tasks: {exc}", is_error=True)
            return

        self._current_index = 0
        if not self._due_tasks:
            self._clear_timer_state()
            self._apply_empty_state("All caught up! No tasks due right now.")
            return

        saved = self._load_timer_state()
        if saved is not None:
            saved_task_id = saved["task_id"]
            for idx, due_task in enumerate(self._due_tasks):
                if due_task.task.id == saved_task_id:
                    self._current_index = idx
                    self._enter_ready_state(due_task, skip_mutation=True)
                    self._state = ReviewState.IN_PROGRESS
                    self._is_paused = True
                    self._restored_paused = True
                    self._remaining_seconds = saved["remaining_seconds"]
                    self._elapsed_seconds = saved["elapsed_seconds"]
                    self._set_prompt_preview(self._full_prompt, notice=_RESUME_TIMER_NOTICE)
                    self.timer_label.setText(format_countdown(self._remaining_seconds))
                    self.start_button.setText("Resume")
                    self.pause_resume_button.setText("Pause")
                    self._sync_controls()
                    self._show_status(
                        "Session paused when app closed. Click Resume to continue.",
                        is_error=False,
                    )
                    return

        self._enter_ready_state(self._due_tasks[0])

    def refresh_if_idle(self) -> None:
        """Reload due tasks when idle or after the current task has been completed."""
        if self._state in (ReviewState.EMPTY, ReviewState.READY, ReviewState.COMPLETED):
            self.refresh()

    def _apply_empty_state(self, message: str, *, is_error: bool = False) -> None:
        self._active_mutation_request_id += 1
        self._is_mutating = False
        self._available_hints = []
        self._hint_count = 0
        self._saved_notes = ""
        self._full_prompt = ""
        self._timer.stop()
        self._state = ReviewState.EMPTY
        self._remaining_seconds = 0
        self._elapsed_seconds = 0
        self._is_paused = False
        self._restored_paused = False
        self._is_submitting = False

        self.queue_label.setText("0 due tasks")
        self.task_type_label.setText("")
        self.task_code_label.setText("")
        self.task_title_label.setText("No due tasks")
        self.variant_badge_label.setText("")
        self.concept_label.setText("")
        self.due_info_label.setText("")
        self.prompt_view.clear()
        self.criteria_view.clear()
        self.criteria_heading.setVisible(False)
        self.criteria_view.setVisible(False)
        self.show_hint_button.setVisible(False)
        self.show_hint_button.setText("Show Hint")
        self.hints_label.clear()
        self.hints_label.setVisible(False)
        self.use_original_button.setVisible(False)
        self.timer_label.setText("00:00")
        self.start_button.setText("Start Timer")
        self.feedback_input.clear()
        self.next_review_label.setText("")

        self._sync_controls()
        self._show_status(message, is_error=is_error)

    def _enter_ready_state(self, due_task: DueTask, *, skip_mutation: bool = False) -> None:
        self._active_mutation_request_id += 1
        self._timer.stop()
        self._state = ReviewState.READY
        self._remaining_seconds = due_task.task.expected_minutes * 60
        self._elapsed_seconds = 0
        self._is_paused = False
        self._restored_paused = False
        self._is_submitting = False
        self._available_hints = []
        self._hint_count = 0
        self._saved_notes = ""
        self._full_prompt = ""

        remaining_count = len(self._due_tasks) - self._current_index
        self.queue_label.setText(
            f"Task {self._current_index + 1} of {len(self._due_tasks)} "
            f"({remaining_count} remaining)"
        )
        self.task_type_label.setText(f"[{due_task.task.task_type.value}]")
        self.task_code_label.setText(due_task.task.task_code)
        self.concept_label.setText(
            f"{due_task.concept.domain} / {due_task.concept.topic} — {due_task.concept.name}"
        )

        now = self._now_provider()
        due_text = format_local_datetime(due_task.due_at)
        if due_task.due_at < now:
            self.due_info_label.setText(f"Overdue (due {due_text})")
        else:
            self.due_info_label.setText(f"Due {due_text}")

        self.criteria_view.setPlainText(due_task.task.success_criteria)
        self.criteria_heading.setVisible(False)
        self.criteria_view.setVisible(False)
        self.hints_label.clear()
        self.hints_label.setVisible(False)
        self.show_hint_button.setText("Show Hint")

        self.timer_label.setText(format_countdown(self._remaining_seconds))
        self.start_button.setText("Start Timer")
        self.pause_resume_button.setText("Pause")
        self.feedback_input.clear()
        self.next_review_label.setText("")

        history = []
        if self._review_service is not None:
            try:
                history = self._review_service.get_review_history(due_task.task.id)
            except (RepositoryError, ReviewServiceError, LookupError, ValueError):
                history = []

        for record in reversed(history):
            parsed_hints = parse_numbered_hints(record.feedback)
            if parsed_hints:
                self._available_hints = parsed_hints
                break

        self.show_hint_button.setVisible(bool(self._available_hints))

        if (
            not skip_mutation
            and self._enable_mutation
            and self._mutator_fn is not None
            and self._review_service is not None
        ):
            if is_eligible_for_mutation(due_task.task, history):
                decision = (
                    self._confirm_mutation(len(history))
                    if self._confirm_mutation is not None
                    else self._prompt_mutation_confirmation(len(history))
                )
                if isinstance(decision, tuple):
                    should_mutate, mutation_hint = decision
                else:
                    should_mutate, mutation_hint = bool(decision), None
                if should_mutate:
                    self._start_mutation_request(due_task, mutation_hint=mutation_hint)
                    return

        self._show_original_task(due_task)

    def _prompt_mutation_confirmation(
        self, review_count: int
    ) -> tuple[bool, str | None]:
        dialog = QDialog(self)
        dialog.setWindowTitle("Mutate Task")
        dialog.setMinimumWidth(480)

        layout = QVBoxLayout(dialog)
        layout.setSpacing(10)

        prompt_label = QLabel(
            f"This task has been reviewed {review_count} times.\n"
            "Would you like to mutate the task?"
        )
        prompt_label.setWordWrap(True)
        layout.addWidget(prompt_label)

        hint_label = QLabel("Optional mutation hint:")
        layout.addWidget(hint_label)

        hint_input = QLineEdit()
        hint_input.setObjectName("mutationHintInput")
        hint_input.setPlaceholderText(
            "e.g., use a right-skewed tree, test duplicate keys, different base rate..."
        )
        layout.addWidget(hint_input)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        keep_button = QPushButton("Keep Original")
        mutate_button = QPushButton("Mutate")
        keep_button.setDefault(True)
        keep_button.clicked.connect(dialog.reject)
        mutate_button.clicked.connect(dialog.accept)
        buttons.addWidget(keep_button)
        buttons.addWidget(mutate_button)
        layout.addLayout(buttons)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            cleaned = hint_input.text().strip()
            return True, (cleaned or None)
        return False, None

    def _start_mutation_request(
        self, due_task: DueTask, *, mutation_hint: str | None = None
    ) -> None:
        assert self._mutator_fn is not None
        request_id = self._active_mutation_request_id
        self._is_mutating = True

        # Defer unmutated prompt body while loading so the user isn't spoiled.
        self.task_title_label.setText("Loading mutated task...")
        self.prompt_view.setPlainText("Mutating task...")
        self.variant_badge_label.setText("Mutating...")
        self.variant_badge_label.setStyleSheet("color: #ffb74d;")
        self.use_original_button.setVisible(True)
        self.use_original_button.setEnabled(True)

        self._sync_controls()
        self._show_status("Mutating task...", is_error=False)

        worker = _MutationWorker(
            request_id=request_id,
            base_task=_due_task_to_base_spec(due_task),
            mutator_fn=self._mutator_fn,
            mutation_hint=mutation_hint,
        )
        worker.signals.finished.connect(self._on_mutation_finished)
        self._thread_pool.start(worker)

    def _on_mutation_finished(
        self, request_id: int, result: MutatedTask | None
    ) -> None:
        if request_id != self._active_mutation_request_id:
            return
        due_task = self.current_due_task
        if due_task is None or self._state != ReviewState.READY:
            return

        if result is not None:
            self._show_mutated_task(due_task, result)
        else:
            self._show_original_task(due_task)

    def _set_plain_prompt(self, text: str) -> None:
        self.prompt_view.setPlainText(text)
        cursor = self.prompt_view.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.setCharFormat(QTextCharFormat())
        cursor.clearSelection()
        self.prompt_view.setCurrentCharFormat(QTextCharFormat())
        self.prompt_view.setTextCursor(cursor)

    def _set_prompt_preview(
        self, prompt: str, *, notice: str = _START_TIMER_NOTICE
    ) -> None:
        preview = preview_prompt(prompt, notice=notice)
        self._set_plain_prompt(preview)
        notice_idx = preview.rfind(notice)
        if notice_idx < 0:
            return
        cursor = self.prompt_view.textCursor()
        cursor.setPosition(notice_idx)
        cursor.setPosition(
            notice_idx + len(notice), QTextCursor.MoveMode.KeepAnchor
        )
        fmt = QTextCharFormat()
        fmt.setForeground(QColor("#ff6e6e"))
        fmt.setBackground(QColor("#4a1c1c"))
        fmt.setFontWeight(QFont.Weight.Bold)
        cursor.setCharFormat(fmt)
        cursor.clearSelection()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.prompt_view.setCurrentCharFormat(QTextCharFormat())
        self.prompt_view.setTextCursor(cursor)

    def _show_mutated_task(self, due_task: DueTask, mutated: MutatedTask) -> None:
        self._is_mutating = False
        if self._review_service is not None and due_task.task.task_code:
            try:
                self._review_service.record_mutated_task(
                    task_code=due_task.task.task_code,
                    title=mutated.title,
                    prompt=mutated.prompt,
                    mutation_axis=mutated.mutation_axis,
                    model_name=DEFAULT_MODEL,
                    created_at=self._now_provider(),
                )
            except Exception as exc:
                logger.warning(
                    "Failed to persist mutated variant for %s: %s",
                    due_task.task.task_code,
                    exc,
                )
        self._full_prompt = mutated.prompt
        self.task_title_label.setText(mutated.title)
        self._set_prompt_preview(self._full_prompt)
        # Always lock success criteria to the SQLite base task.
        self.criteria_view.setPlainText(due_task.task.success_criteria)
        self.variant_badge_label.setText(f"Mutated · {mutated.mutation_axis}")
        self.variant_badge_label.setStyleSheet("color: #4dd0e1;")
        self.use_original_button.setVisible(False)
        self._sync_controls()
        self._show_status("Ready. Start the timer when you begin recall.", is_error=False)

    def _show_original_task(self, due_task: DueTask) -> None:
        self._is_mutating = False
        self._full_prompt = due_task.task.prompt
        self.task_title_label.setText(due_task.task.title)
        self._set_prompt_preview(self._full_prompt)
        self.criteria_view.setPlainText(due_task.task.success_criteria)
        self.variant_badge_label.setText("Original")
        self.variant_badge_label.setStyleSheet("color: #b0bec5;")
        self.use_original_button.setVisible(False)
        self._sync_controls()
        self._show_status("Ready. Start the timer when you begin recall.", is_error=False)

    def _on_copy_prompt(self) -> None:
        if not self._full_prompt:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._full_prompt)
            self._show_status("Prompt copied to clipboard.", is_error=False)

    def _on_use_original(self) -> None:
        self._active_mutation_request_id += 1
        due_task = self.current_due_task
        if due_task is None or self._state != ReviewState.READY:
            return
        self._show_original_task(due_task)

    def _sync_controls(self) -> None:
        state = self._state
        self.refresh_button.setEnabled(
            self._review_service is not None
            and state in (ReviewState.EMPTY, ReviewState.READY, ReviewState.COMPLETED)
        )
        self.start_button.setEnabled(
            (state == ReviewState.READY and not self._is_mutating)
            or (state == ReviewState.IN_PROGRESS and self._restored_paused)
        )
        self.use_original_button.setEnabled(
            state == ReviewState.READY and self._is_mutating
        )
        self.copy_prompt_button.setEnabled(
            bool(self._full_prompt) and not self._is_mutating
        )
        self.pause_resume_button.setEnabled(
            state == ReviewState.IN_PROGRESS and not self._restored_paused
        )
        self.finish_button.setEnabled(state == ReviewState.IN_PROGRESS)

        can_grade = state == ReviewState.GRADING and not self._is_submitting
        for rating, button in self.rating_buttons.items():
            if rating == ReviewRating.EASY and self._hint_count >= 1:
                button.setEnabled(False)
            else:
                button.setEnabled(can_grade)
        notes_enabled = (
            state in (ReviewState.READY, ReviewState.IN_PROGRESS, ReviewState.GRADING, ReviewState.COMPLETED)
            and not self._is_mutating
            and not self._is_submitting
        )
        self.feedback_input.setEnabled(notes_enabled)
        self.format_math_button.setEnabled(notes_enabled)
        self.save_notes_button.setEnabled(notes_enabled)
        can_hint = (
            bool(self._available_hints)
            and self._hint_count < len(self._available_hints)
            and self._hint_count < 2
            and state in (ReviewState.READY, ReviewState.IN_PROGRESS, ReviewState.GRADING)
            and not self._is_submitting
        )
        self.show_hint_button.setEnabled(can_hint)
        self.skip_task_button.setEnabled(
            state in (ReviewState.READY, ReviewState.IN_PROGRESS, ReviewState.GRADING)
            and not self._is_submitting
        )
        self.next_task_button.setEnabled(state == ReviewState.COMPLETED)

    def _show_status(self, message: str, *, is_error: bool) -> None:
        self.status_label.setText(message)
        color = "#ef5350" if is_error else "#81c784"
        self.status_label.setStyleSheet(f"color: {color}; font-weight: 500; font-size: 13px;")

    # ------------------------------------------------------------------ Actions

    def _on_start_timer(self) -> None:
        if self.current_due_task is None:
            return
        if self._state == ReviewState.IN_PROGRESS and self._restored_paused:
            self._restored_paused = False
            self._is_paused = False
            self._set_plain_prompt(self._full_prompt)
            self.start_button.setText("Start Timer")
            self.pause_resume_button.setText("Pause")
            self._clear_timer_state()
            self._timer.start()
            self._sync_controls()
            self._show_status("Timer resumed.", is_error=False)
            return
        if self._state != ReviewState.READY:
            return
        self._state = ReviewState.IN_PROGRESS
        self._is_paused = False
        self._restored_paused = False
        self._set_plain_prompt(self._full_prompt)
        self.start_button.setText("Start Timer")
        self.pause_resume_button.setText("Pause")
        self._timer.start()
        self._sync_controls()
        self._show_status("Recall in progress.", is_error=False)

    def save_paused_timer_state(self) -> None:
        """Persist the active in-progress timer as paused so it can resume on reopen."""
        if self._timer_state_path is None:
            return
        due_task = self.current_due_task
        if self._state == ReviewState.IN_PROGRESS and due_task is not None:
            self._timer.stop()
            self._is_paused = True
            payload = {
                "task_id": due_task.task.id,
                "remaining_seconds": max(0, int(self._remaining_seconds)),
                "elapsed_seconds": max(0, int(self._elapsed_seconds)),
            }
            try:
                self._timer_state_path.parent.mkdir(parents=True, exist_ok=True)
                self._timer_state_path.write_text(
                    json.dumps(payload), encoding="utf-8"
                )
            except OSError as exc:
                logger.warning("Could not persist paused timer state: %s", exc)
        else:
            self._clear_timer_state()

    def _load_timer_state(self) -> dict[str, int] | None:
        if self._timer_state_path is None or not self._timer_state_path.is_file():
            return None
        try:
            data = json.loads(self._timer_state_path.read_text(encoding="utf-8"))
            task_id = int(data["task_id"])
            remaining = max(0, int(data["remaining_seconds"]))
            elapsed = max(0, int(data["elapsed_seconds"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return {
            "task_id": task_id,
            "remaining_seconds": remaining,
            "elapsed_seconds": elapsed,
        }

    def _clear_timer_state(self) -> None:
        if self._timer_state_path is None:
            return
        try:
            self._timer_state_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not clear paused timer state: %s", exc)

    def _on_toggle_pause(self) -> None:
        if self._state != ReviewState.IN_PROGRESS:
            return
        if self._is_paused:
            self._is_paused = False
            self._set_plain_prompt(self._full_prompt)
            self.pause_resume_button.setText("Pause")
            self._timer.start()
            self._show_status("Timer resumed.", is_error=False)
        else:
            self._is_paused = True
            self._timer.stop()
            self._set_prompt_preview(self._full_prompt, notice=_RESUME_TIMER_NOTICE)
            self.pause_resume_button.setText("Resume")
            self._show_status("Timer paused.", is_error=False)

    def _on_timer_tick(self) -> None:
        if self._state != ReviewState.IN_PROGRESS or self._is_paused:
            return

        self._elapsed_seconds += 1
        if self._remaining_seconds > 0:
            self._remaining_seconds -= 1
            self.timer_label.setText(format_countdown(self._remaining_seconds))

        # Never auto-submit when countdown hits 0; wait for the user to finish.
        if self._remaining_seconds == 0:
            self._show_status(
                "Target time reached. Click Finish Early when ready to grade.",
                is_error=False,
            )

    def _on_show_hint(self) -> None:
        if (
            not self._available_hints
            or self._hint_count >= 2
            or self._state not in (ReviewState.READY, ReviewState.IN_PROGRESS, ReviewState.GRADING)
            or self._is_submitting
        ):
            return

        self._hint_count += 1
        revealed = self._available_hints[: self._hint_count]
        self.hints_label.setText(
            "\n".join(f"{idx}. {text}" for idx, text in enumerate(revealed, start=1))
        )
        self.hints_label.setVisible(True)

        if self._hint_count == 1:
            if len(self._available_hints) >= 2:
                self.show_hint_button.setText("More Hint")
            else:
                self.show_hint_button.setVisible(False)
            self._sync_controls()
            return

        # 2nd hint click: hide button and automatically rate the card as Hard.
        self.show_hint_button.setVisible(False)
        if self._state != ReviewState.GRADING:
            self._timer.stop()
            self._is_paused = False
            self._state = ReviewState.GRADING
            self.criteria_heading.setVisible(True)
            self.criteria_view.setVisible(True)
        self._sync_controls()
        self._on_submit_rating(ReviewRating.HARD)

    def _on_finish_early(self) -> None:
        if self._state != ReviewState.IN_PROGRESS:
            return
        self._timer.stop()
        self._is_paused = False
        self._state = ReviewState.GRADING
        self.criteria_heading.setVisible(True)
        self.criteria_view.setVisible(True)
        self._sync_controls()
        self._show_status(
            "Compare with success criteria and select an FSRS rating.", is_error=False
        )

    def _on_submit_rating(self, rating: ReviewRating) -> None:
        if (
            self._state != ReviewState.GRADING
            or self._is_submitting
            or self._review_service is None
        ):
            return
        due_task = self.current_due_task
        if due_task is None:
            return

        self._is_submitting = True
        self._sync_controls()

        feedback_text = _normalize_notes(self.feedback_input.text()) or None
        reviewed_at = self._now_provider()

        try:
            result = self._review_service.record_review(
                due_task.task.id,
                rating,
                duration_seconds=self._elapsed_seconds,
                reviewed_at=reviewed_at,
                feedback=feedback_text,
            )
        except (RepositoryError, ReviewServiceError, LookupError, ValueError) as exc:
            self._is_submitting = False
            self._sync_controls()
            self._show_status(f"Could not save review: {exc}", is_error=True)
            return
        except Exception:
            self._is_submitting = False
            self._sync_controls()
            self._show_status(
                "An unexpected error occurred while saving the review.", is_error=True
            )
            return

        self._is_submitting = False
        self._restored_paused = False
        self._clear_timer_state()
        self._state = ReviewState.COMPLETED
        self._saved_notes = feedback_text or ""
        next_due_str = format_local_datetime(result.card.due_at)
        self.next_review_label.setText(f"Next review: {next_due_str}")
        self._sync_controls()
        self._show_status(
            f"Saved {rating.name.title()} rating ({self._elapsed_seconds}s elapsed).",
            is_error=False,
        )
        self.review_completed.emit()

    def _on_skip_task(self) -> None:
        if (
            self._state not in (ReviewState.READY, ReviewState.IN_PROGRESS, ReviewState.GRADING)
            or self._is_submitting
        ):
            return
        self._timer.stop()
        self._is_paused = False
        self._restored_paused = False
        self._clear_timer_state()
        self._current_index += 1
        next_task = self.current_due_task
        if next_task is not None:
            self._enter_ready_state(next_task)
        else:
            self.refresh()

    def _on_format_math(self) -> None:
        current = self.feedback_input.toPlainText()
        formatted = format_math_symbols(current)
        if formatted != current:
            self.feedback_input.setPlainText(formatted)

    def _on_save_notes(self) -> None:
        due_task = self.current_due_task
        if due_task is None or self._is_submitting:
            return
        text = _normalize_notes(self.feedback_input.toPlainText())
        if self._state == ReviewState.COMPLETED and self._review_service is not None:
            try:
                self._review_service.save_task_notes(due_task.task.id, text or None)
            except (RepositoryError, ReviewServiceError, LookupError, ValueError) as exc:
                self._show_status(f"Could not save notes: {exc}", is_error=True)
                return
        self._saved_notes = text
        self._show_status("Notes saved.", is_error=False)

    def _on_next_task(self) -> None:
        if self._state != ReviewState.COMPLETED:
            return
        if _normalize_notes(self.feedback_input.toPlainText()) != _normalize_notes(
            self._saved_notes
        ):
            QMessageBox.warning(
                self,
                "Unsaved Notes",
                "Please save the notes first.",
            )
            return
        self._current_index += 1
        next_task = self.current_due_task
        if next_task is not None:
            self._enter_ready_state(next_task)
        else:
            self.refresh()
