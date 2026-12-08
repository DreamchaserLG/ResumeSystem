CREATE TRIGGER recruitment_board_ftp_folder_insert_delete
AFTER INSERT OR DELETE ON ftp_catalog_folder FOR EACH ROW
EXECUTE FUNCTION mark_recruitment_board_changed();

CREATE TRIGGER recruitment_board_ftp_folder_update
AFTER UPDATE OF path, department_id, job_id, present ON ftp_catalog_folder FOR EACH ROW
WHEN ((OLD.path, OLD.department_id, OLD.job_id, OLD.present)
      IS DISTINCT FROM (NEW.path, NEW.department_id, NEW.job_id, NEW.present))
EXECUTE FUNCTION mark_recruitment_board_changed();
