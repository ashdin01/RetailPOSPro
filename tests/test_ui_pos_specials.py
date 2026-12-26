"""Specials and dated bundles on the till."""
from datetime import date, timedelta
from unittest.mock import patch, MagicMock

import pytest

import api.backoffice_client as bop
import models.offers as offers
import models.transaction as txn_model

TODAY = date.today()
DAY = timedelta(days=1)

RINGS = {'barcode': 'R1', 'description': 'Aniseed Rings', 'sell_price': 4.95, 'tax_rate': 0.0}
CIDER = {'barcode': 'C1', 'description': 'Cider', 'sell_price': 8.00, 'tax_rate': 10.0}


def _special(price=3.47, start=TODAY, end=TODAY, barcode='R1'):
    return {'id': 1, 'name': 'Sale', 'start_date': start.isoformat(), 'end_date': end.isoformat(),
            'items': [{'barcode': barcode, 'price': price}]}


def _bundle(start=None, end=None):
    return {'id': 7, 'name': '3 for $10', 'required_qty': 3, 'price': 10.0,
            'start_date': start and start.isoformat(), 'end_date': end and end.isoformat(),
            'eligible': [{'barcode': 'R1', 'unit_qty': 1}, {'barcode': 'C1', 'unit_qty': 1}]}


@pytest.fixture(autouse=True)
def _no_http():
    with patch.object(bop, 'sync_product_cache', return_value=0), \
         patch.object(bop, 'get_store_info', return_value=None), \
         patch.object(bop, 'fetch_bundles', return_value=None), \
         patch.object(bop, 'fetch_specials', return_value=None), \
         patch.object(bop, 'check_health', return_value=False):
        yield


@pytest.fixture()
def make_screen(qtbot, test_db):
    def _make():
        from views.pos_screen import POSScreen
        widget = POSScreen(operator={'id': 1, 'username': 'alice', 'full_name': 'Alice'})
        qtbot.addWidget(widget)
        return widget
    return _make


def _discounts(screen):
    return [i for i in screen._basket if i.get('is_bundle_discount')]


class TestSpecials:
    @pytest.mark.parametrize('start,end,price', [
        (TODAY, TODAY, 3.47),
        (TODAY + DAY, TODAY + 2 * DAY, 4.95),
        (TODAY - 2 * DAY, TODAY - DAY, 4.95),
    ])
    def test_price_follows_the_dates(self, make_screen, start, end, price):
        screen = make_screen()
        screen._specials = [_special(start=start, end=end)]
        screen._add_to_basket(RINGS, 2)
        assert screen._basket[0]['unit_price'] == price
        assert ('normal_price' in screen._basket[0]) == (price < 4.95)

    def test_dearer_special_is_ignored(self, make_screen):
        screen = make_screen()
        screen._specials = [_special(price=6.00)]
        screen._add_to_basket(RINGS, 1)
        assert screen._basket[0]['unit_price'] == 4.95

    def test_saved_specials_apply_after_a_restart_offline(self, make_screen):
        offers.save('specials', [_special()])
        screen = make_screen()
        screen._add_to_basket(RINGS, 1)
        assert screen._basket[0]['unit_price'] == 3.47

    def test_price_label_still_comes_to_the_printed_price(self, make_screen):
        screen = make_screen()
        screen._specials = [_special(price=10.0)]
        product = {**RINGS, 'sell_price': 20.0}
        with patch('views.pos_screen.decode_scale_label',
                   return_value={'plu': '1', 'weight_kg': None, 'price': 5.0}), \
             patch('models.product.get_by_plu', return_value=product):
            screen._lookup_and_add('2000001005000')
        assert screen._basket[0]['qty'] == 0.5


class TestBundles:
    def test_out_of_date_bundle_is_ignored(self, make_screen):
        screen = make_screen()
        screen._bundles = [_bundle(start=TODAY + DAY, end=TODAY + DAY)]
        screen._add_to_basket(CIDER, 3)
        assert _discounts(screen) == []

    def test_gst_free_deal_takes_off_no_gst(self, make_screen):
        screen = make_screen()
        screen._bundles = [_bundle()]
        screen._add_to_basket({**RINGS, 'sell_price': 4.0}, 3)
        discount, = _discounts(screen)
        assert (discount['unit_price'], discount['tax_rate']) == (-2.0, 0.0)

    def test_mixed_deal_splits_the_discount_by_value(self, make_screen):
        screen = make_screen()
        screen._bundles = [_bundle()]
        screen._add_to_basket(RINGS, 1)
        screen._add_to_basket(CIDER, 2)
        shares = {i['tax_rate']: i['unit_price'] for i in _discounts(screen)}
        assert round(sum(shares.values()), 2) == -10.95      # 10.00 - 20.95
        assert shares[10.0] == -8.36                          # 10.95 x 16.00 / 20.95
        assert shares[0.0] == -2.59
        txn = txn_model.create('alice', None, screen._basket, 'CASH', 10.0, 10.0, 0.0)
        assert txn['gst_amount'] == round((16.00 - 8.36) / 11, 2)


def test_receipt_shows_the_saving(test_db):
    import hardware.printer as printer
    client = MagicMock()
    with patch.object(printer, 'is_enabled', return_value=True), \
         patch.object(printer, 'get_protocol', return_value='escpos'), \
         patch.object(printer, 'get_escpos_client', return_value=client):
        printer.print_receipt({'reference': 'X', 'total': 6.94, 'items': [
            {'description': 'Aniseed Rings', 'qty': 2, 'unit_price': 3.47, 'normal_price': 4.95}]})
    printed = ''.join(c.args[0] for c in client.text.call_args_list)
    assert 'was 4.95 ea, saved 2.96' in printed


def test_bundle_discount_is_shared_across_its_lines(make_screen):
    screen = make_screen()
    screen._bundles = [_bundle()]
    screen._add_to_basket(RINGS, 1)
    screen._add_to_basket(CIDER, 2)
    rings, cider = [i for i in screen._basket if not i.get('is_bundle_discount')]
    assert (rings['discount'], cider['discount']) == (2.59, 8.36)
    screen._basket.remove(cider)
    screen._refresh_basket_table()
    assert 'discount' not in screen._basket[0]
