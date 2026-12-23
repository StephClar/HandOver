from datetime import date, datetime, timezone
from geo import distance_km, delivery_fee_paise, demo_travel_seconds, MAX_DELIVERY_KM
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
    fulfilment: str = Field(default="pickup", pattern="^(pickup|delivery)$")
    delivery_lat: float | None = None
    delivery_lng: float | None = None


@app.get("/delivery/quote")
def delivery_quote(
    item_id: int, lat: float, lng: float, db: Session = Depends(get_db),
):
    item = db.get(Item, item_id)
    if not item:
        raise HTTPException(404, "Item not found")
    km = distance_km(item.latitude, item.longitude, lat, lng)
    return {
        "distance_km": round(km, 1),
        "available": km <= MAX_DELIVERY_KM,
        "fee_rupees": delivery_fee_paise(km) / 100,
    }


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

    fee = 0
    if req.fulfilment == "delivery":
        if req.delivery_lat is None or req.delivery_lng is None:
            raise HTTPException(400, "Choose a delivery location on the map")
        km = distance_km(item.latitude, item.longitude, req.delivery_lat, req.delivery_lng)
        if km > MAX_DELIVERY_KM:
            raise HTTPException(400, f"Delivery is limited to {MAX_DELIVERY_KM} km in this demo")
        fee = delivery_fee_paise(km)

    days = (req.end_date - req.start_date).days + 1
    booking = Booking(
        item_id=item.id,
        renter_id=current_user.id,
        start_date=req.start_date,
        end_date=req.end_date,
        status="requested",
        rent_paise=item.price_per_day_paise * days,
        deposit_paise=item.deposit_paise,
        fulfilment=req.fulfilment,
        delivery_lat=req.delivery_lat if req.fulfilment == "delivery" else None,
        delivery_lng=req.delivery_lng if req.fulfilment == "delivery" else None,
        delivery_fee_paise=fee,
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
        "fulfilment": booking.fulfilment,
        "rent_rupees": booking.rent_paise / 100,
        "deposit_rupees": booking.deposit_paise / 100,
        "delivery_fee_rupees": booking.delivery_fee_paise / 100,
        "total_rupees": (booking.rent_paise + booking.deposit_paise + booking.delivery_fee_paise) / 100,
    }


@app.post("/bookings/{booking_id}/pay")
def pay_booking(
    booking_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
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
    revenue = get_system_account(db, "platform_revenue")
    total = booking.rent_paise + booking.deposit_paise + booking.delivery_fee_paise

    entries = [(wallet.id, -total), (escrow.id, booking.rent_paise)]
    if booking.deposit_paise > 0:
        entries.append((deposit_hold.id, booking.deposit_paise))
    if booking.delivery_fee_paise > 0:
        entries.append((revenue.id, booking.delivery_fee_paise))

    try:
        post_transaction(
            db, "booking_payment", entries,
            idempotency_key=f"booking-payment:{booking.id}",
            booking_id=booking.id,
        )
        booking.status = "confirmed"
        if booking.fulfilment == "delivery":
            item = db.get(Item, booking.item_id)
            km = distance_km(item.latitude, item.longitude,
                             booking.delivery_lat, booking.delivery_lng)
            booking.dispatched_at = datetime.now(timezone.utc)
            booking.delivery_seconds = demo_travel_seconds(km)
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
        "delivery_started": booking.dispatched_at is not None,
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

@app.get("/bookings/{booking_id}/tracking")
def tracking(
    booking_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    booking = db.get(Booking, booking_id)
    if not booking or booking.renter_id != current_user.id:
        raise HTTPException(404, "Booking not found")
    if booking.fulfilment != "delivery" or booking.dispatched_at is None:
        raise HTTPException(400, "This booking has no delivery in progress")

    item = db.get(Item, booking.item_id)
    dispatched = booking.dispatched_at
    if dispatched.tzinfo is None:
        dispatched = dispatched.replace(tzinfo=timezone.utc)

    elapsed = (datetime.now(timezone.utc) - dispatched).total_seconds()
    progress = min(max(elapsed / booking.delivery_seconds, 0.0), 1.0)

    if progress >= 1:
        stage = "Arrived"
    elif progress < 0.1:
        stage = "Rider picked up your item"
    else:
        stage = "On the way"

    return {
        "stage": stage,
        "progress": round(progress, 3),
        "remaining_seconds": max(int(booking.delivery_seconds - elapsed), 0),
        "start": {"lat": item.latitude, "lng": item.longitude},
        "end": {"lat": booking.delivery_lat, "lng": booking.delivery_lng},
        "rider": {
            "lat": item.latitude + (booking.delivery_lat - item.latitude) * progress,
            "lng": item.longitude + (booking.delivery_lng - item.longitude) * progress,
        },
        "simulated": True,
    }


@app.post("/bookings/{booking_id}/received")
def mark_received(
    booking_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    booking = (
        db.query(Booking).filter(Booking.id == booking_id).with_for_update().first()
    )
    if not booking or booking.renter_id != current_user.id:
        raise HTTPException(404, "Booking not found")
    if booking.status != "confirmed":
        raise HTTPException(409, f"Booking is {booking.status}")
    if booking.fulfilment == "delivery":
        elapsed = (datetime.now(timezone.utc) - booking.dispatched_at).total_seconds()
        if elapsed < booking.delivery_seconds:
            raise HTTPException(409, "Your item hasn't arrived yet")
    booking.status = "handed_over"
    db.commit()
    return {"booking_id": booking.id, "status": booking.status}