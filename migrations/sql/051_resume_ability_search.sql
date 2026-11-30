CREATE VIEW resume_ability_input WITH (security_invoker=true) AS
WITH documents AS (
    SELECT p.version_id, p.policy_version,
           string_agg(p.text_norm, E'\n' ORDER BY p.record_no)
               FILTER (WHERE r.kind IN ('skill','work','project')) AS focus,
           string_agg(p.text_norm, E'\n' ORDER BY p.record_no)
               FILTER (WHERE r.kind='skill') AS skills,
           string_agg(p.text_norm, E'\n' ORDER BY p.record_no) AS full_text
    FROM resume_search_record p JOIN resume_record r USING(version_id,record_no)
    WHERE r.kind NOT IN ('profile','contact') AND btrim(p.text_norm)<>''
    GROUP BY p.version_id,p.policy_version
)
SELECT version_id,policy_version,coalesce(focus,full_text) AS body,
       CASE WHEN focus IS NULL THEN full_text ELSE skills END AS extra_text,
       (focus IS NULL) AS full_fallback
FROM documents;

CREATE TABLE resume_ability_embedding (
    version_id bigint NOT NULL REFERENCES resume_version(id) ON DELETE CASCADE,
    policy_version integer NOT NULL,
    model_version text NOT NULL,
    source_hash text NOT NULL,
    part_no integer NOT NULL CHECK (part_no>0),
    embedding vector(1024) NOT NULL,
    PRIMARY KEY (version_id,policy_version,model_version,part_no)
);
ALTER TABLE resume_ability_embedding ENABLE ROW LEVEL SECURITY;
CREATE POLICY current_ability ON resume_ability_embedding FOR SELECT TO rs_app USING (
    app_client_id() IS NULL
    AND policy_version=(SELECT policy_version FROM search_state WHERE singleton)
    AND EXISTS (SELECT 1 FROM application a WHERE a.active_version_id=resume_ability_embedding.version_id
        AND a.deleted_at IS NULL AND a.handling_department_id=ANY(app_departments()))
);
GRANT SELECT ON resume_ability_input,resume_ability_embedding TO rs_app;
