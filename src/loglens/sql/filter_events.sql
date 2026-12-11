SELECT timestamp, level, message_template, message, exception,
       properties, source, line_number
FROM events
WHERE (CAST(? AS TIMESTAMPTZ) IS NULL OR timestamp >= CAST(? AS TIMESTAMPTZ))
  AND (CAST(? AS TIMESTAMPTZ) IS NULL OR timestamp <= CAST(? AS TIMESTAMPTZ))
  AND (CAST(? AS INTEGER) IS NULL OR list_position(
      ['Verbose', 'Debug', 'Information', 'Warning', 'Error', 'Fatal'], level
  ) >= CAST(? AS INTEGER))
  AND (CAST(? AS VARCHAR) IS NULL
       OR json_extract(properties, CAST(? AS VARCHAR)) = CAST(? AS JSON))
  AND (CAST(? AS VARCHAR) IS NULL
       OR contains(coalesce(message, message_template), CAST(? AS VARCHAR)))
ORDER BY timestamp ASC NULLS LAST
LIMIT ?;
