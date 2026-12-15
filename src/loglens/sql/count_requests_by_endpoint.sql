SELECT
    endpoint,
    COUNT(*) AS request_count,
    AVG(CASE WHEN level IN ('Error', 'Fatal') THEN 1.0 ELSE 0.0 END) AS error_rate
FROM requests
GROUP BY endpoint
ORDER BY endpoint;
