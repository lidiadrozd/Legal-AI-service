"""Create message_feedback table and backfill existing message ratings."""
from alembic import op
import sqlalchemy as sa

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("message_feedback"):
        op.create_table(
            "message_feedback",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("message_id", sa.Integer(), nullable=False),
            sa.Column("chat_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("rating", sa.String(length=10), nullable=False),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=True),
            sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["chat_id"], ["chat_sessions.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_message_feedback_id", "message_feedback", ["id"], unique=False)
        op.create_index("ix_message_feedback_message_id", "message_feedback", ["message_id"], unique=True)
        op.create_index("ix_message_feedback_chat_id", "message_feedback", ["chat_id"], unique=False)
        op.create_index("ix_message_feedback_user_id", "message_feedback", ["user_id"], unique=False)
        op.create_index("ix_message_feedback_rating", "message_feedback", ["rating"], unique=False)

    from app.db.feedback_schema import ensure_message_feedback_table_and_backfill
    ensure_message_feedback_table_and_backfill(bind)


def downgrade():
    op.drop_index("ix_message_feedback_rating", table_name="message_feedback")
    op.drop_index("ix_message_feedback_user_id", table_name="message_feedback")
    op.drop_index("ix_message_feedback_chat_id", table_name="message_feedback")
    op.drop_index("ix_message_feedback_message_id", table_name="message_feedback")
    op.drop_index("ix_message_feedback_id", table_name="message_feedback")
    op.drop_table("message_feedback")