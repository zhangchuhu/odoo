CREATE TABLE IF NOT EXISTS mercado_cos_object (
 company_id integer NOT NULL, digest text NOT NULL, public boolean NOT NULL,
 bucket text NOT NULL, object_key text NOT NULL, size_bytes bigint NOT NULL,
 variants jsonb NOT NULL, verified_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(company_id,digest,public), UNIQUE(bucket,object_key)
);
CREATE TABLE IF NOT EXISTS mercado_cos_link (
 artifact_id integer PRIMARY KEY REFERENCES meli_optimization_artifact(id),
 company_id integer NOT NULL,digest text NOT NULL,public boolean NOT NULL,
 FOREIGN KEY(company_id,digest,public) REFERENCES mercado_cos_object(company_id,digest,public)
);
