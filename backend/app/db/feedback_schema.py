"""Compatibility setup and backfill for message_feedback."""
from sqlalchemy import inspect, text


def ensure_message_feedback_table_and_backfill(connection) -> None:
    inspector = inspect(connection)
    if not inspector.has_table("message_feedback"):
        from app.models.chat import MessageFeedback
        MessageFeedback.__table__.create(bind=connection, checkfirst=True)

    if not inspector.has_table("messages") or not inspector.has_table("chat_sessions") or not inspector.has_table("users"):
        return

    connection.execute(
        text(
            """
            INSERT INTO message_feedback (message_id, chat_id, user_id, rating, created_at, updated_at)
            SELECT m.id, m.chat_id, cs.user_id, m.rating, m.created_at, m.created_at
            FROM messages m
            JOIN chat_sessions cs ON cs.id = m.chat_id
            JOIN users u ON u.id = cs.user_id
            WHERE m.rating IN ('up', 'down')
              AND NOT EXISTS (
                  SELECT 1 FROM message_feedback mf WHERE mf.message_id = m.id
              )
            """
        )
    )
