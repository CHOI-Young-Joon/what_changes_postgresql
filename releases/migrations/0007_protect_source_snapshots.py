from django.db import migrations


SOURCE_SNAPSHOT_TRIGGER_SQL = """
CREATE OR REPLACE FUNCTION releases_protect_source_snapshot() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'source snapshots are immutable and cannot be deleted';
    END IF;
    IF (OLD.release_id, OLD.source_url, OLD.http_status, OLD.content_type,
        OLD.etag, OLD.last_modified, OLD.content_sha256, OLD.raw_html,
        OLD.extracted_text, OLD.storage_path, OLD.fetched_at)
       IS DISTINCT FROM
       (NEW.release_id, NEW.source_url, NEW.http_status, NEW.content_type,
        NEW.etag, NEW.last_modified, NEW.content_sha256, NEW.raw_html,
        NEW.extracted_text, NEW.storage_path, NEW.fetched_at) THEN
        RAISE EXCEPTION 'source snapshot original fields are immutable';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS releases_source_snapshot_immutable ON releases_sourcesnapshot;
CREATE TRIGGER releases_source_snapshot_immutable
BEFORE UPDATE OR DELETE ON releases_sourcesnapshot
FOR EACH ROW EXECUTE FUNCTION releases_protect_source_snapshot();
"""

SUPPORT_SNAPSHOT_TRIGGER_SQL = """
CREATE OR REPLACE FUNCTION releases_protect_support_snapshot() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'version support snapshots are immutable and cannot be deleted';
    END IF;
    IF (OLD.source_url, OLD.content_sha256, OLD.raw_html, OLD.storage_path, OLD.fetched_at)
       IS DISTINCT FROM
       (NEW.source_url, NEW.content_sha256, NEW.raw_html, NEW.storage_path, NEW.fetched_at) THEN
        RAISE EXCEPTION 'version support snapshot original fields are immutable';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS releases_support_snapshot_immutable ON releases_versionsupportsnapshot;
CREATE TRIGGER releases_support_snapshot_immutable
BEFORE UPDATE OR DELETE ON releases_versionsupportsnapshot
FOR EACH ROW EXECUTE FUNCTION releases_protect_support_snapshot();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS releases_source_snapshot_immutable ON releases_sourcesnapshot;
DROP TRIGGER IF EXISTS releases_support_snapshot_immutable ON releases_versionsupportsnapshot;
DROP FUNCTION IF EXISTS releases_protect_source_snapshot();
DROP FUNCTION IF EXISTS releases_protect_support_snapshot();
"""


def install_snapshot_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(SOURCE_SNAPSHOT_TRIGGER_SQL)
    schema_editor.execute(SUPPORT_SNAPSHOT_TRIGGER_SQL)


def remove_snapshot_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [("releases", "0006_reportprofile")]

    operations = [migrations.RunPython(install_snapshot_guards, remove_snapshot_guards)]
