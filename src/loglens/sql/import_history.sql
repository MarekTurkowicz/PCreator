SELECT imported_at, sha256, event_count, file_path
FROM ingested_files
ORDER BY imported_at NULLS FIRST, sha256;
