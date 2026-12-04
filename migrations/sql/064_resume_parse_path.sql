ALTER TABLE resume_version
    ADD COLUMN parse_path text CHECK (parse_path IN ('fast', 'watermark')),
    ADD COLUMN parse_duration_ms integer CHECK (parse_duration_ms >= 0);
