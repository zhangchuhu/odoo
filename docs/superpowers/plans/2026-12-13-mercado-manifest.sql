-- Run with PostgreSQL 16 psql -XqAt -v ON_ERROR_STOP=1. Use a frozen DB for comparison.
-- Prints counts, sequence state and selected fingerprints only. No credentials or binary output.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '120s';
SET LOCAL TIME ZONE 'UTC';
SET LOCAL search_path = pg_catalog, public;
SELECT 'encoding', pg_encoding_to_char(encoding), datlocprovider
FROM pg_database WHERE datname = current_database();
SELECT 'ext',extname,extversion FROM pg_extension ORDER BY extname COLLATE "C";
SELECT 'rel',relkind,count(*) FROM pg_class WHERE relnamespace='public'::regnamespace
GROUP BY relkind ORDER BY relkind;
SELECT format('SELECT %L,count(*) FROM %I.%I', 'rows.'||relname,'public',relname)
FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p','m')
ORDER BY relname COLLATE "C"
\gexec
SELECT format('SELECT %L,last_value,is_called FROM %I.%I','seq.'||relname,'public',relname)
FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='S'
ORDER BY relname COLLATE "C"
\gexec
SELECT 'invalid_indexes',count(*) FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
WHERE c.relnamespace='public'::regnamespace AND NOT (i.indisvalid AND i.indisready);
SELECT 'modules',state,count(*),encode(sha256(convert_to(string_agg(name||'='||coalesce(latest_version,''),',' ORDER BY name COLLATE "C"),'UTF8')),'hex')
FROM ir_module_module GROUP BY state ORDER BY state COLLATE "C";
SELECT 'tasks',task_type,state,count(*) FROM meli_optimization_task
GROUP BY task_type,state ORDER BY task_type COLLATE "C",state COLLATE "C";
SELECT 'files',count(store_fname),count(distinct store_fname),
 encode(sha256(convert_to(string_agg(json_build_array(id,store_fname,checksum,file_size)::text, E'\n' ORDER BY id),'UTF8')),'hex')
FROM ir_attachment;
SELECT 'images',count(*),count(a.data),count(l.artifact_id),count(distinct a.digest),
 count(*) FILTER (WHERE o.object_key IS NULL),
 encode(sha256(convert_to(string_agg(json_build_array(a.id,a.digest,a.data IS NULL,l.public,o.bucket,o.object_key,o.variants::jsonb)::text,E'\n' ORDER BY a.id),'UTF8')),'hex')
FROM meli_optimization_artifact a LEFT JOIN mercado_cos_link l ON a.id=l.artifact_id AND a.company_id=l.company_id AND a.digest=l.digest
LEFT JOIN mercado_cos_object o ON o.company_id=l.company_id AND o.public=l.public AND o.digest=l.digest
WHERE a.company_id=1 AND a.mime_type IN ('image/jpeg','image/png','image/webp');
SELECT 'image_digest_errors',count(*) FROM meli_optimization_artifact
WHERE company_id=1 AND mime_type IN ('image/jpeg','image/png','image/webp') AND data IS NOT NULL
AND digest IS DISTINCT FROM encode(sha256(decode(convert_from(data,'UTF8'),'base64')),'hex');
COMMIT;
