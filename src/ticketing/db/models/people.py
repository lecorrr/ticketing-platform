from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    PrimaryKeyConstraint,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ticketing.db.models.base import Base

NEW_ID = text("uuidv7()")


class Organiser(Base):
    __tablename__ = "organisers"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    name: Mapped[str]
    fee_bps: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Staff(Base):
    __tablename__ = "staff"
    __table_args__ = (
        UniqueConstraint("email", name="staff_one_per_email"),
        UniqueConstraint("id", "organiser_id", name="staff_id_organiser"),
        Index("staff_of_organiser", "organiser_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID] = mapped_column(ForeignKey("organisers.id"))
    email: Mapped[str]
    name: Mapped[str]
    role: Mapped[str]
    password_hash: Mapped[str | None]
    invitation: Mapped[int] = mapped_column(server_default=text("1"))
    invitation_expires_at: Mapped[datetime | None]
    totp_secret: Mapped[bytes | None]
    totp_confirmed_at: Mapped[datetime | None]
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    disabled_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RecoveryCode(Base):
    __tablename__ = "recovery_codes"
    __table_args__ = (
        PrimaryKeyConstraint("staff_id", "code_hash"),
        ForeignKeyConstraint(
            ["staff_id", "organiser_id"], ["staff.id", "staff.organiser_id"], ondelete="CASCADE"
        ),
    )

    staff_id: Mapped[UUID]
    organiser_id: Mapped[UUID]
    code_hash: Mapped[bytes]
    used_at: Mapped[datetime | None]


class StaffSession(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("id", "organiser_id", name="sessions_id_organiser"),
        ForeignKeyConstraint(
            ["staff_id", "organiser_id"], ["staff.id", "staff.organiser_id"], ondelete="CASCADE"
        ),
        Index("sessions_of_staff", "staff_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    organiser_id: Mapped[UUID]
    staff_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    second_factor_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    ended_because: Mapped[str | None]


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "organiser_id"],
            ["sessions.id", "sessions.organiser_id"],
            ondelete="CASCADE",
        ),
        Index("refresh_tokens_of_session", "session_id"),
    )

    token_hash: Mapped[bytes] = mapped_column(primary_key=True)
    organiser_id: Mapped[UUID]
    session_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    used_at: Mapped[datetime | None]


class AuditEntry(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        PrimaryKeyConstraint("at", "id"),
        Index("audit_log_of_organiser", "organiser_id", text("at DESC"), text("id DESC")),
        {"postgresql_partition_by": "RANGE (at)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    at: Mapped[datetime] = mapped_column(server_default=func.now())
    organiser_id: Mapped[UUID]
    staff_id: Mapped[UUID | None]
    action: Mapped[str]
    object_id: Mapped[str | None]
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
