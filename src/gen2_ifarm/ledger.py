"""This service's own record of what it sent: one row per farmer submission.

It is how a send survives a registry outage (the same message_id is resent: the registry
accepts it once) and how check_only sees farmers sent but not yet approved, which the
registry's partner search does not return.
"""
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


# approved: the registry approved the intake and holds the farmer under a TEMP- id until its
# FR- Farmer ID is allocated; registered: it has its FR- id.
SENT, SEND_FAILED, REFUSED, APPROVED, REGISTERED = "sent", "send_failed", "refused", "approved", "registered"
OPEN_STATES = (SENT, SEND_FAILED)


class Submission(Base):
    __tablename__ = "ifarm_submissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    national_fan: Mapped[str | None] = mapped_column(String(32), index=True)
    full_name: Mapped[str | None] = mapped_column(String(300))
    kebele: Mapped[str | None] = mapped_column(String(64))
    record: Mapped[dict] = mapped_column(JSON)  # the reg_record sent; resent as-is
    correlation_id: Mapped[str | None] = mapped_column(String(120))
    farmer_id: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[str | None] = mapped_column(String(120))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Ledger:
    def __init__(self, url: str):
        self.engine: AsyncEngine = create_async_engine(url, pool_pre_ping=True)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def create_schema(self):
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def open_by_fan(self, fan: str) -> list[Submission]:
        async with self.session() as s:
            rows = await s.scalars(select(Submission).where(Submission.national_fan == fan,
                                                            Submission.status.in_(OPEN_STATES)))
            return list(rows)

    async def due_for_retry(self) -> list[Submission]:
        async with self.session() as s:
            return list(await s.scalars(select(Submission).where(Submission.status == SEND_FAILED)))

    async def sent(self) -> list[Submission]:
        async with self.session() as s:
            return list(await s.scalars(select(Submission).where(Submission.status.in_((SENT, APPROVED)))))
