import pytest

from loglens.report import MetricChange


@pytest.mark.parametrize(
    ("baseline", "current", "limit", "exceeded"),
    [
        (0.3, 0.4, 0.1, False),
        (0.3, 0.40001, 0.1, True),
        (10, 15, 5.01, False),
        (10, 15, 5, False),
        (10, 15, 4.99, True),
        (10, 10, 0, False),
        (10, 11, 0, True),
        (None, 15, 0, False),
        (10, None, 0, False),
    ],
)
def test_increase_exceeds(baseline, current, limit, exceeded):
    assert MetricChange(baseline, current).increase_exceeds(limit) is exceeded
