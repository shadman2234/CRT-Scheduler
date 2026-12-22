"""Dashboard and weekly analytics package."""

from crt.analytics.weekly import (
    AnalyticsService,
    compute_dashboard_summary,
    compute_weekly_analytics,
)

__all__ = [
    "AnalyticsService",
    "compute_dashboard_summary",
    "compute_weekly_analytics",
]
