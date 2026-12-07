import argparse
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPException, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from urllib.parse import urlsplit

from studio.output.receipts import find_receipt
from studio.sources.service import open_database, serve_local


HOST = "127.0.0.1"


@contextmanager
def running(server):
    worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    with server:
        worker.start()
        try:
            yield f"http://{HOST}:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def station(database, port=0):
    return running(serve_local(database, port))


def exchange(origin, method, path, payload=None):
    target = urlsplit(origin)
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {} if body is None else {"Content-Type": "application/json"}
    with closing(HTTPConnection(target.hostname, target.port, timeout=5)) as client:
        client.request(method, path, body, headers)
        with client.getresponse() as reply:
            return reply.status, json.loads(reply.read())


def reply_relay(origin, *, drop_once=None):
    """Drop one matching client reply after reading the upstream response."""
    target = urlsplit(origin)
    guard = Lock()
    armed = drop_once

    class RelayHandler(BaseHTTPRequestHandler):
        def forward(self):
            nonlocal armed
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else None
            headers = {key: value for key, value in self.headers.items()
                       if key.lower() not in {"host", "content-length", "connection"}}
            try:
                with closing(HTTPConnection(target.hostname, target.port, timeout=5)) as peer:
                    peer.request(self.command, self.path, body, headers)
                    with peer.getresponse() as reply:
                        status = reply.status
                        content_type = reply.getheader("Content-Type", "application/json")
                        data = reply.read()
            except (OSError, HTTPException):
                self.send_error(502)
                return
            with guard:
                drop = armed == (self.command, urlsplit(self.path).path)
                if drop:
                    armed = None
            if drop:
                self.close_connection = True
                return
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = forward
        do_POST = forward

    return running(ThreadingHTTPServer((HOST, 0), RelayHandler))


def post(origin, path, payload, expected=200):
    status, reply = exchange(origin, "POST", path, payload)
    if status != expected:
        raise AssertionError((path, expected, status, reply))
    return reply


def seed(origin, take_id, sample):
    edition = post(origin, "/editions", {
        "room": "room-a", "host": "a-mic", "program": {"a-mic": 1}, "monitor": {},
    }, 201)["edition"]
    post(origin, "/takes", {
        "edition": edition, "input": "a-mic", "beat": 1, "sample": sample, "take_id": take_id,
    })
    return {"edition": edition, "output": "program", "beat": 1}


def headroom_demo():
    """Exercise the full two-station headroom trial over real loopback services."""
    from studio.headroom.service import serve_grant

    summary = []
    with TemporaryDirectory(prefix="radio-headroom-trial-") as directory:
        base = Path(directory)
        a_db, b_db, grant_path = (
            base / "a.sqlite3", base / "b.sqlite3", base / "grant.sqlite3"
        )
        with station(a_db) as a, station(b_db) as b:
            a_edition = seed(a, "mic-a", 2)["edition"]
            b_edition = seed(b, "mic-b", 5)["edition"]
            with running(serve_grant(str(grant_path), 0)) as grant:
                registration = {
                    "request_id": "pair-1",
                    "limit": 4,
                    "stations": {
                        "a": {"url": a, "edition": a_edition, "offsets": [-6, 0]},
                        "b": {"url": b, "edition": b_edition, "offsets": [-4]},
                    },
                }
                status, registered = exchange(grant, "POST", "/headroom-grants", registration)
                assert (status, registered) == (200, {"pair": "pair-1", "request_id": "pair-1"})
                summary.append({"register": registered})

                # b + 0 would allow combined 7 while a can still pick value 2.
                add_zero = {"request_id": "add-1", "pair": "pair-1", "station": "b", "offset": 0}
                status, rejected = exchange(grant, "POST", "/headroom-grants", add_zero)
                assert status == 409, rejected
                summary.append({"unsafe_addition": {"status": status, "error": rejected["error"]}})

                # Station a plays its permitted offset while the grant service is offline.
                a_play = {"edition": a_edition, "output": "program", "beat": 1, "offset": -6}
                status, a_first = exchange(a, "POST", "/outputs", a_play)
                assert status == 200 and a_first["value"] == -4, a_first
                summary.append({"a_first": a_first})

                # Once a's actual value is fixed at -4, b + 0 stays within the limit.
                # The previously rejected offset is re-applied under a new request id.
                add_zero = {"request_id": "add-2", "pair": "pair-1", "station": "b", "offset": 0}
                status, added = exchange(grant, "POST", "/headroom-grants", add_zero)
                assert (status, added) == (200, {"pair": "pair-1", "request_id": "add-2"}), added
                # A further addition to the station that already played is refused.
                status, late = exchange(
                    grant, "POST", "/headroom-grants",
                    {"request_id": "add-late", "pair": "pair-1", "station": "a", "offset": 1},
                )
                assert status == 409, late

                b_play = {"edition": b_edition, "output": "program", "beat": 1, "offset": 0}
                status, b_first = exchange(b, "POST", "/outputs", b_play)
                assert status == 200 and b_first["value"] == 5, b_first
                summary.append({"b_first": b_first})

                status, pending_book = exchange(grant, "POST", "/books", {"pair": "pair-1"})
                # Both stations have played, so the joint book is signed immediately.
                assert status == 200, pending_book
                book = pending_book
                assert book["combined"] == 1, book
                assert [row["station"] for row in book["receipts"]] == ["a", "b"]
                status, read_back = exchange(grant, "GET", f"/books/{book['book']}")
                assert status == 200 and read_back == book
                summary.append({
                    "joint_book": {
                        "book": book["book"],
                        "combined": book["combined"],
                        "permits": [
                            {"station": row["station"], "offset": row["offset"],
                             "permit": row["permit"], "sources": row["take_ids"]}
                            for row in book["receipts"]
                        ],
                    }
                })
    print("HEADROOM_DEMO " + json.dumps(summary, ensure_ascii=False))
    return summary


def demo():
    with TemporaryDirectory(prefix="radio-headroom-") as directory:
        a_db, b_db = (Path(directory) / name for name in ("a.sqlite3", "b.sqlite3"))
        with station(a_db) as a:
            a_play = seed(a, "mic-a", 2)
            with station(b_db) as b:
                b_port = urlsplit(b).port
                b_play = seed(b, "mic-b", 5)
                with reply_relay(b, drop_once=("POST", "/outputs")) as relay:
                    try:
                        exchange(relay, "POST", "/outputs", b_play)
                    except RemoteDisconnected:
                        pass
                    else:
                        raise AssertionError("Expected the relay to lose the response")
            a_first = post(a, "/outputs", a_play)
            a_book = post(a, "/books", {"edition": a_play["edition"], "end_beat": 1})
        with closing(open_database(b_db)) as db:
            b_before = find_receipt(db, b_play["edition"], "program", 1)
            if b_before is None:
                raise AssertionError("No receipt was stored before the dropped reply")
        with station(b_db, b_port) as b:
            b_first = post(b, "/outputs", b_play)
            b_book = post(b, "/books", {"edition": b_play["edition"], "end_beat": 1})
            book_id = b_book["book"]
            status, b_lookup = exchange(b, "GET", f"/books/{book_id}")
        actual = [(row["value"], row["take_ids"]) for row in (a_first, b_first)]
        if actual != [(2, ["mic-a"]), (5, ["mic-b"])]:
            raise AssertionError(actual)
        if b_first != b_before.to_payload() or status != 200 or b_lookup != b_book:
            raise AssertionError("The original receipt and book must be available after reopening")
        if a_book["receipts"] != [a_first] or b_book["receipts"] != [b_first]:
            raise AssertionError("Each book must contain its own original program receipt")
        print(json.dumps({"a": a_first, "b": b_first, "b_book": b_lookup}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("demo", "serve"), nargs="?", default="demo")
    parser.add_argument("--host", choices=(HOST,), default=HOST)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default="studio.sqlite3")
    args = parser.parse_args()
    if args.mode == "demo":
        demo()
        headroom_demo()
        return
    with serve_local(args.db, args.port) as server:
        print(f"Listening on http://{args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
