from datetime import date, datetime
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from database import Base

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    email: Mapped[str]
    password_hash: Mapped[str]
    phone: Mapped[str | None]
    is_verified: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(server_default="now()")

class Item(Base):
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str]
    category: Mapped[str]
    size: Mapped[str | None]
    price_per_day_paise: Mapped[int]
    deposit_paise: Mapped[int]
    latitude: Mapped[float]
    longitude: Mapped[float]
    area: Mapped[str | None]
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(server_default="now()")

class Booking(Base):
    __tablename__ = "bookings"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id"))
    renter_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    start_date: Mapped[date]
    end_date: Mapped[date]
    status: Mapped[str] = mapped_column(default="requested")
    rent_paise: Mapped[int]
    deposit_paise: Mapped[int]
    fulfilment: Mapped[str] = mapped_column(default="pickup")
    delivery_lat: Mapped[float | None]
    delivery_lng: Mapped[float | None]
    delivery_fee_paise: Mapped[int] = mapped_column(default=0)
    dispatched_at: Mapped[datetime | None]
    delivery_seconds: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
    
class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")

class LedgerTransaction(Base):
    __tablename__ = "ledger_transactions"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    booking_id: Mapped[int | None] = mapped_column(ForeignKey("bookings.id"))
    idempotency_key: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")

class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("ledger_transactions.id"))
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    amount_paise: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default="now()")
        
    
    
    
    
