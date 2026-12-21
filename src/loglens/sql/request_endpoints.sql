WITH paths AS (
    SELECT
        timestamp,
        source,
        line_number,
        level,
        properties,
        json_extract_string(properties, '$.RequestPath') AS path,
        CASE WHEN json_type(properties, '$.RequestMethod') = 'VARCHAR'
            THEN json_extract_string(properties, '$.RequestMethod')
        END AS method
    FROM events
    WHERE json_type(properties, '$.RequestPath') = 'VARCHAR'
),
requests AS (
    SELECT
        timestamp,
        source,
        line_number,
        level,
        properties,
        path,
        CASE WHEN ? THEN
            CASE WHEN regexp_full_match(method, '\S+') THEN method ELSE '?' END
            || ' ' || path
        ELSE path END AS endpoint
    FROM paths
    WHERE regexp_matches(path, '\S')
)
