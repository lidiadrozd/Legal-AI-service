"""
Legal AI Service - Chat модели БД
"""
from sqlalchemy import Column, Integer, String, ForeignKey, DateTime, Text, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func
from typing import List, Optional

from app.db.base_class import Base

class ChatSession(Base):
    """
    ChatSession вместо Chat (без конфликта с Pydantic)
    Таблица чатов пользователей
    """
    __tablename__ = "chat_sessions"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    title: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    document_workflow: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[Optional[DateTime]] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now()
    )

    messages: Mapped[List["Message"]] = relationship(
        "Message",
        back_populates="chat_session",
        cascade="all, delete-orphan"
    )

class Message(Base):
    """
    Сообщения чата (user/assistant)
    """
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    chat_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        index=True
    )
    rating: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    chat_session: Mapped["ChatSession"] = relationship(
        "ChatSession",
        back_populates="messages"
    )

    chat_session: Mapped["ChatSession"] = relationship(
        "ChatSession",
        back_populates="messages"
    )
    feedback: Mapped[Optional["MessageFeedback"]] = relationship(
        "MessageFeedback",
        back_populates="message",
        uselist=False,
        cascade="all, delete-orphan",
    )

class MessageFeedback(Base):
    """
    Отзывы пользователей (👍 / 👎) на ответы ИИ-юриста
    """
    __tablename__ = "message_feedback"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    message_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("messages.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    chat_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    rating: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[Optional[DateTime]] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    message: Mapped["Message"] = relationship(
        "Message",
        back_populates="feedback",
    )

__all__ = ["ChatSession", "Message", "MessageFeedback"]
