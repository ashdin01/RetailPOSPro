"""
Refund without a receipt — opened from the till's Refund button, for the items
currently scanned in. Staff check the price against the item, pick a reason and
what happens to the stock, then refund as cash or to the card.
"""
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

import hardware.drawer as drawer
import hardware.printer as printer
import models.transaction as txn_model
from config.settings import TOUCH_BTN_HEIGHT
from utils.format import currency

_DARK_BG = "#1a2332"
_CARD_BG = "#1e2a38"
_BORDER  = "#2a3a4a"
_TEXT    = "#e6edf3"
_DIM     = "#8b949e"
_RED     = "#f44336"

REASONS = ["Poor quality", "Damaged", "Out of date", "Wrong item", "Changed mind", "Other"]

_CHOICE_STYLE = f"""
    QPushButton {{ background: {_CARD_BG}; color: {_TEXT}; border: 1px solid {_BORDER};
                   border-radius: 8px; font-size: 15px; }}
    QPushButton:checked {{ background: #e65100; color: white; border-color: #e65100;
                           font-weight: bold; }}
"""


def _pay_style(colour: str) -> str:
    return f"""
        QPushButton {{ background: {colour}; color: white; border: none;
                       border-radius: 10px; font-size: 19px; font-weight: bold; }}
        QPushButton:disabled {{ background: {_BORDER}; color: {_DIM}; }}
    """


class OpenRefundDialog(QDialog):
    def __init__(self, items: list, parent=None, operator: str = 'unknown', shift_id=None):
        super().__init__(parent)
        # Copies, so changing a price and then backing out leaves the basket alone.
        self._items    = [dict(i) for i in items]
        self._operator = operator
        self._shift_id = shift_id
        self._reason: str | None   = None
        self._restock: bool | None = None

        self.setModal(True)
        self.setWindowTitle("Refund without a receipt")
        self.setMinimumWidth(640)
        self.setStyleSheet(f"QDialog, QWidget {{ background: {_DARK_BG}; color: {_TEXT}; }}")
        self._build()
        self._refresh()

    @staticmethod
    def _heading(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(f"font-size: 13px; color: {_DIM};")
        return lbl

    def _choice(self, text: str, on_click) -> QPushButton:
        btn = QPushButton(text)
        btn.setCheckable(True)
        btn.setAutoExclusive(True)
        btn.setFixedHeight(TOUCH_BTN_HEIGHT)
        btn.setStyleSheet(_CHOICE_STYLE)
        btn.clicked.connect(on_click)
        return btn

    def _build(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(10)

        lay.addWidget(self._heading("Check the price matches the price on the item"))
        rows = QWidget()
        rows_lay = QVBoxLayout(rows)
        rows_lay.setContentsMargins(0, 0, 0, 0)
        self._price_btns: list[QPushButton] = []
        for n, item in enumerate(self._items):
            row = QHBoxLayout()
            name = QLabel(f"{item['qty']:g} \u00d7 {item['description']}")
            name.setWordWrap(True)
            name.setStyleSheet("font-size: 16px; font-weight: bold;")
            row.addWidget(name, stretch=1)
            btn = QPushButton()
            btn.setFixedSize(200, TOUCH_BTN_HEIGHT)
            btn.setAutoDefault(False)
            btn.setStyleSheet(_CHOICE_STYLE)
            btn.clicked.connect(lambda _, i=n: self._change_price(i))
            row.addWidget(btn)
            self._price_btns.append(btn)
            rows_lay.addLayout(row)
        scroll = QScrollArea()
        scroll.setWidget(rows)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setFixedHeight(min(len(self._items), 3) * (TOUCH_BTN_HEIGHT + 8) + 6)
        lay.addWidget(scroll)

        self._total_lbl = QLabel()
        self._total_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._total_lbl.setStyleSheet(f"font-size: 30px; font-weight: bold; color: {_RED};")
        lay.addWidget(self._total_lbl)

        lay.addWidget(self._heading("Why is it being refunded?"))
        grid = QGridLayout()
        reason_group = QWidget()
        reason_group.setLayout(grid)
        grid.setContentsMargins(0, 0, 0, 0)
        self._reason_btns: dict[str, QPushButton] = {}
        for n, reason in enumerate(REASONS):
            btn = self._choice(reason, lambda _, r=reason: self._set_reason(r))
            grid.addWidget(btn, n // 3, n % 3)
            self._reason_btns[reason] = btn
        lay.addWidget(reason_group)

        lay.addWidget(self._heading("What happens to the item?"))
        stock_group = QWidget()
        stock_lay = QHBoxLayout(stock_group)
        stock_lay.setContentsMargins(0, 0, 0, 0)
        self._shelf_btn = self._choice("Back on the shelf", lambda: self._set_restock(True))
        self._bin_btn   = self._choice("Throw out", lambda: self._set_restock(False))
        stock_lay.addWidget(self._shelf_btn)
        stock_lay.addWidget(self._bin_btn)
        lay.addWidget(stock_group)

        pay = QHBoxLayout()
        pay.setSpacing(12)
        cancel = QPushButton("Cancel")
        cancel.setFixedHeight(TOUCH_BTN_HEIGHT + 12)
        cancel.setMinimumWidth(120)
        cancel.setStyleSheet(_CHOICE_STYLE)
        cancel.clicked.connect(self.reject)
        self._cash_btn = QPushButton("Refund CASH")
        self._cash_btn.setStyleSheet(_pay_style("#2e7d32"))
        self._cash_btn.clicked.connect(lambda: self._refund('CASH'))
        self._eftpos_btn = QPushButton("Refund EFTPOS")
        self._eftpos_btn.setStyleSheet(_pay_style("#1565c0"))
        self._eftpos_btn.clicked.connect(lambda: self._refund('EFTPOS'))
        pay.addWidget(cancel)
        for btn in (self._cash_btn, self._eftpos_btn):
            btn.setFixedHeight(TOUCH_BTN_HEIGHT + 12)
            btn.setAutoDefault(False)
            pay.addWidget(btn, stretch=1)
        lay.addLayout(pay)

    def _lines(self) -> list:
        return [{
            'barcode':     i['barcode'],
            'description': i['description'],
            'qty':         i['qty'],
            'unit_price':  i['unit_price'],
            'tax_rate':    i.get('tax_rate', 10.0),
            'line_total':  round(i['qty'] * i['unit_price'], 2),
        } for i in self._items]

    def _total(self) -> float:
        return round(sum(l['line_total'] for l in self._lines()), 2)

    def _refresh(self):
        for btn, item in zip(self._price_btns, self._items):
            btn.setText(f"{currency(item['unit_price'])}   change")
        self._total_lbl.setText(f"Refund {currency(self._total())}")
        ready = self._reason is not None and self._restock is not None and self._total() > 0
        self._cash_btn.setEnabled(ready)
        self._eftpos_btn.setEnabled(ready)

    def _set_reason(self, reason: str):
        self._reason = reason
        self._refresh()

    def _set_restock(self, restock: bool):
        self._restock = restock
        self._refresh()

    def _change_price(self, n: int):
        from views.pos_screen import _PriceChangeDialog
        # qty 1 hides the dialog's "units to reprice" picker: the price applies to the line.
        dlg = _PriceChangeDialog({**self._items[n], 'qty': 1}, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._items[n]['unit_price'] = dlg.accepted_price
        self._refresh()

    def _card_refunded(self, total: float) -> bool:
        """Run the card refund. True only if the money has gone back to the customer."""
        from views.pos_screen import _EFTPOSDialog
        dlg = _EFTPOSDialog(total, uuid.uuid4().hex[:16], self, refund=True)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        result = dlg.get_result()
        if accepted and result and result.approved:
            return True
        if result and result.error:
            # No answer is not the same as declined: the refund may have gone through.
            reply = QMessageBox.question(
                self, "Check the terminal",
                f"The till didn't get an answer from the terminal.\n({result.message})\n\n"
                f"Look at the terminal. Did the {currency(total)} refund go through?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            return reply == QMessageBox.StandardButton.Yes
        if result and result.declined:
            QMessageBox.warning(self, "EFTPOS",
                                f"Refund declined: {result.message}\n\nNothing has been recorded.")
        return False

    def _refund(self, method: str):
        total = self._total()
        how = "in cash" if method == 'CASH' else "to the customer's card"
        reply = QMessageBox.question(
            self, "Confirm Refund", f"Refund {currency(total)} {how}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if method == 'EFTPOS' and not self._card_refunded(total):
            return

        try:
            refund = txn_model.create_refund(
                self._operator, self._shift_id, None, self._lines(),
                payment_method=method, reason=self._reason, restock=self._restock,
            )
        except Exception as e:
            if method == 'EFTPOS':
                msg = (f"{currency(total)} WAS refunded to the card, but the till could not "
                       f"record it. Do not refund it again. Write it down for the manager.\n\n{e}")
            else:
                msg = f"Could not record the refund, so don't hand over any cash.\n\n{e}"
            QMessageBox.critical(self, "Refund Failed", msg)
            return

        printer.print_receipt(refund)
        if method == 'CASH':
            drawer.open_drawer()
        QMessageBox.information(
            self, "Refund Recorded", f"{refund['reference']} \u2014 {currency(total)} refunded {how}."
        )
        self.accept()
