"""sold_at in the BackOfficePro sale payload (feeds BackOfficePro's hourly report)."""
import re
from datetime import datetime, timezone

from views.pos_screen import POSScreen

BASE = {'reference': 'R', 'sale_date': '2026-10-05', 'operator': 'o', 'payment_method': 'CASH',
        'subtotal': 1, 'gst_amount': 0.1, 'total': 1.1, 'items': []}


def test_created_at_utc_converted_to_local():
    txn = dict(BASE, created_at="2026-10-05 03:30:00")
    got = POSScreen._sale_sync_payload(txn)['sold_at']
    expect = datetime(2026, 10, 5, 3, 30, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    assert got == expect


def test_missing_created_at_uses_now():
    got = POSScreen._sale_sync_payload(dict(BASE))['sold_at']
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", got)


def test_garbage_created_at_falls_back():
    got = POSScreen._sale_sync_payload(dict(BASE, created_at="nonsense"))['sold_at']
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", got)


def test_iso_t_separator_is_read_not_replaced_by_now():
    txn = dict(BASE, created_at="2026-10-05T03:30:00")
    expect = datetime(2026, 10, 5, 3, 30, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    assert POSScreen._sale_sync_payload(txn)['sold_at'] == expect


def test_delayed_sync_sends_the_time_the_sale_was_rung_up(qtbot, test_db, monkeypatch):
    """A sale that sat in the offline queue keeps its own time, not the retry time."""
    from datetime import timedelta
    from unittest.mock import patch
    import api.backoffice_client as bop
    import models.transaction as txn_model
    from database.connection import get_connection

    sale = txn_model.create(
        "alice", None,
        [{'barcode': '123', 'description': 'Milk', 'qty': 1,
          'unit_price': 3.5, 'tax_rate': 10.0, 'line_total': 3.5}],
        "CASH", 3.5, 3.5, 0.0)
    rung_up = (datetime.now(timezone.utc) - timedelta(hours=3)).replace(microsecond=0)
    conn = get_connection()
    conn.execute("UPDATE transactions SET created_at=? WHERE id=?",
                 (rung_up.strftime("%Y-%m-%d %H:%M:%S"), sale['id']))
    conn.commit()
    conn.close()

    sent = []
    monkeypatch.setattr(bop, 'post_sale', lambda data: sent.append(data) or {'ok': True})
    with patch.object(bop, 'sync_product_cache', return_value=0), \
         patch.object(bop, 'get_store_info', return_value=None), \
         patch.object(bop, 'fetch_bundles', return_value=None), \
         patch.object(bop, 'fetch_specials', return_value=None), \
         patch.object(bop, 'check_health', return_value=False):
        from views.pos_screen import POSScreen
        screen = POSScreen(operator={'id': 1, 'username': 'alice', 'full_name': 'Alice'})
        qtbot.addWidget(screen)
        screen._flush_sync_queue()

    # (the screen may also flush on start-up, so allow more than one send)
    assert sent and {d['reference'] for d in sent} == {sale['reference']}
    assert {d['sold_at'] for d in sent} == {rung_up.astimezone().strftime("%Y-%m-%d %H:%M:%S")}
