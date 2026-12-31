WITH filtered AS (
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
       OR CASE WHEN CAST(? AS BOOLEAN)
               THEN contains(lower(coalesce(message, message_template)), lower(CAST(? AS VARCHAR)))
                 OR contains(lower(exception), lower(CAST(? AS VARCHAR)))
               ELSE contains(coalesce(message, message_template), CAST(? AS VARCHAR))
                 OR contains(exception, CAST(? AS VARCHAR))
          END)
  AND (NOT CAST(? AS BOOLEAN) OR exception <> '')
  AND (CAST(? AS VARCHAR) IS NULL OR source = CAST(? AS VARCHAR))
)
