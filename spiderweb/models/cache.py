from sqlalchemy import Column, Float, LargeBinary, String
from sqlalchemy.orm import Mapped

from spiderweb.db import Base


class CacheEntry(Base):
    __tablename__ = "spiderweb_cache_entries"

    key: Mapped[str] = Column(String(64), primary_key=True)
    value: Mapped[bytes] = Column(LargeBinary, nullable=False)
    expires_at: Mapped[float] = Column(Float, nullable=False, index=True)
    created_at: Mapped[float] = Column(Float, nullable=False)
    updated_at: Mapped[float] = Column(Float, nullable=False)
