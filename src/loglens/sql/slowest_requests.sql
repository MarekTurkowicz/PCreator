, durations AS (
    SELECT
        timestamp,
        properties,
        source,
        line_number,
        endpoint,
        TRY_CAST(json_extract(properties, '$.Elapsed') AS DOUBLE) AS elapsed_ms
    FROM requests
    WHERE json_type(properties, '$.Elapsed') IN ('BIGINT', 'UBIGINT', 'DOUBLE')
      AND path = COALESCE(?, path)
      AND endpoint = COALESCE(? || ' ' || path, endpoint)
      AND (? IS NULL OR (
          json_type(properties, '$.StatusCode') IN ('BIGINT', 'UBIGINT')
          AND TRY_CAST(json_extract(properties, '$.StatusCode') AS INTEGER) = ?
      ))
      AND (? IS NULL OR timestamp >= ?)
      AND (? IS NULL OR timestamp <= ?)
)
SELECT timestamp, endpoint, elapsed_ms,
       CASE WHEN ? THEN json_extract_string(properties, '$.CorrelationId') END,
       source, line_number
FROM durations
WHERE isfinite(elapsed_ms) AND elapsed_ms >= ?
ORDER BY elapsed_ms DESC, timestamp ASC NULLS LAST, endpoint
LIMIT ?;
