SELECT imported_at, sha256, event_count, file_path
FROM ingested_files
WHERE (? IS NULL OR file_path = ?)
ORDER BY imported_at NULLS FIRST, sha256;
