import sqlite3

from studio.close.book import Book, find_book_by_id


class BookNotFound(Exception):
    pass


def read_book(db: sqlite3.Connection, book_id: int) -> Book:
    book = find_book_by_id(db, book_id)
    if book is None:
        raise BookNotFound(f'unknown book {book_id}')
    return book
