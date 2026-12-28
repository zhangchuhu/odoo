-- Approve references, never every artifact sharing the same file digest.
WITH gallery AS (
 SELECT l.id AS library_id,l.company_id,l.case_id,i->>'artifact_id' AS ref,i->>'sha256' AS digest
 FROM meli_optimization_library l
 JOIN meli_optimization_case c ON c.id=l.case_id AND c.company_id=l.company_id
 CROSS JOIN LATERAL jsonb_array_elements(l.payload::jsonb->'images') i
 WHERE l.collection_archived IS NOT TRUE AND c.collection_archived IS NOT TRUE
 AND i->>'source' ~ '^https://(http2[.]mlstatic[.]com|img[.]ltwebstatic[.]com|img[.]kwcdn[.]com)/'
), garment AS (
 -- Collected pairs belong to the collection job, manual pairs to the upload case.
 SELECT g.company_id,CASE WHEN l.origin='collect' THEN j.case_id ELSE g.upload_case_id END AS case_id,
        img.ref::text,img.digest
 FROM meli_optimization_garment g
 JOIN meli_optimization_case u ON u.id=g.upload_case_id AND u.company_id=g.company_id
 JOIN meli_optimization_garment_line l ON l.version_id=g.current_version_id AND l.company_id=g.company_id
 LEFT JOIN meli_optimization_detail_link j ON j.id=l.job_id AND j.company_id=g.company_id
 CROSS JOIN LATERAL (VALUES (l.artifact_id,l.digest),(l.thumb_id,l.thumb_digest)) img(ref,digest)
 WHERE u.collection_archived IS NOT TRUE AND l.origin IN ('collect','upload')
), product AS (
 -- Collection snapshots can contain intake material. Only product snapshots qualify here.
 SELECT s.company_id,s.case_id,r.ref,a.digest
 FROM meli_optimization_snapshot s
 JOIN meli_optimization_case c ON c.id=s.case_id AND c.company_id=s.company_id
 CROSS JOIN LATERAL jsonb_array_elements_text(s.payload::jsonb->'source_image_artifact_ids') r(ref)
 JOIN meli_optimization_artifact a ON a.id::text=r.ref
 WHERE c.collection IS NOT TRUE AND a.garment_role IS NULL
), generated AS (
 SELECT t.company_id,t.case_id,i->>'artifact_id' AS ref,i->>'sha256' AS digest
 FROM meli_optimization_task t
 CROSS JOIN LATERAL (SELECT t.result::jsonb->'image' AS i) output
 JOIN meli_optimization_artifact a ON a.id::text=i->>'artifact_id' AND a.mime_type=i->>'mime_type'
 WHERE t.task_type='image.generate' AND t.state='succeeded'
), published AS (
 SELECT p.company_id,p.case_id,i->>'artifact_id' AS ref,i->>'sha256' AS digest
 FROM meli_optimization_image_publication p,
 LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(p.preview::jsonb->'desired_value')='array'
 THEN p.preview::jsonb->'desired_value' ELSE '[]'::jsonb END) i
 WHERE p.state='published'
), approved AS (
 SELECT company_id,case_id,ref,digest FROM gallery
 UNION ALL
 SELECT a.company_id,a.case_id,a.id::text,a.digest
 FROM gallery g JOIN meli_optimization_artifact a ON a.library_origin_id=g.library_id
 AND a.library_artifact_id::text=g.ref AND a.company_id=g.company_id AND a.digest=g.digest
 JOIN meli_optimization_artifact src ON src.id=a.library_artifact_id
 AND src.company_id=g.company_id AND src.case_id=g.case_id AND src.digest=g.digest
 UNION ALL SELECT * FROM garment
 UNION ALL SELECT * FROM product
 UNION ALL SELECT * FROM generated
 UNION ALL SELECT * FROM published
), visible AS (
 SELECT DISTINCT a.id FROM approved p JOIN meli_optimization_artifact a
 ON a.id::text=p.ref AND a.company_id=p.company_id AND a.case_id=p.case_id AND a.digest=p.digest
 JOIN meli_optimization_case c ON c.id=a.case_id AND c.company_id=a.company_id
 WHERE c.collection_archived IS NOT TRUE
), evidence AS (
 SELECT payload::jsonb->'browser_observation'->>'screenshot_sha256' AS digest FROM meli_optimization_library
 UNION SELECT a.digest FROM meli_optimization_event e JOIN meli_optimization_artifact a
 ON a.id::text=e.receipt::jsonb->>'screenshot_artifact_id'
)
SELECT a.id,a.company_id,a.digest,a.mime_type,
       (v.id IS NOT NULL AND e.digest IS NULL AND a.mime_type IN ('image/jpeg','image/png','image/webp')) AS public
FROM meli_optimization_artifact a
LEFT JOIN visible v ON v.id=a.id
LEFT JOIN evidence e ON e.digest=a.digest
WHERE a.mime_type LIKE 'image/%' AND a.company_id=1
ORDER BY a.id
