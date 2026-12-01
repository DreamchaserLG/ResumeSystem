ALTER TABLE app_user ADD COLUMN directory_hidden boolean NOT NULL DEFAULT false;
ALTER TABLE system_admin ADD COLUMN admin_slot integer;

WITH ordered AS (
    SELECT user_id,row_number() OVER (ORDER BY granted_at,user_id) AS slot FROM system_admin
)
UPDATE system_admin a SET admin_slot=o.slot FROM ordered o WHERE a.user_id=o.user_id;

ALTER TABLE system_admin ALTER COLUMN admin_slot SET NOT NULL,
    ADD CONSTRAINT system_admin_slot_range CHECK (admin_slot BETWEEN 1 AND 2),
    ADD CONSTRAINT system_admin_slot_unique UNIQUE (admin_slot);

CREATE FUNCTION assign_system_admin_slot() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
BEGIN
    IF NEW.admin_slot IS NULL THEN
        SELECT slot INTO NEW.admin_slot FROM generate_series(1,2) slot
        WHERE NOT EXISTS (SELECT 1 FROM public.system_admin a WHERE a.admin_slot=slot)
        ORDER BY slot LIMIT 1;
        IF NEW.admin_slot IS NULL THEN
            RAISE EXCEPTION '超级管理员名额已满' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER system_admin_assign_slot BEFORE INSERT ON system_admin
FOR EACH ROW EXECUTE FUNCTION assign_system_admin_slot();
