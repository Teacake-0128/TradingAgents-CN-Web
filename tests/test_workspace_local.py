from web.app import app


def test_workspace_guard():
    with app.test_client() as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/providers").status_code == 200
        assert client.get("/api/runs", headers={"Host": "example.org"}).status_code == 403
        assert client.post("/api/analyze", json={}, headers={"Origin": "https://example.org"}).status_code == 403
        assert client.get("/api/runs", environ_base={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
