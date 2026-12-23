from datetime import date
from fastapi import FastAPI, Depends, HTTPException, Header
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import text, and_, exists
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from database import engine, get_db
from models import Item, Booking, User, Account
from security import hash_password, verify_password, create_token, get_current_user
from ledger import (
    LedgerError, post_transaction, get_balance, get_wallet, get_system_account,
)

app = FastAPI(title="HandOver")


# ---------- Health ----------

@app.get("/health")
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


# ---------- Items ----------

@app.get("/items")
def list_items(db: Session = Depends(get_db)):
    items = db.query(Item).filter(Item.is_active).all()
    return [
        {
            "id": i.id, "title": i.title, "category": i.category,
            "size": i.size, "area": i.area,
            "price_per_day_rupees": i.price_per_day_paise / 100,
            "deposit_rupees": i.deposit_paise / 100,
        }
        for i in items
    ]


@app.get("/items/search")
def search_items(
    start: date,
    end: date,
    size: str | None = None,
    category: str | None = None,
    db: Session = Depends(get_db),
):
    if end < start:
        raise HTTPException(status_code=400, detail="End date must not be before start date")

    clash = exists().where(and_(
        Booking.item_id == Item.id,
        Booking.status != "cancelled",
        Booking.start_date <= end,
        Booking.end_date >= start,
    ))

    query = db.query(Item).filter(Item.is_active, ~clash)
    if size:
        query = query.filter(Item.size == size)
    if category:
        query = query.filter(Item.category == category)

    days = (end - start).days + 1
    return [
        {
            "id": i.id, "title": i.title, "category": i.category,
            "size": i.size, "area": i.area,
            "days": days,
            "rent_rupees": i.price_per_day_paise * days / 100,
            "deposit_rupees": i.deposit_paise / 100,
        }
        for i in query.all()
    ]


# ---------- Auth ----------

class RegisterRequest(BaseModel):
    name: str
    email: str
    password: str


@app.post("/auth/register", status_code=201)
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    if len(req.password) < 8:
        raise HTTPException(400, "Password must be at least 8 characters")
    email = req.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "Email already registered")
    user = User(name=req.name, email=email, password_hash=hash_password(req.password))
    db.add(user)
    db.flush()
    db.add(Account(user_id=user.id, kind="wallet"))
    db.commit()
    return {"id": user.id, "email": user.email}


@app.post("/auth/login")
def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == form.username.strip().lower()).first()
    if not user or not verify_password(form.password, user.password_hash):
        raise HTTPException(401, "Incorrect email or password")
    return {"access_token": create_token(user.id), "token_type": "bearer"}


# ---------- Wallet (sandbox money only) ----------

@app.get("/wallet")
def my_wallet(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wallet = get_wallet(db, current_user.id)
    return {
        "balance_rupees": get_balance(db, wallet.id) / 100,
        "note": "Sandbox money only",
    }


class TopUpRequest(BaseModel):
    amount_rupees: int = Field(gt=0, le=5000)


@app.post("/wallet/topup")
def topup(
    req: TopUpRequest,
    idempotency_key: str = Header(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wallet = get_wallet(db, current_user.id)
    funding = get_system_account(db, "sandbox_funding")
    amount = req.amount_rupees * 100
    key = f"topup:{current_user.id}:{idempotency_key}"
    try:
        tx, created = post_transaction(
            db, "sandbox_topup",
            [(funding.id, -amount), (wallet.id, amount)],
            idempotency_key=key,
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This Idempotency-Key is already being processed")
    except LedgerError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {
        "transaction_id": tx.id,
        "duplicate": not created,
        "balance_rupees": get_balance(db, wallet.id) / 100,
    }


# ---------- Bookings ----------

class BookingRequest(BaseModel):
    item_id: int
    start_date: date
    end_date: date


@app.post("/bookings", status_code=201)
def create_booking(
    req: BookingRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if req.end_date < req.start_date:
        raise HTTPException(400, "End date must not be before start date")

    item = db.get(Item, req.item_id)
    if not item or not item.is_active:
        raise HTTPException(404, "Item not found")
    if item.owner_id == current_user.id:
        raise HTTPException(400, "You cannot book your own item")

    days = (req.end_date - req.start_date).days + 1
    booking = Booking(
        item_id=item.id,
        renter_id=current_user.id,
        start_date=req.start_date,
        end_date=req.end_date,
        status="requested",
        rent_paise=item.price_per_day_paise * days,
        deposit_paise=item.deposit_paise,
    )
    db.add(booking)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        if getattr(e.orig, "pgcode", None) == "23P01":
            raise HTTPException(409, "Item is already booked for those dates")
        raise

    return {
        "booking_id": booking.id,
        "status": booking.status,
        "days": days,
        "rent_rupees": booking.rent_paise / 100,
        "deposit_rupees": booking.deposit_paise / 100,
    }
    
@app.post("/bookings/{booking_id}/pay")
def pay_booking(
    booking_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Lock the booking row so two simultaneous "pay" clicks cannot both run
    booking = (
        db.query(Booking).filter(Booking.id == booking_id).with_for_update().first()
    )
    if not booking or booking.renter_id != current_user.id:
        raise HTTPException(404, "Booking not found")
    if booking.status != "requested":
        raise HTTPException(409, f"Booking is already {booking.status}")

    wallet = get_wallet(db, current_user.id)
    escrow = get_system_account(db, "escrow")
    deposit_hold = get_system_account(db, "deposit_hold")
    total = booking.rent_paise + booking.deposit_paise

    entries = [(wallet.id, -total), (escrow.id, booking.rent_paise)]
    if booking.deposit_paise > 0:
        entries.append((deposit_hold.id, booking.deposit_paise))

    try:
        post_transaction(
            db, "booking_payment", entries,
            idempotency_key=f"booking-payment:{booking.id}",
            booking_id=booking.id,
        )
        booking.status = "confirmed"
        db.commit()
    except LedgerError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Payment already processed")

    return {
        "booking_id": booking.id,
        "status": booking.status,
        "paid_rupees": total / 100,
        "wallet_balance_rupees": get_balance(db, wallet.id) / 100,
    }


@app.get("/bookings/mine")
def my_bookings(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    bookings = (
        db.query(Booking)
        .filter(Booking.renter_id == current_user.id)
        .order_by(Booking.id.desc())
        .all()
    )
    return [
        {
            "id": b.id, "item_id": b.item_id, "status": b.status,
            "start_date": b.start_date, "end_date": b.end_date,
            "rent_rupees": b.rent_paise / 100,
            "deposit_rupees": b.deposit_paise / 100,
        }
        for b in bookings
    ]