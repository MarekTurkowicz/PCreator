, durations AS (
    SELECT
        timestamp,
        endpoint,
        TRY_CAST(json_extract(properties, '$.Elapsed') AS DOUBLE) AS elapsed_ms
    FROM requests
    WHERE json_type(properties, '$.Elapsed') IN ('BIGINT', 'UBIGINT', 'DOUBLE')
)
SELECT timestamp, endpoint, elapsed_ms
FROM durations
WHERE isfinite(elapsed_ms) AND elapsed_ms >= 0
ORDER BY elapsed_ms DESC, timestamp ASC NULLS LAST, endpoint
LIMIT ?;
