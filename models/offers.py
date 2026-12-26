"""Dated offers (specials and bundles) synced from BackOfficePro.

Kept in the local database so they survive a restart while BackOfficePro is
unreachable. The till applies the dates itself.
"""
import json
from datetime import date

from database.connection import get_connection


def save(kind: str, offers: list) -> None:
    """kind: 'specials' or 'bundles'."""
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (f"{kind}_cache", json.dumps(offers)))
        conn.commit()
    finally:
        conn.close()


def load(kind: str) -> list:
    conn = get_connection()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (f"{kind}_cache",)).fetchone()
    finally:
        conn.close()
    return json.loads(row['value']) if row and row['value'] else []


def is_current(offer: dict, today: date | None = None) -> bool:
    """Both dates are inclusive; a missing date means no limit."""
    day = (today or date.today()).isoformat()
    return ((offer.get('start_date') or day) <= day <= (offer.get('end_date') or day))


def special_price(specials: list, barcode: str, today: date | None = None) -> float | None:
    """Today's special price for a product, or None."""
    prices = [float(item['price'])
              for s in specials if is_current(s, today)
              for item in s['items'] if item['barcode'] == barcode]
    return min(prices) if prices else None
