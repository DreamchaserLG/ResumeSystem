ALTER TABLE ftp_catalog_folder
    ADD COLUMN parent_path text GENERATED ALWAYS AS (
        CASE WHEN strpos(path, '/') > 0 THEN regexp_replace(path, '/[^/]+$', '') END
    ) STORED,
    ADD COLUMN depth integer GENERATED ALWAYS AS (cardinality(string_to_array(path, '/'))) STORED,
    ADD COLUMN kind text GENERATED ALWAYS AS (
        CASE WHEN job_id IS NOT NULL THEN 'job'
             WHEN department_id IS NOT NULL AND strpos(path, '/') = 0 THEN 'department'
             ELSE 'folder' END
    ) STORED;

CREATE INDEX ftp_catalog_folder_parent_idx ON ftp_catalog_folder(parent_path) WHERE present;
