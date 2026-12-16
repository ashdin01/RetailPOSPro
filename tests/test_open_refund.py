"""Refunds without a receipt: model, sync, EFTPOS and the till dialog."""
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QDialog, QMessageBox

import hardware.eftpos as eftpos
import models.transaction as txn_model
import views.open_refund_dialog as ord_
import views.pos_screen as ps

LINE = {'barcode': '0200069', 'description': 'Half Cantaloupe', 'qty': 1,
        'unit_price': 3.95, 'tax_rate': 0.0}
Result = eftpos.EFTPOSResult
YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No


def _make(method='CASH', restock=True):
    return txn_model.create_refund('sam', None, None, [dict(LINE)], payment_method=method,
                                   reason='Poor quality', restock=restock)


class TestModel:
    @pytest.mark.parametrize('method', ['CASH', 'EFTPOS'])
    def test_saved_negative_with_method_and_reason(self, test_db, method):
        _make(method)
        row = txn_model.get_pending_sync()[0]
        assert (row['payment_method'], row['total']) == (method, -3.95)
        assert (row['refund_reason'], row['refund_restock']) == ('Poor quality', 1)
        assert row['refund_of_reference'] is None

    @pytest.mark.parametrize('kwargs', [
        {'reason': None, 'restock': True}, {'reason': 'Other', 'restock': None},
        {'reason': 'Other', 'restock': True, 'payment_method': 'ACCOUNT'},
    ])
    def test_incomplete_is_rejected(self, test_db, kwargs):
        with pytest.raises(ValueError):
            txn_model.create_refund('sam', None, None, [dict(LINE)], **kwargs)


class TestSync:
    @pytest.mark.parametrize('restock', [True, False])
    def test_goes_to_the_open_refund_endpoint(self, test_db, restock):
        _make('EFTPOS', restock)
        with patch.object(ps.bop, 'post_open_refund', return_value={'ok': True}) as post, \
             patch.object(ps.bop, 'post_refund') as linked:
            ps.POSScreen._flush_sync_queue(MagicMock(
                _open_refund_sync_payload=ps.POSScreen._open_refund_sync_payload))
        linked.assert_not_called()
        body = post.call_args[0][0]
        assert 'original_reference' not in body
        assert (body['payment_method'], body['reason'], body['restock']) == \
               ('EFTPOS', 'Poor quality', restock)
        assert body['total'] == 3.95 and body['lines'][0]['qty'] == 1
        assert txn_model.get_pending_sync() == []

    def test_client_success(self, test_db):
        from api import backoffice_client as bop
        with patch.object(bop.requests, 'post') as post:
            post.return_value = MagicMock(status_code=200, json=lambda: {'ok': True})
            assert bop.post_open_refund({}) == {'ok': True}
        assert post.call_args[0][0].endswith('/api/v1/pos/open-refund')

    def test_client_failures(self, test_db):
        from api import backoffice_client as bop
        with patch.object(bop.requests, 'post', return_value=MagicMock(status_code=404, text='')):
            assert bop.post_open_refund({}) is None
        with patch.object(bop.requests, 'post', side_effect=OSError('down')):
            assert bop.post_open_refund({}) is None


class TestTerminal:
    @pytest.fixture
    def settings(self, monkeypatch):
        s = {}
        monkeypatch.setattr(eftpos, '_settings', lambda: s)
        return s

    def test_manual(self, settings):
        settings['eftpos_protocol'] = 'manual'
        assert eftpos.process_refund(395).status == 'manual_required'

    def test_unknown_protocol(self, settings):
        settings['eftpos_protocol'] = 'pigeon'
        assert eftpos.process_refund(395).error

    def test_linkly_sends_a_refund_not_a_purchase(self, settings, monkeypatch):
        settings['eftpos_protocol'] = 'linkly'
        monkeypatch.setattr(eftpos.time, 'sleep', lambda s: None)
        monkeypatch.setattr(eftpos._LinklyClient, '_authenticate', lambda self: ('sid', 'tok'))
        with patch.object(eftpos.requests, 'post') as post, \
             patch.object(eftpos.requests, 'get') as get:
            get.return_value.json.return_value = {'Response': {'Success': True}}
            assert eftpos.process_refund(395, 'abc').approved
        req = post.call_args[1]['json']['Request']
        assert (req['TxnType'], req['AmtPurchase']) == ('R', 395)


@pytest.fixture
def dlg(qtbot, test_db, monkeypatch):
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: YES)
    for name in ('information', 'warning', 'critical'):
        monkeypatch.setattr(QMessageBox, name, MagicMock())
    monkeypatch.setattr(ord_.printer, 'print_receipt', MagicMock())
    monkeypatch.setattr(ord_.drawer, 'open_drawer', MagicMock())
    d = ord_.OpenRefundDialog([dict(LINE)], operator='sam')
    qtbot.addWidget(d)
    return d


def _ready(d, restock=True):
    d._reason_btns['Poor quality'].click()
    (d._shelf_btn if restock else d._bin_btn).click()


def _terminal(monkeypatch, result, accepted):
    fake = MagicMock()
    fake.return_value.exec.return_value = (
        QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected)
    fake.return_value.get_result.return_value = result
    monkeypatch.setattr(ps, '_EFTPOSDialog', fake)
    return fake


class TestDialog:
    def test_needs_both_a_reason_and_a_stock_choice(self, dlg):
        assert not dlg._cash_btn.isEnabled()
        dlg._reason_btns['Damaged'].click()
        assert not dlg._cash_btn.isEnabled()
        dlg._bin_btn.click()
        assert dlg._cash_btn.isEnabled() and dlg._eftpos_btn.isEnabled()

    def test_cash_records_and_opens_drawer(self, dlg):
        _ready(dlg, restock=False)
        dlg._refund('CASH')
        row = txn_model.get_pending_sync()[0]
        assert (row['payment_method'], row['total'], row['refund_restock']) == ('CASH', -3.95, 0)
        ord_.drawer.open_drawer.assert_called_once()
        assert dlg.result() == QDialog.DialogCode.Accepted

    def test_saying_no_to_the_confirmation_does_nothing(self, dlg, monkeypatch):
        _ready(dlg)
        monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: NO)
        dlg._refund('CASH')
        assert txn_model.get_pending_sync() == []

    def test_eftpos_approved(self, dlg, monkeypatch):
        _ready(dlg)
        fake = _terminal(monkeypatch, Result(Result.APPROVED), True)
        dlg._refund('EFTPOS')
        assert fake.call_args[1]['refund'] is True
        assert txn_model.get_pending_sync()[0]['payment_method'] == 'EFTPOS'
        ord_.drawer.open_drawer.assert_not_called()

    @pytest.mark.parametrize('status', [Result.DECLINED, Result.CANCELLED])
    def test_eftpos_not_approved_records_nothing(self, dlg, monkeypatch, status):
        _ready(dlg)
        _terminal(monkeypatch, Result(status), False)
        dlg._refund('EFTPOS')
        assert txn_model.get_pending_sync() == []

    @pytest.mark.parametrize('answer,recorded', [(YES, 1), (NO, 0)])
    def test_eftpos_no_answer_asks_staff(self, dlg, monkeypatch, answer, recorded):
        _ready(dlg)
        _terminal(monkeypatch, Result(Result.ERROR, message='timed out'), False)
        answers = iter([YES, answer])
        monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: next(answers))
        dlg._refund('EFTPOS')
        assert len(txn_model.get_pending_sync()) == recorded

    @pytest.mark.parametrize('method,phrase', [
        ('CASH', "don't hand over any cash"), ('EFTPOS', 'WAS refunded'),
    ])
    def test_recording_failure_tells_staff_where_the_money_is(
            self, dlg, monkeypatch, method, phrase):
        _ready(dlg)
        _terminal(monkeypatch, Result(Result.APPROVED), True)
        monkeypatch.setattr(txn_model, 'create_refund', MagicMock(side_effect=OSError('disk')))
        dlg._refund(method)
        assert phrase in QMessageBox.critical.call_args[0][2]

    @pytest.mark.parametrize('accepted,price', [(True, 2.50), (False, 3.95)])
    def test_change_price(self, dlg, monkeypatch, accepted, price):
        fake = MagicMock()
        fake.return_value.exec.return_value = (
            QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected)
        fake.return_value.accepted_price = 2.50
        monkeypatch.setattr(ps, '_PriceChangeDialog', fake)
        dlg._price_btns[0].click()
        assert dlg._total() == price


class TestTerminalDialog:
    def test_refund_cannot_be_dismissed_while_with_the_terminal(self, qtbot, monkeypatch):
        monkeypatch.setattr(eftpos, 'get_protocol', lambda: 'linkly')
        monkeypatch.setattr(ps._EFTPOSDialog, '_start', lambda self: None)
        d = ps._EFTPOSDialog(3.95, 'x', refund=True)
        qtbot.addWidget(d)
        d.show()
        d.reject()
        assert d.isVisible()
        d._result = Result(Result.DECLINED)
        d.reject()
        assert not d.isVisible()


class TestTillButton:
    def _till(self, basket):
        till = MagicMock()
        till._basket = basket
        till._operator = {'username': 'sam'}
        return till

    @pytest.mark.parametrize('basket,message', [
        ([], 'type its PLU'),
        ([dict(LINE), {'is_bundle_discount': True}], 'bundle deal'),
    ])
    def test_blocked(self, monkeypatch, basket, message):
        info = MagicMock()
        monkeypatch.setattr(QMessageBox, 'information', info)
        ps.POSScreen._open_refund_without_receipt(self._till(basket))
        assert message in info.call_args[0][2]

    @pytest.mark.parametrize('accepted,left', [(True, 0), (False, 1)])
    def test_basket_clears_only_after_a_refund(self, monkeypatch, accepted, left):
        fake = MagicMock()
        fake.return_value.exec.return_value = (
            QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected)
        monkeypatch.setattr(ord_, 'OpenRefundDialog', fake)
        till = self._till([dict(LINE)])
        with patch.object(ps.threading, 'Thread'):
            ps.POSScreen._open_refund_without_receipt(till)
        assert len(till._basket) == left
