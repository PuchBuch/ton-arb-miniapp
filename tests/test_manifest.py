import asyncio
import json
from pathlib import Path

import app.main as M

ICON = Path(__file__).resolve().parent.parent / "static" / "icon.png"


def test_manifest_cors_and_own_icon():
    resp = asyncio.run(M.serve_tonconnect_manifest())
    assert resp.headers["access-control-allow-origin"] == "*"
    body = json.loads(resp.body)
    assert body["url"] == "https://example.test"
    assert body["iconUrl"] == "https://example.test/static/icon.png"


def test_icon_served_with_cors():
    resp = asyncio.run(M.serve_icon())
    assert resp.headers["access-control-allow-origin"] == "*"
    assert resp.media_type == "image/png"
    assert Path(resp.path).name == "icon.png"


def test_icon_is_180px_png():
    data = ICON.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    assert (width, height) == (180, 180)
