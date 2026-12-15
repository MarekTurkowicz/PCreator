"""Report statistics for a selected time range."""

import csv
import json
from datetime import datetime, timedelta, timezone
from io import StringIO
from tempfile import NamedTemporaryFile

import pytest

import loglens.report as report_module
from loglens.exceptions import ExceptionGroupSummary
from loglens.models import LogEvent
from loglens.report import (
    EndpointStats,
    MetricChange,
    Report,
    build_report,
    compare_periods,
    render_csv,
    render_html,
    render_json,
    render_markdown,
)


def test_write_report_preserves_file_after_partial_write(tmp_path, monkeypatch):
    output = tmp_path / "report.csv"
    previous_report = b"previous report\r\n"
    output.write_bytes(previous_report)

    def temporary_file_with_failed_write(*args, **kwargs):
        temporary = NamedTemporaryFile(*args, **kwargs)
        original_write = temporary.write

        def fail_write(content):
            original_write(content[:5])
            raise OSError("simulated write failure")

        monkeypatch.setattr(temporary, "write", fail_write)
        return temporary

    monkeypatch.setattr(
        report_module, "NamedTemporaryFile", temporary_file_with_failed_write
    )

    with pytest.raises(OSError, match="simulated write failure"):
        report_module.write_report(output, "endpoint,request_count\r\n")

    assert output.read_bytes() == previous_report
    assert list(tmp_path.iterdir()) == [output]


def test_write_report_replaces_existing_file(tmp_path):
    output = tmp_path / "report.csv"
    output.write_bytes(b"previous report")
    content = "endpoint,request_count\r\n/żądania,1\r\n"

    report_module.write_report(output, content)

    assert output.read_bytes() == content.encode("utf-8")
    assert list(tmp_path.iterdir()) == [output]


@pytest.fixture
def report_data():
    duckdb = pytest.importorskip("duckdb")
    from loglens.database import create_schema, insert_events

    start = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    end = start + timedelta(minutes=1)
    exception = "System.InvalidOperationException: Request failed"
    with duckdb.connect() as connection:
        create_schema(connection)
        insert_events(
            connection,
            [
                LogEvent(start, properties={"RequestPath": "/api", "Elapsed": 10}),
                LogEvent(
                    end,
                    "Error",
                    exception=exception,
                    properties={"RequestPath": "/api", "Elapsed": 10},
                ),
                LogEvent(
                    end, "Warning", properties={"RequestPath": "/missing-duration"}
                ),
                LogEvent(end, "Fatal"),
                LogEvent(
                    start - timedelta(microseconds=1),
                    "Error",
                    exception=exception,
                    properties={"RequestPath": "/api", "Elapsed": 1000},
                ),
                LogEvent(end + timedelta(microseconds=1), "Error", exception=exception),
                LogEvent(level="Error", exception=exception),
            ],
        )
        yield connection, start, end


def test_build_report_combines_statistics_for_inclusive_bounds(report_data):
    connection, start, end = report_data

    report = build_report(connection, start=start, end=end)

    assert report.total_events == 4
    assert report.level_counts == (
        ("Error", 1),
        ("Fatal", 1),
        ("Information", 1),
        ("Warning", 1),
    )
    assert report.endpoints == (
        EndpointStats("/api", 2, 0.5, 10, 10, 10),
        EndpointStats("/missing-duration", 1, 0, None, None, None),
    )
    assert report.errors_by_time == ((end, 2),)
    (group,) = report.exception_groups
    assert group.signature == ("System.InvalidOperationException", "Request failed")
    assert (group.count, group.first_seen, group.last_seen) == (1, end, end)
    full_report = build_report(connection)
    assert full_report.total_events == 7
    assert full_report.errors_by_time == (
        (start - timedelta(minutes=1), 1),
        (start, 0),
        (end, 3),
    )


def test_build_report_for_empty_range(report_data):
    connection, _, end = report_data

    report = build_report(connection, start=end + timedelta(days=1))

    assert report.total_events == 0
    assert report.level_counts == ()
    assert report.endpoints == ()
    assert report.errors_by_time == ()
    assert report.exception_groups == ()


@pytest.mark.parametrize(
    ("baseline", "current", "absolute_change", "percent_change"),
    [(10, 5, -5, -50), (4, 10, 6, 150), (0, 5, 5, None), (5, None, None, None)],
)
def test_metric_change(baseline, current, absolute_change, percent_change):
    change = MetricChange(baseline, current)

    assert change.absolute_change == absolute_change
    assert change.percent_change == percent_change


def test_compare_periods_calculates_signed_absolute_and_percentage_changes(report_data):
    connection, start, end = report_data
    baseline = start - timedelta(microseconds=1)

    comparison = compare_periods(
        connection,
        baseline_start=baseline,
        baseline_end=baseline,
        current_start=start,
        current_end=end,
    )

    assert comparison.total_events.absolute_change == 3
    assert comparison.total_events.percent_change == 300
    levels = dict(comparison.level_counts)
    assert levels["Error"].percent_change == 0
    assert levels["Warning"].absolute_change == 1
    assert levels["Warning"].percent_change is None
    api, missing_duration = comparison.endpoints
    assert api.path == "/api"
    assert api.request_count.absolute_change == 1
    assert api.request_count.percent_change == 100
    assert api.error_rate.absolute_change == -0.5
    assert api.error_rate.percent_change == -50
    for latency in (api.p50_ms, api.p95_ms, api.p99_ms):
        assert latency.baseline == 1000
        assert latency.current == 10
        assert latency.absolute_change == -990
        assert latency.percent_change == -99
    assert missing_duration.path == "/missing-duration"
    assert missing_duration.request_count.absolute_change == 1
    assert missing_duration.request_count.percent_change is None
    assert missing_duration.error_rate.absolute_change is None
    assert missing_duration.p95_ms.absolute_change is None
    assert missing_duration.p95_ms.percent_change is None


def test_compare_periods_with_empty_current_range(report_data):
    connection, start, end = report_data
    empty = end + timedelta(days=1)

    comparison = compare_periods(
        connection,
        baseline_start=start,
        baseline_end=end,
        current_start=empty,
        current_end=empty,
    )

    assert comparison.total_events.current == 0
    assert comparison.total_events.percent_change == -100
    assert comparison.endpoints[0].request_count.percent_change == -100
    assert comparison.endpoints[0].p95_ms.absolute_change is None


def test_build_report_with_relative_lower_bound(report_data):
    connection, start, end = report_data

    relative = build_report(connection, since="1m", clock=lambda: end, end=end)

    assert relative == build_report(connection, start=start, end=end)


def test_build_report_detects_anomalies_within_the_selected_range():
    duckdb = pytest.importorskip("duckdb")
    from loglens.database import create_schema, insert_events

    start = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    spike = start + timedelta(minutes=1)
    with duckdb.connect() as connection:
        create_schema(connection)
        insert_events(
            connection,
            [
                LogEvent(
                    stamp,
                    "Error" if index < errors else "Information",
                    properties={"RequestPath": "/api", "Elapsed": elapsed},
                )
                for stamp, errors, elapsed in ((start, 1, 10), (spike, 3, 30))
                for index in range(5)
            ],
        )

        report = build_report(connection)
        scoped = build_report(connection, start=spike)

    assert report.error_spikes == ((spike, 3, 1.0),)
    assert report.response_time_spikes == ((spike, "/api", 30.0, 10.0),)
    assert not scoped.error_spikes
    assert not scoped.response_time_spikes


def test_render_anomalies_displays_intervals_and_escapes_the_endpoint():
    start = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    path = "/api|<script>"
    report = Report(
        total_events=0,
        level_counts=(),
        endpoints=(),
        errors_by_time=(),
        exception_groups=(),
        error_spikes=((start, 3, 1.0),),
        response_time_spikes=((start, path, 30.0, 10.0),),
    )
    start_text = start.isoformat()
    end_text = (start + timedelta(minutes=1)).isoformat()

    markdown = render_markdown(report)
    html = render_html(report)

    assert "## Anomalies\n" in markdown
    assert "<h2>Anomalies</h2>" in html
    for title in ("Error count spikes", "Response time spikes"):
        assert f"### {title}\n" in markdown
        assert f"<h3>{title}</h3>" in html
    assert f"| {start_text} | {end_text} | 3 | 1.00 |" in markdown
    assert (
        f"| {start_text} | {end_text} | " r"/api\|\<script\> | 30.00 | 10.00 |"
    ) in markdown
    interval_cells = f"<td>{start_text}</td><td>{end_text}</td>"
    assert f"<tr>{interval_cells}<td>3</td><td>1.00</td></tr>" in html
    assert (
        f"<tr>{interval_cells}<td>/api|&lt;script&gt;</td>"
        "<td>30.00</td><td>10.00</td></tr>"
    ) in html


@pytest.mark.parametrize("render", [render_markdown, render_html, render_csv])
def test_export_masks_only_selected_properties(render):
    start = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    report = Report(
        total_events=10,
        level_counts=(("Information", 10),),
        endpoints=(EndpointStats("/private", 10, 0, 123.45, 456.78, 456.78),),
        errors_by_time=(),
        exception_groups=(),
        response_time_spikes=((start, "/private", 456.78, 123.45),),
    )

    paths_masked = render(report, mask_properties={"RequestPath"})
    assert "/private" not in paths_masked
    assert "456.78" in paths_masked
    assert paths_masked.count("REDACTED") == (1 if render is render_csv else 2)

    elapsed_masked = render(report, mask_properties={"Elapsed"})
    assert "/private" in elapsed_masked
    assert "123.45" not in elapsed_masked
    assert "456.78" not in elapsed_masked
    assert elapsed_masked.count("REDACTED") == (3 if render is render_csv else 5)
    assert "/private" in render(report)


def test_render_json_includes_all_empty_sections():
    report = Report(0, (), (), (), ())

    assert json.loads(render_json(report)) == {
        "total_events": 0,
        "level_counts": [],
        "endpoints": [],
        "errors_by_time": [],
        "exception_groups": [],
        "error_spikes": [],
        "response_time_spikes": [],
    }


def test_render_json_names_fields_and_preserves_values():
    start = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    report = Report(
        total_events=3,
        level_counts=(("Error", 3),),
        endpoints=(EndpointStats("/żądanie", 3, 1.0, 12.34, 23.45, 34.56),),
        errors_by_time=((start, 3),),
        exception_groups=(ExceptionGroupSummary((None, "Błąd"), 1, None, None),),
        error_spikes=((start, 3, 1.25),),
        response_time_spikes=((start, "/żądanie", 23.45, 10.75),),
    )

    exported = json.loads(render_json(report))
    interval = {
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=1)).isoformat(),
    }
    assert exported == {
        "total_events": 3,
        "level_counts": [{"level": "Error", "count": 3}],
        "endpoints": [{
            "path": "/żądanie", "request_count": 3, "error_rate": 1.0,
            "p50_ms": 12.34, "p95_ms": 23.45, "p99_ms": 34.56,
        }],
        "errors_by_time": [{"start": start.isoformat(), "count": 3}],
        "exception_groups": [{
            "exception_type": None, "message": "Błąd", "count": 1,
            "first_seen": None, "last_seen": None,
        }],
        "error_spikes": [{**interval, "count": 3, "baseline": 1.25}],
        "response_time_spikes": [{
            **interval, "path": "/żądanie", "p95_ms": 23.45, "baseline_ms": 10.75,
        }],
    }

    masked = json.loads(
        render_json(report, mask_properties={"RequestPath", "Elapsed"})
    )
    assert masked["endpoints"] == [{
        "path": "REDACTED", "request_count": 3, "error_rate": 1.0,
        "p50_ms": "REDACTED", "p95_ms": "REDACTED", "p99_ms": "REDACTED",
    }]
    assert masked["response_time_spikes"] == [{
        **interval, "path": "REDACTED", "p95_ms": "REDACTED", "baseline_ms": "REDACTED",
    }]


def test_http_status_codes_in_reports(report_data):
    from loglens.database import insert_events

    connection, start, end = report_data
    insert_events(connection, [
        LogEvent(time, properties={"RequestPath": "/a|<b>", "StatusCode": code})
        for time, code in [
            (start, 503), (start, 200), (end, 200), (end + timedelta(seconds=1), 503)
        ]
    ])
    report = build_report(connection, start=start, end=end)

    assert report.status_codes == (("/a|<b>", 200, 2), ("/a|<b>", 503, 1))


def test_render_http_status_codes():
    report = Report(
        3, (), (), (), (), status_codes=(("/a|<b>", 200, 2), ("/a|<b>", 503, 1))
    )
    markdown = render_markdown(report)
    assert r"| /a\|\<b\> | 200 | 2 |" in markdown
    assert r"| /a\|\<b\> | 503 | 1 |" in markdown
    html = render_html(report)
    assert "<td>/a|&lt;b&gt;</td><td>200</td><td>2</td>" in html
    assert "<td>/a|&lt;b&gt;</td><td>503</td><td>1</td>" in html
    for render in (render_markdown, render_html):
        masked = render(report, mask_properties={"RequestPath", "StatusCode"})
        assert "/a|" not in masked and "/a\\" not in masked
        assert "503" not in masked


def test_render_markdown_formats_summary_and_endpoint_tables():
    report = Report(
        total_events=4,
        level_counts=(("Error", 1), ("Fatal", 1), ("Information", 1), ("Warning", 1)),
        endpoints=(
            EndpointStats("/api", 2, 0.5, 10, 10, 10),
            EndpointStats("/missing-duration", 1, 0, None, None, None),
        ),
        errors_by_time=(),
        exception_groups=(),
    )

    assert render_markdown(report) == (
        "# LogLens report\n\n"
        "## Summary\n\n"
        "Total events: 4\n\n"
        "| Level | Events |\n"
        "| --- | ---: |\n"
        "| Error | 1 |\n"
        "| Fatal | 1 |\n"
        "| Information | 1 |\n"
        "| Warning | 1 |\n\n"
        "## Endpoints\n\n"
        "| Endpoint | Requests | Error rate | p50 (ms) | p95 (ms) | p99 (ms) |\n"
        "| --- | ---: | ---: | ---: | ---: | ---: |\n"
        "| /api | 2 | 50.00% | 10.00 | 10.00 | 10.00 |\n"
        "| /missing-duration | 1 | 0.00% | - | - | - |\n\n"
        "## HTTP status codes\n\nNo HTTP status codes.\n\n"
        "## Anomalies\n\n"
        "No anomalies.\n"
    )


def test_render_markdown_escapes_endpoint_cells():
    path = "/zażółć\\|`a`\r\n<script>&copy;[b](c)*_~"
    report = Report(1, (), (EndpointStats(path, 1, 0, 0, None, None),), (), ())

    assert (
        r"| /zażółć\\\|\`a\` \<script\>\&copy;\[b\](c)\*\_\~"
        " | 1 | 0.00% | 0.00 | - | - |"
    ) in render_markdown(report).splitlines()


def test_render_markdown_describes_empty_data():
    markdown = render_markdown(Report(0, (), (), (), ()))

    assert "Total events: 0\n\nNo events.\n" in markdown
    assert "## Endpoints\n\nNo endpoint data.\n" in markdown
    assert "## HTTP status codes\n\nNo HTTP status codes.\n" in markdown
    assert markdown.endswith("## Anomalies\n\nNo anomalies.\n")


def test_render_csv_exports_endpoint_metrics_and_quotes_paths():
    path = '/zażółć,"api"\r\nnext'
    report = Report(
        total_events=4,
        level_counts=(("Error", 1), ("Information", 3)),
        endpoints=(
            EndpointStats(path, 3, 1 / 3, 0.0, 12.345, 25.75),
            EndpointStats("/missing-duration", 1, 0.0, None, None, None),
        ),
        errors_by_time=(),
        exception_groups=(),
    )

    rows = list(csv.reader(StringIO(render_csv(report), newline="")))

    assert rows == [
        ["endpoint", "request_count", "error_rate", "p50_ms", "p95_ms", "p99_ms"],
        [path, "3", str(1 / 3), "0.0", "12.345", "25.75"],
        ["/missing-duration", "1", "0.0", "", "", ""],
    ]


def test_render_csv_without_endpoints_outputs_only_headers():
    report = Report(0, (), (), (), ())

    assert render_csv(report) == (
        "endpoint,request_count,error_rate,p50_ms,p95_ms,p99_ms\r\n"
    )


def test_render_html_escapes_log_data_and_formats_metrics():
    path = '/zażółć/<script>"x"</script>&copy;\'s'
    report = Report(
        total_events=3,
        level_counts=(("<b>Error</b>", 1), ("Information", 2)),
        endpoints=(EndpointStats(path, 3, 1 / 3, 0, 12.5, None),),
        errors_by_time=(),
        exception_groups=(),
    )

    html = render_html(report)

    assert html.startswith("<!doctype html>\n")
    assert '<meta charset="utf-8">' in html
    assert "<p>Total events: 3</p>" in html
    assert "<tr><td>&lt;b&gt;Error&lt;/b&gt;</td><td>1</td></tr>" in html
    assert '<th scope="col">p95 (ms)</th>' in html
    assert (
        "<tr><td>/zażółć/&lt;script&gt;&quot;x&quot;&lt;/script&gt;&amp;copy;&#x27;s</td>"
        "<td>3</td><td>33.33%</td><td>0.00</td><td>12.50</td><td>-</td></tr>"
    ) in html
    assert "<script>" not in html
    assert "<b>Error</b>" not in html


def test_render_html_describes_empty_data():
    html = render_html(Report(0, (), (), (), ()))

    assert "<p>Total events: 0</p>" in html
    assert "<p>No events.</p>" in html
    assert "<p>No endpoint data.</p>" in html
    assert "<h2>HTTP status codes</h2>\n<p>No HTTP status codes.</p>" in html
    assert "<h2>Anomalies</h2>\n<p>No anomalies.</p>" in html
    assert "<table>" not in html
