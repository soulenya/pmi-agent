"""skills and truth proposals — what the assistant learns, and what it suggests

Revision ID: 058
Revises: 057
Create Date: 2026-12-07 00:00:00.000000

``skills`` is one row per learned skill, company-wide. ``skill_versions`` holds
every wording a skill has had: a change is a new row, the text of an old one
is never edited, and ``skills.active_version_id`` says which is in use.
``skill_reviews`` is a reviewer's signed checklist for one version of a
regulatory skill. ``truth_proposals`` is each change to company truth the
assistant has suggested, with its evidence and what the administrator decided;
a rejected one is kept so it is not raised again. All four are used on the hub
(brand feature ``skills``) and stay empty on a desktop connected to one.

``quality_reviewers`` lists the people, besides the brand's administrator, who
may sign a regulatory skill into use, with who designated each and when. It is
a table of its own so that nothing here alters ``users``: a hub that is
deployed before this migration runs still signs people in.
"""
from __future__ import annotations

from alembic import op
from migrations._roles import APP_ROLE

# revision identifiers, used by Alembic.
revision = "058"
down_revision = "057"
branch_labels = None
depends_on = None

_TABLES = ("skills", "skill_versions", "skill_reviews", "truth_proposals", "quality_reviewers")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS quality_reviewers (
            user_id        uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            designated_by  uuid REFERENCES users(id) ON DELETE SET NULL,
            designated_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS skills (
            id                      uuid PRIMARY KEY,
            slug                    varchar(120) NOT NULL UNIQUE,
            title                   varchar(200) NOT NULL,
            description             text NOT NULL DEFAULT '',
            scope                   varchar(20) NOT NULL DEFAULT 'routine',
            status                  varchar(20) NOT NULL DEFAULT 'draft',
            active_version_id       uuid,
            origin_agent            varchar(50) NOT NULL DEFAULT '',
            origin_conversation_id  varchar(64),
            created_by              uuid REFERENCES users(id) ON DELETE SET NULL,
            use_count               integer NOT NULL DEFAULT 0,
            last_used_at            timestamptz,
            retired_at              timestamptz,
            retire_note             text NOT NULL DEFAULT '',
            created_at              timestamptz NOT NULL DEFAULT now(),
            updated_at              timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_skills_status ON skills (status)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_versions (
            id                      uuid PRIMARY KEY,
            skill_id                uuid NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
            version_no              integer NOT NULL,
            title                   varchar(200) NOT NULL,
            description             text NOT NULL DEFAULT '',
            body                    text NOT NULL,
            allowed_tools           jsonb NOT NULL DEFAULT '[]'::jsonb,
            brain_refs              jsonb NOT NULL DEFAULT '[]'::jsonb,
            scope                   varchar(20) NOT NULL,
            state                   varchar(20) NOT NULL DEFAULT 'pending',
            change_reason           text NOT NULL DEFAULT '',
            author_kind             varchar(10) NOT NULL DEFAULT 'agent',
            author_id               uuid REFERENCES users(id) ON DELETE SET NULL,
            origin_agent            varchar(50) NOT NULL DEFAULT '',
            origin_conversation_id  varchar(64),
            evidence                text NOT NULL DEFAULT '',
            content_hash            varchar(64) NOT NULL,
            decided_by              uuid REFERENCES users(id) ON DELETE SET NULL,
            decided_at              timestamptz,
            decision_note           text NOT NULL DEFAULT '',
            created_at              timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_skill_version_no UNIQUE (skill_id, version_no)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_skill_versions_skill_id ON skill_versions (skill_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_skill_versions_state ON skill_versions (state)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS skill_reviews (
            id                uuid PRIMARY KEY,
            skill_version_id  uuid NOT NULL REFERENCES skill_versions(id) ON DELETE CASCADE,
            reviewer_id       uuid REFERENCES users(id) ON DELETE SET NULL,
            checklist         jsonb NOT NULL DEFAULT '{}'::jsonb,
            decision          varchar(20) NOT NULL,
            note              text NOT NULL DEFAULT '',
            signed_at         timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_skill_reviews_skill_version_id ON skill_reviews (skill_version_id)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS truth_proposals (
            id                      uuid PRIMARY KEY,
            section_file_id         varchar(255) NOT NULL,
            section_name            varchar(500) NOT NULL DEFAULT '',
            current_text            text NOT NULL DEFAULT '',
            proposed_text           text NOT NULL,
            reason                  text NOT NULL DEFAULT '',
            evidence                jsonb NOT NULL DEFAULT '[]'::jsonb,
            fingerprint             varchar(64) NOT NULL,
            status                  varchar(20) NOT NULL DEFAULT 'pending',
            proposed_by             uuid REFERENCES users(id) ON DELETE SET NULL,
            origin_agent            varchar(50) NOT NULL DEFAULT '',
            origin_conversation_id  varchar(64),
            resolved_by             uuid REFERENCES users(id) ON DELETE SET NULL,
            resolved_at             timestamptz,
            resolution_note         text NOT NULL DEFAULT '',
            created_at              timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_truth_proposals_section_file_id ON truth_proposals (section_file_id)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_truth_proposals_fingerprint ON truth_proposals (fingerprint)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_truth_proposals_status ON truth_proposals (status)")
    for table in _TABLES:
        op.execute(
            f"""
            DO $$ BEGIN
                IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                    ALTER TABLE {table} OWNER TO {APP_ROLE};
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
