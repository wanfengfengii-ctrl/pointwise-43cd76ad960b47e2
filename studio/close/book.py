from dataclasses import dataclass
import json
import sqlite3

from studio.output.receipts import OutputReceipt


@dataclass(frozen=True, slots=True)
class Book:
    book: int
    edition: int
    end_beat: int
    receipts: tuple[OutputReceipt, ...]

    def to_payload(self) -> dict:
        return {
            'book': self.book,
            'edition': self.edition,
            'end_beat': self.end_beat,
            'coverage': [receipt.beat for receipt in self.receipts],
            'receipts': [receipt.to_payload() for receipt in self.receipts],
        }


def create_book_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS books (
            book INTEGER PRIMARY KEY,
            edition INTEGER NOT NULL UNIQUE REFERENCES editions(edition),
            end_beat TEXT NOT NULL,
            receipts TEXT NOT NULL
        )
    ''')


def _book_from_row(row: sqlite3.Row) -> Book:
    receipts = tuple(OutputReceipt.from_payload(body) for body in json.loads(row['receipts']))
    return Book(row['book'], row['edition'], int(row['end_beat']), receipts)


def find_book_for_edition(db: sqlite3.Connection, edition: int) -> Book | None:
    row = db.execute('''
        SELECT book, edition, end_beat, receipts FROM books WHERE edition = ?
    ''', (edition,)).fetchone()
    return None if row is None else _book_from_row(row)


def find_book_by_id(db: sqlite3.Connection, book_id: int) -> Book | None:
    if book_id > (1 << 63) - 1:
        return None
    row = db.execute('''
        SELECT book, edition, end_beat, receipts FROM books WHERE book = ?
    ''', (book_id,)).fetchone()
    return None if row is None else _book_from_row(row)


def store_book(
    db: sqlite3.Connection, edition: int, end_beat: int, receipts: tuple[OutputReceipt, ...]
) -> Book:
    encoded = json.dumps([receipt.to_payload() for receipt in receipts])
    cursor = db.execute('''
        INSERT INTO books(edition, end_beat, receipts) VALUES (?, ?, ?)
    ''', (edition, str(end_beat), encoded))
    return Book(cursor.lastrowid, edition, end_beat, receipts)
