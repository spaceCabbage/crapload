"""Thread-safe Prometheus metrics registry, exposition renderer, and ASGI middleware."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from crapload.http.exceptions import HTTPException
from crapload.http.request import Request
from crapload.http.response import Response

if TYPE_CHECKING:
    from crapload.http.middleware import CallNext

DEFAULT_HISTOGRAM_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

_DEFAULT_SKIP_PATHS = frozenset(
    {"/api/ping", "/api/ping/", "/api/health", "/api/health/", "/metrics", "/metrics/"}
)

type LabelKey = tuple[tuple[str, str], ...]


def _escape_label_value(value: Any) -> str:
    text = str(value)
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _escape_help_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n")


def _format_number(value: float | int) -> str:
    if isinstance(value, int):
        return str(value)
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.6g}"


def _format_labels(pairs: LabelKey, *, extra: tuple[tuple[str, str], ...] = ()) -> str:
    all_pairs = pairs + extra
    if not all_pairs:
        return ""
    encoded = ",".join(f'{k}="{_escape_label_value(v)}"' for k, v in all_pairs)
    return f"{{{encoded}}}"


@dataclass(slots=True)
class _HistogramBucketSeries:
    bucket_counts: list[int]
    count: int = 0
    total_sum: float = 0.0


@dataclass(slots=True)
class _MetricFamily:
    name: str
    metric_type: str  # "counter" | "gauge" | "histogram"
    help_text: str
    label_names: tuple[str, ...]
    buckets: tuple[float, ...] = ()
    samples: dict[LabelKey, float] = field(default_factory=dict)
    hist_samples: dict[LabelKey, _HistogramBucketSeries] = field(default_factory=dict)


class MetricsRegistry:
    """Thread-safe Prometheus metrics registry supporting counters, gauges, and histograms."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._families: dict[str, _MetricFamily] = {}
        self._register_builtin_metrics()

    def _register_builtin_metrics(self) -> None:
        self.register_counter(
            "http_requests_total",
            "Total number of HTTP requests processed.",
            label_names=("method", "path", "status"),
        )
        self.register_histogram(
            "http_request_duration_seconds",
            "HTTP request latency in seconds.",
            label_names=("method", "path"),
            buckets=DEFAULT_HISTOGRAM_BUCKETS,
        )
        self.register_gauge(
            "ws_active_connections",
            "Current number of active WebSocket connections.",
        )
        self.register_gauge(
            "liveview_active_actors",
            "Current number of active LiveView actors.",
        )
        self.register_gauge(
            "jobs_queue_depth",
            "Current number of pending background jobs.",
        )
        self.register_counter(
            "errors_total",
            "Total number of server and unhandled application errors.",
            label_names=("type", "path"),
        )
        # Initialize core zero-valued gauges so they appear immediately in /metrics.
        self.set_gauge("ws_active_connections", 0)
        self.set_gauge("liveview_active_actors", 0)
        self.set_gauge("jobs_queue_depth", 0)

    def _normalize_labels(
        self,
        family: _MetricFamily,
        labels: Mapping[str, Any] | None,
    ) -> LabelKey:
        if not labels:
            if family.label_names and family.metric_type != "gauge":
                return tuple((name, "") for name in family.label_names)
            return ()
        ordered: list[tuple[str, str]] = []
        seen: set[str] = set()
        for name in family.label_names:
            ordered.append((name, str(labels.get(name, ""))))
            seen.add(name)
        for key in sorted(labels):
            if key not in seen:
                ordered.append((str(key), str(labels[key])))
        return tuple(ordered)

    def register_counter(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
    ) -> None:
        """Register a counter metric family."""
        with self._lock:
            if name not in self._families:
                self._families[name] = _MetricFamily(
                    name=name,
                    metric_type="counter",
                    help_text=help_text,
                    label_names=tuple(label_names),
                )

    def register_gauge(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
    ) -> None:
        """Register a gauge metric family."""
        with self._lock:
            if name not in self._families:
                self._families[name] = _MetricFamily(
                    name=name,
                    metric_type="gauge",
                    help_text=help_text,
                    label_names=tuple(label_names),
                )

    def register_histogram(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_HISTOGRAM_BUCKETS,
    ) -> None:
        """Register a histogram metric family with sorted finite upper bounds."""
        sorted_buckets = tuple(sorted(float(b) for b in buckets))
        with self._lock:
            if name not in self._families:
                self._families[name] = _MetricFamily(
                    name=name,
                    metric_type="histogram",
                    help_text=help_text,
                    label_names=tuple(label_names),
                    buckets=sorted_buckets,
                )

    def inc_counter(
        self,
        name: str,
        value: float = 1.0,
        labels: Mapping[str, Any] | None = None,
    ) -> None:
        """Increment a counter by ``value`` (must be >= 0)."""
        if value < 0:
            raise ValueError("Counter increment must be >= 0")
        with self._lock:
            family = self._families.get(name)
            if family is None:
                family = _MetricFamily(
                    name=name,
                    metric_type="counter",
                    help_text=f"Counter {name}",
                    label_names=tuple(sorted(labels)) if labels else (),
                )
                self._families[name] = family
            elif family.metric_type != "counter":
                raise TypeError(f"Metric {name!r} is {family.metric_type}, not counter")
            key = self._normalize_labels(family, labels)
            family.samples[key] = family.samples.get(key, 0.0) + float(value)

    def set_gauge(
        self,
        name: str,
        value: float,
        labels: Mapping[str, Any] | None = None,
    ) -> None:
        """Set a gauge to ``value``."""
        with self._lock:
            family = self._families.get(name)
            if family is None:
                family = _MetricFamily(
                    name=name,
                    metric_type="gauge",
                    help_text=f"Gauge {name}",
                    label_names=tuple(sorted(labels)) if labels else (),
                )
                self._families[name] = family
            elif family.metric_type != "gauge":
                raise TypeError(f"Metric {name!r} is {family.metric_type}, not gauge")
            key = self._normalize_labels(family, labels)
            family.samples[key] = float(value)

    def inc_gauge(
        self,
        name: str,
        value: float = 1.0,
        labels: Mapping[str, Any] | None = None,
    ) -> None:
        """Increment a gauge by ``value``."""
        with self._lock:
            family = self._families.get(name)
            if family is None:
                family = _MetricFamily(
                    name=name,
                    metric_type="gauge",
                    help_text=f"Gauge {name}",
                    label_names=tuple(sorted(labels)) if labels else (),
                )
                self._families[name] = family
            elif family.metric_type != "gauge":
                raise TypeError(f"Metric {name!r} is {family.metric_type}, not gauge")
            key = self._normalize_labels(family, labels)
            family.samples[key] = family.samples.get(key, 0.0) + float(value)

    def dec_gauge(
        self,
        name: str,
        value: float = 1.0,
        labels: Mapping[str, Any] | None = None,
    ) -> None:
        """Decrement a gauge by ``value``."""
        self.inc_gauge(name, -float(value), labels=labels)

    def observe_histogram(
        self,
        name: str,
        value: float,
        labels: Mapping[str, Any] | None = None,
    ) -> None:
        """Record an observation in a histogram."""
        numeric = float(value)
        with self._lock:
            family = self._families.get(name)
            if family is None:
                family = _MetricFamily(
                    name=name,
                    metric_type="histogram",
                    help_text=f"Histogram {name}",
                    label_names=tuple(sorted(labels)) if labels else (),
                    buckets=DEFAULT_HISTOGRAM_BUCKETS,
                )
                self._families[name] = family
            elif family.metric_type != "histogram":
                raise TypeError(f"Metric {name!r} is {family.metric_type}, not histogram")

            key = self._normalize_labels(family, labels)
            series = family.hist_samples.get(key)
            if series is None:
                series = _HistogramBucketSeries(bucket_counts=[0] * len(family.buckets))
                family.hist_samples[key] = series

            for idx, upper in enumerate(family.buckets):
                if numeric <= upper:
                    series.bucket_counts[idx] += 1
            series.count += 1
            series.total_sum += numeric

    def record_http_request(
        self,
        method: str,
        path: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        """Record request counter, latency histogram, and 5xx error counter."""
        upper_method = method.upper()
        self.inc_counter(
            "http_requests_total",
            1.0,
            labels={"method": upper_method, "path": path, "status": str(status_code)},
        )
        self.observe_histogram(
            "http_request_duration_seconds",
            duration_seconds,
            labels={"method": upper_method, "path": path},
        )
        if status_code >= 500:
            self.inc_counter(
                "errors_total",
                1.0,
                labels={"type": f"http_{status_code}", "path": path},
            )

    def reset(self) -> None:
        """Reset all recorded samples while preserving registered metric families."""
        with self._lock:
            for family in self._families.values():
                family.samples.clear()
                family.hist_samples.clear()
            for gauge_name in (
                "ws_active_connections",
                "liveview_active_actors",
                "jobs_queue_depth",
            ):
                if gauge_name in self._families:
                    self._families[gauge_name].samples[()] = 0.0

    def render_prometheus(self) -> str:
        """Render all metrics in Prometheus text exposition format v0.0.4."""
        lines: list[str] = []
        with self._lock:
            for family in self._families.values():
                lines.append(f"# HELP {family.name} {_escape_help_text(family.help_text)}")
                lines.append(f"# TYPE {family.name} {family.metric_type}")

                if family.metric_type in {"counter", "gauge"}:
                    for key in sorted(family.samples):
                        val = family.samples[key]
                        lines.append(f"{family.name}{_format_labels(key)} {_format_number(val)}")
                elif family.metric_type == "histogram":
                    for key in sorted(family.hist_samples):
                        series = family.hist_samples[key]
                        for upper, count in zip(family.buckets, series.bucket_counts, strict=True):
                            le_str = f"{upper:g}"
                            lbl = _format_labels(key, extra=(("le", le_str),))
                            lines.append(f"{family.name}_bucket{lbl} {count}")
                        inf_lbl = _format_labels(key, extra=(("le", "+Inf"),))
                        lines.append(f"{family.name}_bucket{inf_lbl} {series.count}")
                        base_lbl = _format_labels(key)
                        lines.append(
                            f"{family.name}_sum{base_lbl} {_format_number(series.total_sum)}"
                        )
                        lines.append(f"{family.name}_count{base_lbl} {series.count}")

        return "\n".join(lines) + "\n"


default_registry = MetricsRegistry()


def render_prometheus(registry: MetricsRegistry | None = None) -> str:
    """Render Prometheus v0.0.4 exposition text for ``registry`` (or ``default_registry``)."""
    target = registry or default_registry
    return target.render_prometheus()


class MetricsMiddleware:
    """ASGI middleware recording HTTP request counts, latencies, and error totals."""

    def __init__(
        self,
        registry: MetricsRegistry | None = None,
        *,
        skip_paths: Iterable[str] = _DEFAULT_SKIP_PATHS,
    ) -> None:
        self.registry = registry
        self.skip_paths = frozenset(skip_paths)

    def _resolve_registry(self, request: Request) -> MetricsRegistry:
        if self.registry is not None:
            return self.registry
        if request.app is not None and hasattr(request.app, "metrics"):
            return request.app.metrics
        return default_registry

    async def __call__(self, request: Request, call_next: CallNext) -> Response:
        if request.path in self.skip_paths:
            return await call_next(request)

        registry = self._resolve_registry(request)
        start = time.perf_counter()
        status_code = 500
        error_recorded = False
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        except HTTPException as exc:
            status_code = exc.status_code
            raise
        except Exception as exc:
            status_code = 500
            error_recorded = True
            route_label = str(request.state.get("route_pattern") or request.path)
            registry.inc_counter(
                "errors_total",
                1.0,
                labels={"type": type(exc).__name__, "path": route_label},
            )
            raise
        finally:
            duration = max(0.0, time.perf_counter() - start)
            route_label = str(request.state.get("route_pattern") or request.path)
            registry.inc_counter(
                "http_requests_total",
                1.0,
                labels={"method": request.method, "path": route_label, "status": str(status_code)},
            )
            registry.observe_histogram(
                "http_request_duration_seconds",
                duration,
                labels={"method": request.method, "path": route_label},
            )
            if status_code >= 500 and not error_recorded:
                registry.inc_counter(
                    "errors_total",
                    1.0,
                    labels={"type": f"http_{status_code}", "path": route_label},
                )


__all__ = [
    "DEFAULT_HISTOGRAM_BUCKETS",
    "MetricsMiddleware",
    "MetricsRegistry",
    "default_registry",
    "render_prometheus",
]
