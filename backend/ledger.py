from sqlalchemy import func
from sqlalchemy.orm import Session
from models import Account, LedgerTransaction, LedgerEntry


class LedgerError(Exception):
    pass


def get_balance(db: Session, account_id: int) -> int:
    total = (
        db.query(func.coalesce(func.sum(LedgerEntry.amount_paise), 0))
        .filter(LedgerEntry.account_id == account_id)
        .scalar()
    )
    return int(total)


def get_wallet(db: Session, user_id: int) -> Account:
    return db.query(Account).filter(
        Account.user_id == user_id, Account.kind == "wallet"
    ).one()


def get_system_account(db: Session, kind: str) -> Account:
    return db.query(Account).filter(
        Account.kind == kind, Account.user_id.is_(None)
    ).one()


def post_transaction(db: Session, kind: str, entries: list[tuple[int, int]],
                     idempotency_key: str, booking_id: int | None = None):
    """
    entries: list of (account_id, amount_paise).
    Positive adds money to an account, negative removes it.
    Returns (transaction, created). created is False if this key was already used.
    The caller commits.
    """
    # 1. Idempotency: same key again means return the original, do nothing.
    existing = db.query(LedgerTransaction).filter(
        LedgerTransaction.idempotency_key == idempotency_key
    ).first()
    if existing:
        return existing, False

    # 2. Double-entry rule: entries must add up to zero.
    if sum(amount for _, amount in entries) != 0:
        raise LedgerError("Entries must add up to zero")

    # 3. Lock the accounts (in id order, to avoid deadlocks) so two
    #    simultaneous payments cannot both spend the same money.
    account_ids = sorted({account_id for account_id, _ in entries})
    accounts = (
        db.query(Account)
        .filter(Account.id.in_(account_ids))
        .order_by(Account.id)
        .with_for_update()
        .all()
    )

    # 4. A user's wallet can never go below zero.
    for account in accounts:
        if account.kind == "wallet":
            change = sum(a for acc_id, a in entries if acc_id == account.id)
            if get_balance(db, account.id) + change < 0:
                raise LedgerError("Insufficient wallet balance")

    # 5. Write the transaction and its entries together.
    tx = LedgerTransaction(kind=kind, booking_id=booking_id, idempotency_key=idempotency_key)
    db.add(tx)
    db.flush()
    for account_id, amount in entries:
        db.add(LedgerEntry(transaction_id=tx.id, account_id=account_id, amount_paise=amount))
    db.flush()
    return tx, True