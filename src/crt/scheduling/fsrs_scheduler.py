"""Adapter around the public Python `fsrs` package.

This module owns FSRS card creation, serialization/deserialization, and review
calculations. It must not import `sqlite3` or `PySide6`.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from fsrs import Card, Rating, Scheduler

from crt.models import CardState, ReviewRating, ensure_utc, utc_now

# Day-scale defaults suited for 10-15 minute cold-recall tasks (no intraday minute steps).
DEFAULT_LEARNING_STEPS: tuple[timedelta, ...] = ()
DEFAULT_RELEARNING_STEPS: tuple[timedelta, ...] = ()
DEFAULT_MIN_INTERVAL_DAYS: dict[ReviewRating, int] = {
    ReviewRating.AGAIN: 1,
    ReviewRating.HARD: 3,
    ReviewRating.GOOD: 4,
    ReviewRating.EASY: 6,
}


class SchedulingError(Exception):
    """Base error raised by the FSRS scheduling adapter."""


class SchedulingValidationError(SchedulingError, ValueError):
    """Raised when rating, duration, or timestamp inputs are invalid."""


class CardSerializationError(SchedulingError, ValueError):
    """Raised when an FSRS card cannot be serialized or deserialized."""


_RATING_MAP: dict[ReviewRating, Rating] = {
    ReviewRating.AGAIN: Rating.Again,
    ReviewRating.HARD: Rating.Hard,
    ReviewRating.GOOD: Rating.Good,
    ReviewRating.EASY: Rating.Easy,
}


def coerce_review_rating(rating: ReviewRating | int) -> ReviewRating:
    """Validate and normalize a review rating into `ReviewRating` (1..4)."""
    if isinstance(rating, bool) or not isinstance(rating, int):
        raise SchedulingValidationError(
            f"Rating must be one of Again (1), Hard (2), Good (3), Easy (4); got {rating!r}."
        )
    try:
        return ReviewRating(int(rating))
    except ValueError as exc:
        raise SchedulingValidationError(
            f"Rating must be between 1 (Again) and 4 (Easy); got {rating!r}."
        ) from exc


def validate_duration_seconds(duration_seconds: int | None) -> int | None:
    """Validate optional review duration in seconds (`>= 0`, rejecting booleans)."""
    if duration_seconds is None:
        return None
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int):
        raise SchedulingValidationError(
            f"duration_seconds must be a non-negative integer; got {duration_seconds!r}."
        )
    if duration_seconds < 0:
        raise SchedulingValidationError(
            f"duration_seconds must be >= 0; got {duration_seconds}."
        )
    return duration_seconds


class FSRSScheduler:
    """Stateless adapter around `fsrs.Scheduler` and `fsrs.Card`.

    Fuzzing defaults to `False` so scheduling intervals are deterministic and repeatable
    for a personal corpus of substantial cold-recall tasks; pass `enable_fuzzing=True`
    or a custom `fsrs.Scheduler` instance to override.
    """

    def __init__(
        self,
        scheduler: Scheduler | None = None,
        *,
        enable_fuzzing: bool = False,
        min_interval_days: dict[ReviewRating, int] | None = None,
    ) -> None:
        if scheduler is not None and not isinstance(scheduler, Scheduler):
            raise SchedulingValidationError("scheduler must be an fsrs.Scheduler instance.")
        if not isinstance(enable_fuzzing, bool):
            raise SchedulingValidationError("enable_fuzzing must be a boolean.")
        self._scheduler = (
            scheduler
            if scheduler is not None
            else Scheduler(
                enable_fuzzing=enable_fuzzing,
                learning_steps=DEFAULT_LEARNING_STEPS,
                relearning_steps=DEFAULT_RELEARNING_STEPS,
            )
        )
        self._min_interval_days = (
            dict(min_interval_days)
            if min_interval_days is not None
            else dict(DEFAULT_MIN_INTERVAL_DAYS)
        )

    @property
    def fsrs_scheduler(self) -> Scheduler:
        """Expose the underlying `fsrs.Scheduler` instance."""
        return self._scheduler

    @staticmethod
    def serialize_card(card: Card) -> str:
        """Serialize an `fsrs.Card` to JSON using the library's public `to_json()` API."""
        if not isinstance(card, Card):
            raise CardSerializationError(
                f"Expected fsrs.Card instance, got {type(card).__name__}."
            )
        if card.due is None:
            raise CardSerializationError("FSRS card due timestamp must not be None.")
        ensure_utc(card.due)
        if card.last_review is not None:
            ensure_utc(card.last_review)
        return card.to_json()

    @staticmethod
    def deserialize_card(fsrs_data: str) -> Card:
        """Deserialize a JSON string into an `fsrs.Card` via `Card.from_json()`."""
        if not isinstance(fsrs_data, str) or not fsrs_data.strip():
            raise CardSerializationError("Serialized FSRS card data must be a non-empty JSON string.")
        try:
            parsed = json.loads(fsrs_data)
        except json.JSONDecodeError as exc:
            raise CardSerializationError(f"Invalid FSRS card JSON: {exc}") from exc

        if not isinstance(parsed, dict):
            raise CardSerializationError("Serialized FSRS card JSON must be a JSON object.")

        try:
            card = Card.from_json(fsrs_data)
        except (ValueError, TypeError, KeyError) as exc:
            raise CardSerializationError(f"Malformed FSRS card payload: {exc}") from exc

        if card.due is None:
            raise CardSerializationError("Deserialized FSRS card is missing a due timestamp.")
        card.due = ensure_utc(card.due)
        if card.last_review is not None:
            card.last_review = ensure_utc(card.last_review)
        return card

    def create_initial_card(
        self,
        *,
        card_id: int | None = None,
        created_at: datetime | None = None,
    ) -> CardState:
        """Create an initial FSRS card immediately eligible for its first review."""
        if card_id is not None and (isinstance(card_id, bool) or not isinstance(card_id, int) or card_id <= 0):
            raise SchedulingValidationError(
                f"card_id must be a positive integer when provided; got {card_id!r}."
            )
        try:
            due_utc = utc_now() if created_at is None else ensure_utc(created_at)
        except (TypeError, ValueError) as exc:
            raise SchedulingValidationError(str(exc)) from exc

        card = Card(card_id=card_id, due=due_utc)
        due_at = ensure_utc(card.due)
        last_reviewed_at = ensure_utc(card.last_review) if card.last_review is not None else None
        return CardState(
            fsrs_data=self.serialize_card(card),
            due_at=due_at,
            last_reviewed_at=last_reviewed_at,
        )

    def schedule_review(
        self,
        fsrs_data: str,
        rating: ReviewRating | int,
        *,
        reviewed_at: datetime | None = None,
        duration_seconds: int | None = None,
    ) -> CardState:
        """Apply one FSRS review rating to a serialized card and return updated `CardState`."""
        card = self.deserialize_card(fsrs_data)
        domain_rating = coerce_review_rating(rating)
        clean_duration = validate_duration_seconds(duration_seconds)

        try:
            reviewed_utc = utc_now() if reviewed_at is None else ensure_utc(reviewed_at)
        except (TypeError, ValueError) as exc:
            raise SchedulingValidationError(str(exc)) from exc

        # fsrs.Scheduler.review_card documents review_duration in milliseconds.
        duration_ms = clean_duration * 1000 if clean_duration is not None else None
        fsrs_rating = _RATING_MAP[domain_rating]

        updated_card, _ = self._scheduler.review_card(
            card,
            fsrs_rating,
            review_datetime=reviewed_utc,
            review_duration=duration_ms,
        )
        updated_card.due = ensure_utc(updated_card.due)
        min_days = self._min_interval_days.get(domain_rating)
        if min_days is not None:
            floor_due = reviewed_utc + timedelta(days=min_days)
            if updated_card.due < floor_due:
                updated_card.due = floor_due
        last_reviewed_at = (
            ensure_utc(updated_card.last_review)
            if updated_card.last_review is not None
            else reviewed_utc
        )
        updated_card.last_review = last_reviewed_at

        return CardState(
            fsrs_data=self.serialize_card(updated_card),
            due_at=updated_card.due,
            last_reviewed_at=last_reviewed_at,
        )
