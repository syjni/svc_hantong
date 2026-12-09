from fastapi.testclient import TestClient

from app.main import app


def test_favicon_is_served_at_both_urls():
    with TestClient(app) as client:
        asset = client.get("/static/brand/favicon-32.png")
        favicon = client.get("/favicon.ico", follow_redirects=True)

    assert asset.status_code == favicon.status_code == 200
    assert asset.headers["content-type"] == favicon.headers["content-type"] == "image/png"
    assert favicon.content == asset.content
