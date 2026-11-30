CREATE TRIGGER recruitment_board_gender_changed
AFTER INSERT OR UPDATE OF gender OR DELETE ON resume_card_private
FOR EACH ROW EXECUTE FUNCTION mark_recruitment_board_changed();

CREATE TRIGGER recruitment_board_version_published
AFTER UPDATE OF active_version_id ON application
FOR EACH ROW WHEN (OLD.active_version_id IS DISTINCT FROM NEW.active_version_id)
EXECUTE FUNCTION mark_recruitment_board_changed();
