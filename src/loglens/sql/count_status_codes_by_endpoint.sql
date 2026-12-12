WITH requests AS (
    SELECT
        json_extract_string(properties, '$.RequestPath') AS endpoint,
        TRY_CAST(json_extract(properties, '$.StatusCode') AS INTEGER) AS status_code
    FROM events
    WHERE json_type(properties, '$.RequestPath') = 'VARCHAR'
        AND json_type(properties, '$.StatusCode') IN ('BIGINT', 'UBIGINT')
)
SELECT endpoint, status_code, COUNT(*) AS request_count
FROM requests
WHERE regexp_matches(endpoint, '\S')
    AND status_code BETWEEN 100 AND 599
GROUP BY endpoint, status_code
ORDER BY endpoint, status_code;
