import http.client
import json
import os
import threading
import time

import pytest

from conftest import scan, snapshot
from iksha import duplicates, fixture, web
from iksha.content import ContentReader


@pytest.fixture
def client(media, state, db):
    root, _ = media
    scan(db, root)
    reader = ContentReader(db)
    reader.fingerprint()
    reader.verify()
    server = web.serve(str(state))
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield Client(server)
    server.shutdown()
    server.close()


class Client:
    def __init__(self, server):
        self.server = server
        self.host = f"127.0.0.1:{server.server_port}"
        self.headers = {"Cookie": f"{server.cookie}={server.token}"}

    def send(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        sent = {**self.headers, **{k.replace("_", "-"): v for k, v in headers.items()}}
        if method == "POST":
            sent = {"Origin": f"http://{self.host}", "Content-Type": "application/json", **sent}
        connection.request(method, path, body if isinstance(body, (str, type(None))) else json.dumps(body), sent)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response, data

    def get(self, path):
        response, data = self.send("GET", path)
        assert response.status == 200, data
        return json.loads(data)

    def post(self, path, body, expect=200):
        response, data = self.send("POST", path, body)
        assert response.status == expect, data
        return json.loads(data)


def test_session_starts_with_the_printed_address_only(client):
    assert client.server.server_address[0] == "127.0.0.1"
    token = client.server.token
    client.headers = {}
    for path in ("/", "/app.js", "/api/overview", "/?token=wrong", "/?token=%C3%A9"):
        assert client.send("GET", path)[0].status == 403
    response, _ = client.send("GET", f"/?token={token}")
    cookie = response.getheader("Set-Cookie")
    assert response.status == 303 and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    response, page = client.send("GET", "/", Cookie=cookie.split(";")[0])
    assert response.status == 200 and b"<main" in page
    assert "default-src 'none'" in response.getheader("Content-Security-Policy")


def test_other_sites_cannot_use_the_session(client):
    assert client.send("GET", "/api/overview", Host="evil.example")[0].status == 403
    body = {"content_id": 1, "decision": "dismiss"}
    for headers in ({"Origin": "http://evil.example"}, {"Origin": "null"}, {"Host": "evil.example"}):
        assert client.send("POST", "/api/decision", body, **headers)[0].status == 403
    assert client.send("POST", "/api/decision", body, Content_Type="text/plain")[0].status == 415


@pytest.mark.parametrize("path", ["/../../etc/passwd", "/..%2f..%2fetc/passwd", "/app.py", "/api/file?path=/etc/passwd"])
def test_no_route_reads_other_files(client, path):
    assert client.send("GET", path)[0].status == 404


def test_decisions_persist_and_change_the_estimate(client, db, media):
    root, _ = media
    before = snapshot(root)
    group = client.get("/api/duplicates")["groups"][0]
    assert group["excess_copies"] == 2
    second, third = group["members"][1:]
    for member in (second, third):
        client.post("/api/decision", {
            "content_id": group["content_id"], "location_id": member["location_id"], "decision": "keep"})
    kept = client.get("/api/duplicates")["groups"][0]
    assert kept["excess_copies"] == 1
    assert kept["suggested_keeper"] == {"path": second["path"], "reason": "chosen by you"}

    client.post("/api/protect", {"location_id": second["location_id"], "protect": True})
    assert client.get("/api/duplicates")["groups"][0]["members"][1]["excluded_because"].startswith("protected")
    client.post("/api/protect", {"location_id": second["location_id"], "protect": False})

    client.post("/api/decision", {"content_id": group["content_id"], "decision": "dismiss"})
    after = client.get("/api/duplicates")
    assert (after["groups"], after["excess_bytes"]) == ([], 0)
    assert len(client.get("/api/duplicates?view=dismissed")["groups"]) == 1

    fixture.write(root / "imports/new/another.mp4", "ride", 50000)  # A new copy reopens the question.
    scan(db, root)
    ContentReader(db).fingerprint()
    again = client.get("/api/duplicates")["groups"][0]
    assert again["decision"]["outdated"] is True
    (root / "imports/new/another.mp4").unlink()
    (root / "imports/new").rmdir()
    client.post("/api/decision", {"content_id": group["content_id"], "decision": None})
    assert duplicates.summary(db)["groups"][0]["decision"] is None
    after = snapshot(root)
    folder = str(root / "imports") + os.sep + "."  # Its times changed because this test added a folder.
    assert {k: v for k, v in after.items() if not k.startswith(folder[:-2])} == {
        k: v for k, v in before.items() if not k.startswith(folder[:-2])}


@pytest.mark.parametrize("path, body, status", [
    ("/api/decision", {"content_id": "x", "decision": "dismiss"}, 400),
    ("/api/decision", {"content_id": 1, "decision": "delete"}, 400),
    ("/api/decision", {"content_id": 9999, "decision": "dismiss"}, 404),
    ("/api/decision", {"content_id": True, "decision": "dismiss"}, 400),
    ("/api/decision", [], 400),
    ("/api/decision", "{", 400),
    ("/api/protect", {"location_id": 9999, "protect": True}, 404),
    ("/api/scan", {"dir_ids": []}, 400),
    ("/api/scan", {"dir_ids": [2]}, 404),
    ("/api/scan", {"dir_ids": ["/etc"]}, 400),
    ("/api/other", {}, 404),
    ("/api/decision", "x" * 20_000, 413),
])
def test_invalid_requests_are_refused(client, path, body, status):
    client.post(path, body, expect=status)


def test_rescan_from_the_page_keeps_the_folder_settings(client, db, media):
    root, manifest = media
    scan(db, root, excludes=("*.new",))
    fixture.write(root / "skip.new", "n", 5)
    fixture.write(root / "found.jpg", "f", 5)
    folder = client.get("/api/overview")["roots"][0]
    client.post("/api/scan", {"dir_ids": [folder["dir_id"]]})
    deadline = time.monotonic() + 10
    while (data := client.get("/api/overview"))["last_scan"]["status"] != "complete":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert data["inventory"]["files"] == manifest["files"] + 1
    children = client.get(f"/api/folder?id={folder['dir_id']}")["children"]
    assert len(children) == 2


def test_protected_folders_are_listed_and_can_be_released(client):
    group = client.get("/api/duplicates")["groups"][0]
    assert client.get("/api/duplicates")["protections"] == []
    client.post("/api/protect", {"location_id": group["members"][1]["location_id"], "protect": True})
    data = client.get("/api/duplicates")
    assert "protected" in [r["reason"] for r in data["not_counted"]]
    [item] = data["protections"]
    assert item["path"] == os.path.dirname(group["members"][1]["path"])
    client.post("/api/unprotect", {"id": item["id"]})
    after = client.get("/api/duplicates")
    assert (after["protections"], after["excess_bytes"]) == ([], group["excess_bytes"])
    for wrong in (item["id"], None, 5, item["path"]):
        client.post("/api/unprotect", {"id": wrong}, expect=404)


def test_copies_can_be_looked_up_again(client, media):
    root, _ = media
    before = client.get("/api/duplicates")
    path = before["groups"][0]["members"][0]["path"]
    os.rename(path, f"{path}.away")
    client.post("/api/recheck", {})
    data = client.get("/api/duplicates")
    assert data["away"] == 1 and data["excess_bytes"] < before["excess_bytes"]
    os.rename(f"{path}.away", path)
    client.post("/api/recheck", {})
    assert "gone" not in [r["reason"] for r in client.get("/api/duplicates")["not_counted"]]


def test_main_folders_and_the_list_of_extra_copies(client, media):
    before = snapshot(media[0])
    pair = client.get("/api/duplicates")["shared_folders"][0]
    client.post("/api/main", {"dir_id": pair["folders"][0]["dir_id"]})
    data = client.get("/api/duplicates")
    assert data["shared_folders"][0]["folders"][0]["main"] == 1 and data["decided_copies"] > 0
    response, body = client.send("GET", "/extra-copies.csv")
    assert response.status == 200 and "attachment" in response.getheader("Content-Disposition")
    assert body.startswith(b"\xef\xbb\xbf") and body.count(b"\r\n") == data["decided_copies"] + 1
    assert client.send("GET", "/extra-copies.csv", Cookie="x=1")[0].status == 403
    client.post("/api/main/remove", {"id": data["main_folders"][0]["id"]})
    assert client.get("/api/duplicates")["decided_copies"] == 0
    client.post("/api/main/remove", {"id": "x"}, expect=404)
    client.post("/api/main", {"dir_id": 10**9}, expect=404)
    client.post("/api/main", {"dir_id": "x"}, expect=400)
    assert snapshot(media[0]) == before
