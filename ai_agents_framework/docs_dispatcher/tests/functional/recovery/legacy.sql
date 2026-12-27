-- Model the dispatcher schema before doc_type was introduced.
CREATE TABLE file_records (
    id BIGSERIAL PRIMARY KEY,
    file_path VARCHAR(2048) NOT NULL,
    "offset" BIGINT NOT NULL,
    size BIGINT NOT NULL,
    parent_id BIGINT NOT NULL,
    metadata_json JSON
);
INSERT INTO file_records (file_path, "offset", size, parent_id)
VALUES ('legacy.txt', 0, 6, 1);

-- Fail one marked delete after the payload is removed. Sequence increments
-- survive rollback, so the tester can retry the same request successfully.
CREATE SEQUENCE deletion_attempt;
CREATE FUNCTION fail_first_marked_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.file_path = 'fail-first-delete.txt' THEN
        IF nextval('deletion_attempt') = 1 THEN
            RAISE EXCEPTION 'fixture refused deletion of id %', OLD.id;
        END IF;
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER reject_delete BEFORE DELETE ON file_records
    FOR EACH ROW EXECUTE FUNCTION fail_first_marked_delete();
