from sqlalchemy import Column, Double, Float, LargeBinary, String
from sqlalchemy.orm import Mapped

from spiderweb.db import Base

_timestamp = Float().with_variant(Double(), "mysql", "mariadb")


class CacheEntry(Base):
    __tablename__ = "spiderweb_cache_entries"

    key: Mapped[str] = Column(String(64), primary_key=True)
    value: Mapped[bytes] = Column(LargeBinary, nullable=False)
    expires_at: Mapped[float] = Column(_timestamp, nullable=False, index=True)
    created_at: Mapped[float] = Column(_timestamp, nullable=False)
    updated_at: Mapped[float] = Column(_timestamp, nullable=False)
