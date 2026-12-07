from dataclasses import dataclass
import json
import sqlite3


@dataclass(frozen=True, slots=True)
class OutputReceipt:
    receipt: int
    edition: int
    output: str
    beat: int
    value: int
    take_ids: tuple[str, ...]

    def to_payload(self) -> dict:
        return {
            'receipt': self.receipt,
            'edition': self.edition,
            'output': self.output,
            'beat': self.beat,
            'value': self.value,
            'take_ids': list(self.take_ids),
        }

    @classmethod
    def from_payload(cls, body: dict) -> 'OutputReceipt':
        return cls(
            body['receipt'], body['edition'], body['output'], body['beat'],
            body['value'], tuple(body['take_ids']),
        )


def create_receipt_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS output_receipts (
            receipt INTEGER PRIMARY KEY,
            edition INTEGER NOT NULL REFERENCES editions(edition),
            output TEXT NOT NULL CHECK (output IN ('program', 'monitor')),
            beat TEXT NOT NULL,
            value INTEGER NOT NULL CHECK (value BETWEEN -10 AND 10),
            take_ids TEXT NOT NULL,
            UNIQUE(edition, output, beat)
        )
    ''')


def _receipt_from_row(row: sqlite3.Row) -> OutputReceipt:
    return OutputReceipt(
        row['receipt'], row['edition'], row['output'], int(row['beat']),
        row['value'], tuple(json.loads(row['take_ids'])),
    )


def find_receipt(
    db: sqlite3.Connection, edition: int, output: str, beat: int
) -> OutputReceipt | None:
    row = db.execute('''
        SELECT receipt, edition, output, beat, value, take_ids FROM output_receipts
        WHERE edition = ? AND output = ? AND beat = ?
    ''', (edition, output, str(beat))).fetchone()
    return None if row is None else _receipt_from_row(row)


def store_receipt(
    db: sqlite3.Connection, edition: int, output: str, beat: int, value: int,
    take_ids: tuple[str, ...],
) -> OutputReceipt:
    cursor = db.execute('''
        INSERT INTO output_receipts(edition, output, beat, value, take_ids)
        VALUES (?, ?, ?, ?, ?)
    ''', (edition, output, str(beat), value, json.dumps(take_ids)))
    return OutputReceipt(cursor.lastrowid, edition, output, beat, value, take_ids)


def list_program_receipts(
    db: sqlite3.Connection, edition: int, end_beat: int
) -> tuple[OutputReceipt, ...]:
    rows = db.execute('''
        SELECT receipt, edition, output, beat, value, take_ids FROM output_receipts
        WHERE edition = ? AND output = 'program'
    ''', (edition,))
    receipts = map(_receipt_from_row, rows)
    within_range = (receipt for receipt in receipts if receipt.beat <= end_beat)
    return tuple(sorted(within_range, key=lambda receipt: receipt.beat))
