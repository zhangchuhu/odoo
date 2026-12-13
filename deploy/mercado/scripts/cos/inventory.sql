-- Only positively identified product media may inherit public read.
WITH gallery AS (
 SELECT l.company_id,l.case_id,i->>'artifact_id' AS ref,i->>'sha256' AS digest
 FROM meli_optimization_library l, LATERAL jsonb_array_elements(l.payload::jsonb->'images') i
 WHERE i->>'source' ~ '^https://(http2[.]mlstatic[.]com|img[.]ltwebstatic[.]com|img[.]kwcdn[.]com)/'
), published AS (
 SELECT p.company_id,p.case_id,i->>'artifact_id' AS ref,i->>'sha256' AS digest
 FROM meli_optimization_image_publication p,
 LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(p.preview::jsonb->'desired_value')='array'
 THEN p.preview::jsonb->'desired_value' ELSE '[]'::jsonb END) i
 WHERE p.state='published'
), platform AS (
 SELECT s.company_id,s.case_id,r.ref,a.digest
 FROM meli_optimization_snapshot s,
 LATERAL jsonb_array_elements_text(s.payload::jsonb->'source_image_artifact_ids') WITH ORDINALITY r(ref,n)
 JOIN meli_optimization_artifact a ON a.id::text=r.ref
 WHERE s.payload::jsonb->>'item_id' ~ '^M[A-Z]{2}[0-9]+$'
 AND s.payload::jsonb->'source'->>'provider'='mercadolibre-cbt-v1'
 AND s.payload::jsonb->'pictures'->(r.n::int-1)->>'secure_url' LIKE 'https://http2.mlstatic.com/%'
), approved AS (
 SELECT * FROM gallery UNION SELECT * FROM published UNION SELECT * FROM platform
), visible AS (
 SELECT DISTINCT a.company_id,a.digest FROM approved p JOIN meli_optimization_artifact a
 ON a.id::text=p.ref AND a.company_id=p.company_id AND a.case_id=p.case_id AND a.digest=p.digest
), evidence AS (
 SELECT payload::jsonb->'browser_observation'->>'screenshot_sha256' AS digest FROM meli_optimization_library
 UNION SELECT a.digest FROM meli_optimization_event e JOIN meli_optimization_artifact a
 ON a.id::text=e.receipt::jsonb->>'screenshot_artifact_id'
)
SELECT a.id,a.company_id,a.digest,a.mime_type,(v.digest IS NOT NULL AND e.digest IS NULL) AS public
FROM meli_optimization_artifact a
LEFT JOIN visible v ON v.digest=a.digest AND v.company_id=a.company_id
LEFT JOIN evidence e ON e.digest=a.digest
WHERE a.mime_type LIKE 'image/%' AND a.company_id=1
ORDER BY a.id
