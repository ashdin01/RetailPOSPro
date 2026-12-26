"""
Widget tests for views/refund_dialog.py — the "Refund" flow opened from a
SALE's TransactionDetailDialog. Cash only; per-line qty is capped locally at
what get_refunded_qty_by_barcode says remains un-refunded.
"""
import pytest
from unittest.mock import patch, MagicMock
from PyQt6.QtWidgets import QApplication, QMessageBox, QDialog

import hardware.printer as printer
import hardware.drawer as drawer
import models.transaction as txn_model
from views.refund_dialog import RefundDialog

_TWO_LINES = [
    {'barcode': '111', 'description': 'Milk', 'qty': 2,
     'unit_price': 3.5, 'tax_rate': 10.0, 'line_total': 7.0},
    {'barcode': '222', 'description': 'Bread', 'qty': 1,
     'unit_price': 4.0, 'tax_rate': 10.0, 'line_total': 4.0},
]


@pytest.fixture()
def sale(test_db):
    return txn_model.create("alice", None, _TWO_LINES, "CASH", 11.0, 11.0, 0.0)


@pytest.fixture(autouse=True)
def _no_real_printing(monkeypatch):
    monkeypatch.setattr(printer, 'print_receipt', lambda txn: None)


class TestRefundDialogBuild:
    def test_shows_one_row_per_refundable_line(self, qtbot, sale):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        assert dlg._table.rowCount() == 2

    def test_default_qty_is_full_remaining(self, qtbot, sale):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        assert dlg._qty_values[0] == pytest.approx(2.0)
        assert dlg._qty_values[1] == pytest.approx(1.0)
        assert dlg._qty_labels[0].text() == "2"
        assert dlg._qty_labels[1].text() == "1"

    def test_plus_tap_capped_at_remaining_and_disables_itself(self, qtbot, sale):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        # Already at the full remaining (2) by default — plus must be disabled,
        # and a further tap (however triggered) must never exceed it.
        assert not dlg._plus_btns[0].isEnabled()
        dlg._change_qty(0, 999)
        assert dlg._qty_values[0] == pytest.approx(2.0)

    def test_minus_tap_floors_at_zero_and_disables_itself(self, qtbot, sale):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        dlg._change_qty(0, -999)
        assert dlg._qty_values[0] == pytest.approx(0.0)
        assert dlg._qty_labels[0].text() == "0"
        assert not dlg._minus_btns[0].isEnabled()

    def test_minus_then_plus_button_click_round_trips(self, qtbot, sale):
        """End-to-end through the actual buttons, not just _change_qty(),
        since that's what a finger taps on the real screen."""
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        dlg._minus_btns[0].click()
        assert dlg._qty_values[0] == pytest.approx(1.0)
        assert dlg._qty_labels[0].text() == "1"
        dlg._plus_btns[0].click()
        assert dlg._qty_values[0] == pytest.approx(2.0)

    def test_whole_qty_line_steps_by_one(self, qtbot, sale):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        assert dlg._step_for(dlg._refundable[0]) == 1.0

    def test_fractional_remaining_steps_by_tenth(self, qtbot, test_db):
        weighted_sale = txn_model.create(
            "alice", None,
            [{'barcode': '333', 'description': 'Grapes', 'qty': 0.732,
              'unit_price': 8.0, 'tax_rate': 10.0, 'line_total': 5.86}],
            "CASH", 5.86, 5.86, 0.0,
        )
        dlg = RefundDialog(weighted_sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        assert dlg._step_for(dlg._refundable[0]) == 0.1
        dlg._minus_btns[0].click()
        assert dlg._qty_values[0] == pytest.approx(0.632)

    def test_already_refunded_line_excluded_from_table(self, qtbot, sale):
        txn_model.create_refund("alice", None, sale['reference'], [_TWO_LINES[0]])  # refunds the Milk line fully
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        assert dlg._table.rowCount() == 1
        assert dlg._refundable[0]['barcode'] == '222'

    def test_nothing_refundable_disables_confirm(self, qtbot, sale):
        txn_model.create_refund("alice", None, sale['reference'], _TWO_LINES)  # refund everything
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        from PyQt6.QtWidgets import QPushButton
        confirm_btn = next(b for b in dlg.findChildren(QPushButton) if b.text() == 'Confirm Refund')
        assert not confirm_btn.isEnabled()


class TestRefundDialogConfirm:
    def test_confirm_with_zero_qty_shows_warning_and_does_not_create_refund(self, qtbot, sale, monkeypatch):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        for r in dlg._qty_values:
            dlg._change_qty(r, -999)
        warned = []
        monkeypatch.setattr(QMessageBox, 'warning', lambda *a, **k: warned.append(a))
        dlg._confirm()
        assert len(warned) == 1
        assert txn_model.get_refunded_qty_by_barcode(sale['reference']) == {}

    def test_confirm_declined_does_not_create_refund(self, qtbot, sale, monkeypatch):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        monkeypatch.setattr(QMessageBox, 'question',
                             lambda *a, **k: QMessageBox.StandardButton.No)
        dlg._confirm()
        assert txn_model.get_refunded_qty_by_barcode(sale['reference']) == {}

    def test_confirm_accepted_creates_refund_and_accepts_dialog(self, qtbot, sale, monkeypatch):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        monkeypatch.setattr(QMessageBox, 'question',
                             lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, 'information', lambda *a, **k: None)

        with patch.object(dlg, 'accept') as mock_accept:
            dlg._confirm()
        mock_accept.assert_called_once()

        refunded = txn_model.get_refunded_qty_by_barcode(sale['reference'])
        assert refunded['111'] == pytest.approx(2.0)
        assert refunded['222'] == pytest.approx(1.0)

    def test_partial_qty_selection_only_refunds_that_amount(self, qtbot, sale, monkeypatch):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        dlg._change_qty(0, -1)      # only 1 of the 2 Milk
        dlg._change_qty(1, -999)    # none of the Bread
        monkeypatch.setattr(QMessageBox, 'question',
                             lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, 'information', lambda *a, **k: None)
        dlg._confirm()

        refunded = txn_model.get_refunded_qty_by_barcode(sale['reference'])
        assert refunded['111'] == pytest.approx(1.0)
        assert '222' not in refunded

    def test_confirm_prints_receipt(self, qtbot, sale, monkeypatch):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        monkeypatch.setattr(QMessageBox, 'question',
                             lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, 'information', lambda *a, **k: None)
        printed = []
        monkeypatch.setattr(printer, 'print_receipt', lambda txn: printed.append(txn))
        dlg._confirm()
        assert len(printed) == 1
        assert printed[0]['transaction_type'] == 'REFUND'

    def test_create_refund_exception_shows_warning_and_does_not_accept(self, qtbot, sale, monkeypatch):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        monkeypatch.setattr(QMessageBox, 'question',
                             lambda *a, **k: QMessageBox.StandardButton.Yes)
        warned = []
        monkeypatch.setattr(QMessageBox, 'warning', lambda *a, **k: warned.append(a))
        monkeypatch.setattr(
            txn_model, 'create_refund',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db boom')),
        )
        with patch.object(dlg, 'accept') as mock_accept:
            dlg._confirm()
        mock_accept.assert_not_called()
        assert len(warned) == 1

    def test_confirm_opens_cash_drawer(self, qtbot, sale, monkeypatch):
        """Refunds are always cash (see models.transaction.create_refund) —
        staff need the drawer open to hand cash back to the customer."""
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        monkeypatch.setattr(QMessageBox, 'question',
                             lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, 'information', lambda *a, **k: None)
        opened = []
        monkeypatch.setattr(drawer, 'open_drawer', lambda: opened.append(True))
        dlg._confirm()
        assert opened == [True]

    def test_declined_confirm_does_not_open_drawer(self, qtbot, sale, monkeypatch):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        monkeypatch.setattr(QMessageBox, 'question',
                             lambda *a, **k: QMessageBox.StandardButton.No)
        opened = []
        monkeypatch.setattr(drawer, 'open_drawer', lambda: opened.append(True))
        dlg._confirm()
        assert opened == []

    def test_failed_refund_does_not_open_drawer(self, qtbot, sale, monkeypatch):
        dlg = RefundDialog(sale, operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        monkeypatch.setattr(QMessageBox, 'question',
                             lambda *a, **k: QMessageBox.StandardButton.Yes)
        monkeypatch.setattr(QMessageBox, 'warning', lambda *a, **k: None)
        monkeypatch.setattr(
            txn_model, 'create_refund',
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db boom')),
        )
        opened = []
        monkeypatch.setattr(drawer, 'open_drawer', lambda: opened.append(True))
        dlg._confirm()
        assert opened == []


class TestMultiBuyRefunds:
    """3 for $10 on a $4.00 item: each unit cost $3.33, not $4.00."""

    def _sale(self):
        lines = [
            {'barcode': '111', 'description': 'Rings', 'qty': 3, 'unit_price': 4.0,
             'tax_rate': 0.0, 'line_total': 12.0, 'discount': 2.0},
            {'barcode': 'BUNDLE-DISCOUNT', 'description': '3 for $10', 'qty': 1,
             'unit_price': -2.0, 'tax_rate': 0.0, 'line_total': -2.0},
        ]
        return txn_model.create("alice", None, lines, "CASH", 10.0, 10.0, 0.0)

    def _refund(self, sale, qty):
        line, = txn_model.get_refundable_lines(sale)
        total = round(line['paid_left'] * qty / line['remaining'], 2)
        txn_model.create_refund("alice", None, sale['reference'], [
            {**line, 'qty': qty, 'line_total': total}])
        return total

    def test_discount_line_is_not_offered(self, qtbot, test_db):
        dlg = RefundDialog(self._sale(), operator='alice', shift_id=None)
        qtbot.addWidget(dlg)
        assert dlg._table.rowCount() == 1
        assert dlg._selected_lines()[0]['line_total'] == 10.0

    def test_one_at_a_time_adds_up_to_what_was_paid(self, test_db):
        sale = self._sale()
        refunds = [self._refund(sale, 1) for _ in range(3)]
        assert refunds[0] == 3.33
        assert round(sum(refunds), 2) == 10.0
        assert txn_model.get_refundable_lines(sale) == []

    def test_sale_saved_before_shares_were_recorded(self, db_conn):
        sale = self._sale()
        db_conn.execute("UPDATE transaction_lines SET discount=0")
        db_conn.commit()
        line, = txn_model.get_refundable_lines(sale)
        assert line['paid_left'] == 10.0

    def test_history_says_fully_refunded(self, qtbot, test_db):
        from PyQt6.QtWidgets import QLabel
        from views.transaction_history import TransactionDetailDialog
        sale = self._sale()
        self._refund(sale, 3)
        dlg = TransactionDetailDialog(txn_model.get_by_reference(sale['reference']))
        qtbot.addWidget(dlg)
        assert "Fully refunded" in [w.text() for w in dlg.findChildren(QLabel)]
