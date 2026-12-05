"""Shared fixtures for the telemetry suite.

Every test gets its own `Telemetry` with in-memory span and metric capture, scoped by
`use_telemetry` so nothing leaks between tests. The OTel SDK ignores a second
`set_tracer_provider` call in a process, so a suite that installed globally would silently
share one provider across every test and the first test's spans would appear in the last
test's assertions.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from pfs_telemetry.deidentify import DeidentConfig
from pfs_telemetry.otel import Telemetry, in_memory_telemetry, use_telemetry


@pytest.fixture
def telemetry() -> Iterator[Telemetry]:
    instance = in_memory_telemetry("pfs-telemetry-tests")
    with use_telemetry(instance):
        yield instance
    instance.shutdown()


@pytest.fixture
def deident() -> DeidentConfig:
    return DeidentConfig(salt="test-salt-that-is-long-enough")


Points = dict[str, list[tuple[float, dict[str, object]]]]


def collect(instance: Telemetry) -> Points:
    """Every metric point recorded so far, keyed by metric name.

    Collected **once** per call and returned whole, because reading the in-memory reader is a
    collection cycle: a synchronous gauge reports its value for the interval since the last
    collection, so a helper that re-collects per metric would find the gauge empty on the second
    lookup. Take one snapshot, then assert against it.
    """
    assert instance.metric_reader is not None
    data = instance.metric_reader.get_metrics_data()
    points: Points = {}
    for resource_metric in data.resource_metrics if data else []:
        for scope_metric in resource_metric.scope_metrics:
            for metric in scope_metric.metrics:
                bucket = points.setdefault(metric.name, [])
                for point in metric.data.data_points:
                    value = getattr(point, "value", None)
                    if value is None:
                        value = getattr(point, "sum", 0.0)
                    bucket.append((float(value), dict(point.attributes or {})))
    return points
