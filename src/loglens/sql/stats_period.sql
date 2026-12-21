CREATE TEMP TABLE events AS
SELECT timestamp, level, properties, source, line_number
FROM events
WHERE (CAST(? AS TIMESTAMPTZ) IS NULL OR timestamp >= CAST(? AS TIMESTAMPTZ))
  AND (CAST(? AS TIMESTAMPTZ) IS NULL OR timestamp <= CAST(? AS TIMESTAMPTZ));
