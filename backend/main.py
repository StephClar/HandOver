from datetime import date
from fastapi import FastAPI, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text, and_, exists
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from database import engine, get_db
from models import Item, Booking, User

app = FastAPI(title="HandOver")


@app.get("/health")
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}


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


class BookingRequest(BaseModel):
    item_id: int
    renter_id: int   # temporary: login will replace this later
    start_date: date
    end_date: date


@app.post("/bookings", status_code=201)
def create_booking(req: BookingRequest, db: Session = Depends(get_db)):
    if req.end_date < req.start_date:
        raise HTTPException(400, "End date must not be before start date")

    item = db.get(Item, req.item_id)
    if not item or not item.is_active:
        raise HTTPException(404, "Item not found")
    if not db.get(User, req.renter_id):
        raise HTTPException(404, "Renter not found")
    if item.owner_id == req.renter_id:
        raise HTTPException(400, "You cannot book your own item")

    days = (req.end_date - req.start_date).days + 1
    booking = Booking(
        item_id=item.id,
        renter_id=req.renter_id,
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