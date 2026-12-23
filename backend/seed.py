import random
from datetime import date, timedelta
from faker import Faker
from sqlalchemy import text
from database import SessionLocal
from models import User, Item, Booking, Account
from security import hash_password
from ledger import post_transaction, get_wallet, get_system_account

fake = Faker("en_IN")
random.seed(42)

# title, category, size, price per day (paise), deposit (paise)
CATALOG = [
    ("Black leather jacket", "outfit", "M", 12000, 50000),
    ("Denim stage jacket", "outfit", "L", 9000, 40000),
    ("Blazer, navy", "outfit", "M", 10000, 45000),
    ("Silk saree, maroon", "outfit", "Free", 15000, 60000),
    ("Kurta set, festive", "outfit", "S", 8000, 30000),
    ("Acoustic guitar", "instrument", None, 20000, 100000),
    ("Keyboard, 61 keys", "instrument", None, 18000, 80000),
    ("Cajon drum", "instrument", None, 8000, 30000),
    ("DSLR camera", "gadget", None, 30000, 200000),
    ("Tripod, adjustable", "gadget", None, 5000, 20000),
    ("Portable speaker", "gadget", None, 10000, 40000),
    ("Projector, mini", "gadget", None, 25000, 100000),
    ("Bridal jewellery set", "jewellery", None, 20000, 150000),
    ("Dandiya sticks, set of 10", "event", None, 3000, 10000),
    ("Folding table, party", "event", None, 6000, 20000),
]

AREAS = ["Mylapore", "Adyar", "T Nagar", "Guindy", "Anna Nagar", "Velachery"]
CENTER_LAT, CENTER_LNG = 13.0827, 80.2707  # central Chennai

db = SessionLocal()
db.execute(text(
    "TRUNCATE ledger_entries, ledger_transactions, accounts, "
    "bookings, items, users RESTART IDENTITY CASCADE"
))

mock_password_hash = hash_password("password123")
users = [
    User(name=fake.name(), email=f"user{i}@test.com",
         password_hash=mock_password_hash, phone=fake.phone_number(),
         is_verified=True)
    for i in range(1, 7)
]
db.add_all(users)
db.flush()  # this makes Postgres assign the ids

# System accounts and one wallet per user
for kind in ("escrow", "deposit_hold", "platform_revenue", "sandbox_funding"):
    db.add(Account(kind=kind))
for u in users:
    db.add(Account(user_id=u.id, kind="wallet"))
db.flush()

items = []
for title, cat, size, price, deposit in CATALOG:
    items.append(Item(
        owner_id=random.choice(users).id,
        title=title, category=cat, size=size,
        price_per_day_paise=price, deposit_paise=deposit,
        latitude=CENTER_LAT + random.uniform(-0.05, 0.05),
        longitude=CENTER_LNG + random.uniform(-0.05, 0.05),
        area=random.choice(AREAS),
    ))
db.add_all(items)
db.flush()

# Bookings: one per item for the first 6 items, so dates never overlap
today = date.today()
for i, item in enumerate(items[:6]):
    days = random.randint(1, 3)
    start = today + timedelta(days=3 + i * 2)
    renter = random.choice([u for u in users if u.id != item.owner_id])
    db.add(Booking(
        item_id=item.id, renter_id=renter.id,
        start_date=start, end_date=start + timedelta(days=days - 1),
        status="confirmed",
        rent_paise=item.price_per_day_paise * days,
        deposit_paise=item.deposit_paise,
    ))

# Sandbox money: Rs 5000 for every user, through the ledger
funding = get_system_account(db, "sandbox_funding")
for u in users:
    wallet = get_wallet(db, u.id)
    post_transaction(
        db, "sandbox_topup",
        [(funding.id, -500000), (wallet.id, 500000)],
        idempotency_key=f"seed-topup-{u.id}",
    )

db.commit()
db.close()
print("Seeded 6 users, 15 items, 6 bookings, 6 funded wallets")