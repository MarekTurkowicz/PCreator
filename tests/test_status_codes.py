"""HTTP status code counts by request path."""

import pytest

duckdb = pytest.importorskip("duckdb")

from loglens.database import (  # noqa: E402
    count_status_codes_by_endpoint,
    create_schema,
    insert_events,
)
from loglens.models import LogEvent  # noqa: E402


def test_status_counts_are_sorted_by_endpoint_and_code():
    events = [
        LogEvent(properties={"RequestPath": path, "StatusCode": code})
        for path, code in [
            ("/orders", 599), ("/orders", 200), ("/health", 200),
            ("/orders", 200), ("/orders", 100),
        ]
    ]
    with duckdb.connect() as connection:
        create_schema(connection)
        assert count_status_codes_by_endpoint(connection) == []
        insert_events(connection, events)
        assert count_status_codes_by_endpoint(connection) == [
            ("/health", 200, 1),
            ("/orders", 100, 1),
            ("/orders", 200, 2),
            ("/orders", 599, 1),
        ]


def test_missing_or_invalid_status_codes_and_paths_are_ignored():
    properties = [
        {"RequestPath": "/missing"},
        {"StatusCode": 200},
        {"RequestPath": " \t", "StatusCode": 200},
        {"RequestPath": 123, "StatusCode": 200},
        {"RequestPath": "/valid", "StatusCode": 404},
    ]
    properties.extend(
        {"RequestPath": "/invalid", "StatusCode": code}
        for code in [None, True, "200", "bad", 200.5, 99, 600, -1, [], {}]
    )
    with duckdb.connect() as connection:
        create_schema(connection)
        insert_events(connection, (LogEvent(properties=p) for p in properties))
        assert count_status_codes_by_endpoint(connection) == [("/valid", 404, 1)]
