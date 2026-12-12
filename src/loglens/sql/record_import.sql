UPDATE ingested_files
SET imported_at = current_timestamp, file_path = ?, event_count = ?
WHERE sha256 = ?;
