"""The drop page. Constructed conversations only."""

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from wadachi.cli import main
from wadachi.drop import Doors, _handler, keep, recent, serve
from wadachi.validate import validate_store

CHAT = b'{"role":"user","content":"Invented <b>question</b>"}\n{"role":"assistant","content":"Answer."}\n'
EXPORT = """---
title: "Invented"
source: chatgpt
created: 2031-01-02T03:04:00Z
messages: {n}
---

## You

<!-- 2031-01-02T03:04:05Z -->

Question.
"""
HOST = "drop.example.test"


@pytest.fixture
def site(tmp_path):
    doors = Doors(tmp_path / "private/drop.json")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(tmp_path / "store", doors, HOST, 0, "resume {id} {target}"))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(method, path, body=b"", cookie=None, **headers):
        wire = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        sent = {"Host": HOST, "Origin": f"https://{HOST}", "X-Wadachi": "drop"} | {k.replace("_", "-"): v for k, v in headers.items()}
        if cookie:
            sent["Cookie"] = cookie
        wire.request(method, path, body, {k: v for k, v in sent.items() if v is not None})
        answer = wire.getresponse()
        text = answer.read().decode()
        return answer, json.loads(text) if answer.getheader("Content-Type", "").startswith("application/json") else text

    ask.doors, ask.store = doors, tmp_path / "store"
    yield ask
    server.shutdown()


def sign_in(site):
    answer, _ = site("POST", "/api/enter", site.doors.link(1).encode())
    assert answer.status == 200
    cookie = answer.getheader("Set-Cookie")
    assert all(part in cookie for part in ("__Host-", "HttpOnly", "Secure", "SameSite=Strict", "Path=/"))
    return cookie.split(";")[0]


def test_nothing_is_given_or_taken_without_signing_in(site):
    keep(site.store, "x.jsonl", CHAT)
    for method, path in (("GET", "/api/recent"), ("POST", "/api/drop"), ("POST", "/api/link"), ("GET", "/x")):
        answer, value = site(method, path, CHAT if method == "POST" else b"")
        assert answer.status == 401 and "Invented" not in json.dumps(value)
        assert site(method, path, cookie="__Host-wadachi=guess")[0].status == 401
    answer, page = site("GET", "/")
    assert answer.status == 200 and '"in": false' in page and "resume {id}" not in page
    assert "script-src 'nonce-" in answer.getheader("Content-Security-Policy")


def test_plain_http_is_sent_to_https(site):
    answer, _ = site("GET", "/", X_Forwarded_Proto="http")
    assert (answer.status, answer.getheader("Location")) == (301, f"https://{HOST}/")


def test_a_link_works_once_and_only_hashes_are_kept(site, tmp_path):
    token = site.doors.link(1)
    assert site("POST", "/api/enter", token.encode())[0].status == 200
    assert site("POST", "/api/enter", token.encode())[0].status == 401
    assert site("POST", "/api/enter", site.doors.link(-1).encode())[0].status == 401
    state = tmp_path / "private/drop.json"
    assert token not in state.read_text() and state.stat().st_mode & 0o077 == 0


def test_another_site_cannot_drop(site):
    cookie = sign_in(site)
    for wrong in ({"Origin": "https://other.test"}, {"Origin": None}, {"X_Wadachi": None}, {"Host": "other.test"}):
        assert site("POST", "/api/drop", CHAT, cookie, **wrong)[0].status == 403
    assert site("GET", "/", cookie=cookie, Host="other.test")[0].status == 421
    assert not site.store.exists()


def test_drop_then_see_it_then_leave(site):
    cookie = sign_in(site)
    answer, value = site("POST", "/api/drop", CHAT, cookie, X_Name="..%2F..%2Fch%C3%A4t.jsonl")
    session, = value["sessions"]
    assert (session["messages"], session["lost"], session["was"]) == (2, 0, "new")
    assert site("POST", "/api/drop", CHAT, cookie)[1]["sessions"][0]["was"] == "same"
    assert [s["id"] for s in site("GET", "/api/recent", cookie=cookie)[1]] == [session["id"]]
    assert validate_store(site.store) == []
    raw, = [p for p in site.store.rglob("raw/*/*")]
    assert raw.name == "chät.jsonl" and raw.read_bytes() == CHAT
    assert site("POST", "/api/leave", cookie=cookie)[0].status == 200
    assert site("GET", "/api/recent", cookie=cookie)[0].status == 401


def test_what_cannot_be_read_is_kept_all_the_same(tmp_path):
    for name, data in (("a.txt", b"only words"), ("b.zip", b"PK\x03\x04broken"), ("c.json", b"[" * 100000)):
        value = keep(tmp_path, name, data)
        assert value["sessions"] == [] and value["reason"] and str(tmp_path) not in value["reason"]
    assert sorted(p.read_bytes()[:4] for p in tmp_path.glob("raw/*/*")) == [b"PK\x03\x04", b"[[[[", b"only"]
    assert recent(tmp_path) == []


def test_a_longer_export_of_the_same_chat_keeps_the_earlier_one(tmp_path):
    first = keep(tmp_path, "c.md", EXPORT.format(n=1).encode())["sessions"][0]
    more = EXPORT.format(n=2) + "\n## ChatGPT\n\n<!-- 2031-01-02T03:05:00Z -->\n\nAnswer.\n"
    second = keep(tmp_path, "c.md", more.encode())["sessions"][0]
    assert (second["id"], second["was"], second["messages"]) == (first["id"], "updated", 2)
    old, = (tmp_path / "older").iterdir()
    assert len(old.read_text().splitlines()) == 2


def test_lost_replies_are_counted_and_drawn(tmp_path):
    value = keep(tmp_path, "x.jsonl", CHAT + b'{"role":"assistant","content":"","uncertain":true}\n')["sessions"][0]
    assert value["lost"] == 1 and value["incomplete"] and value["track"][-1] == [1, 0, 1]


def test_it_listens_on_this_machine_only(tmp_path):
    with pytest.raises(ValueError, match="this machine only"):
        serve(tmp_path / "s", tmp_path / "d.json", "0.0.0.0:8460", None, None)


def test_the_link_command(tmp_path, capsys):
    assert main(["drop", "--link", "5", "--host", HOST, "--state", str(tmp_path / "d.json")]) == 0
    token = capsys.readouterr().out.strip().removeprefix(f"https://{HOST}/#")
    assert Doors(tmp_path / "d.json").enter(token)
