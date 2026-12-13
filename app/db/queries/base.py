"""Base class for all query modules (ARCHITECT §4.3)."""

from typing import Any


class BaseQueries:
    """Base class for all query modules providing common functionality."""

    def _increment_metric(self, metric: Any, **labels: Any) -> None:
        """Increment a Prometheus metric with labels."""
        if hasattr(metric, "labels"):
            metric.labels(**labels).inc()
        else:
            metric.inc()
