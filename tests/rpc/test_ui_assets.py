"""Tests for the unified Mantine SPA assets, routing, security hygiene, and legacy UI deletion."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from freqtrade.rpc.api_server import web_ui


REPO_ROOT = Path(__file__).resolve().parents[2]
UI_ROOT = REPO_ROOT / "freqtrade" / "ui"
DIST_DIR = UI_ROOT / "dist"
SRC_DIR = UI_ROOT / "src"


def test_legacy_ui_completely_deleted() -> None:
    legacy_paths = (
        REPO_ROOT / "freqtrade" / "llm" / "ui",
        REPO_ROOT / "freqtrade" / "rpc" / "api_server" / "llm_ui.py",
        REPO_ROOT / "freqtrade" / "rpc" / "api_server" / "ui",
        REPO_ROOT / "tests" / "llm" / "test_llm_ui_assets.py",
    )
    for path in legacy_paths:
        assert not path.exists(), f"Legacy UI remnant still exists: {path}"


def test_router_ui_serving_headers_redirects_and_traversal_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir(parents=True)
    (tmp_path / "index.html").write_text(
        '<!doctype html><html><body><div id="root"></div></body></html>',
        encoding="utf-8",
    )
    (tmp_path / "favicon.ico").write_bytes(web_ui._FALLBACK_ICO)
    (assets_dir / "app-abc123.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "app-abc123.css").write_text("body{}", encoding="utf-8")
    (assets_dir / "font-abc123.woff2").write_bytes(b"wOF2")

    monkeypatch.setattr(web_ui, "_UI_DIST", tmp_path.resolve())

    app = FastAPI()
    app.include_router(web_ui.router_ui, prefix="")
    client = TestClient(app)

    # SPA routes & cache control
    for route in ("/", "/trade", "/charts", "/backtest", "/llm/logs", "/logs", "/settings"):
        resp = client.get(route)
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "")
        assert resp.headers.get("cache-control") == "no-store"
        assert '<div id="root"></div>' in resp.text

    # Favicon & static asset MIME + immutable caching
    resp_ico = client.get("/favicon.ico")
    assert resp_ico.status_code == 200
    assert "image/x-icon" in resp_ico.headers.get("content-type", "")

    resp_js = client.get("/assets/app-abc123.js")
    assert resp_js.status_code == 200
    assert "javascript" in resp_js.headers.get("content-type", "")
    assert resp_js.headers.get("cache-control") == "public, max-age=31536000, immutable"

    resp_css = client.get("/assets/app-abc123.css")
    assert resp_css.status_code == 200
    assert "text/css" in resp_css.headers.get("content-type", "")
    assert resp_css.headers.get("cache-control") == "public, max-age=31536000, immutable"

    resp_font = client.get("/assets/font-abc123.woff2")
    assert resp_font.status_code == 200
    assert "font/woff2" in resp_font.headers.get("content-type", "")

    # Missing static assets & unknown API paths return 404
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/fallback_file.html").status_code == 404
    assert client.get("/api").status_code == 404
    assert client.get("/api/v1/nonexistent").status_code == 404

    # Legacy /llm-ui bookmark redirects
    for legacy, target in (
        ("/llm-ui", "/llm/logs"),
        ("/llm-ui/", "/llm/logs"),
        ("/llm-ui/logs", "/llm/logs"),
        ("/llm-ui/providers", "/llm/providers"),
        ("/llm-ui/prompts", "/llm/prompts"),
        ("/llm-ui/eval", "/llm/eval"),
    ):
        resp_redir = client.get(legacy, follow_redirects=False)
        assert resp_redir.status_code == 307
        assert resp_redir.headers["location"] == target

    # Traversal and dotfiles blocked with 404
    for payload in (
        "/%2e%2e/%2e%2e/pyproject.toml",
        "/assets/%2e%2e/%2e%2e/pyproject.toml",
        "/llm-ui/%2e%2e/%2e%2e/etc/passwd",
        "/llm-ui/.env",
        "/.env",
        "/%2F%2F%2Fetc/passwd",
    ):
        resp_trav = client.get(payload, follow_redirects=False)
        assert resp_trav.status_code == 404
        assert "[project]" not in resp_trav.text
        assert "root:" not in resp_trav.text


def test_router_ui_unbuilt_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty_dist = tmp_path / "empty_dist"
    monkeypatch.setattr(web_ui, "_UI_DIST", empty_dist.resolve())

    app = FastAPI()
    app.include_router(web_ui.router_ui, prefix="")
    client = TestClient(app)

    resp_root = client.get("/")
    assert resp_root.status_code == 200
    assert "npm run build" in resp_root.text
    assert resp_root.headers.get("cache-control") == "no-store"

    resp_ico = client.get("/favicon.ico")
    assert resp_ico.status_code == 200
    assert "image/x-icon" in resp_ico.headers.get("content-type", "")

    resp_ver = client.get("/ui_version")
    assert resp_ver.status_code == 200
    assert resp_ver.json() == {"version": "not_installed"}


def test_unified_ui_dist_bundle_and_router() -> None:
    index_html = DIST_DIR / "index.html"
    assets_dir = DIST_DIR / "assets"
    if not index_html.is_file():
        pytest.skip("freqtrade/ui/dist/ not built yet")

    assert assets_dir.is_dir(), f"Missing built assets directory: {assets_dir}"
    assert (DIST_DIR / "favicon.ico").is_file(), "Missing dist/favicon.ico"

    js_files = list(assets_dir.glob("*.js"))
    css_files = list(assets_dir.glob("*.css"))
    assert js_files, "Expected at least one compiled JS bundle in freqtrade/ui/dist/assets/"
    assert css_files, "Expected at least one compiled CSS bundle in freqtrade/ui/dist/assets/"

    html = index_html.read_text(encoding="utf-8")
    external_urls = re.findall(
        r"""<(?:script|link)\b[^>]*(?:src|href)\s*=\s*["']https?://[^"']+["']""",
        html,
        flags=re.IGNORECASE,
    )
    assert not external_urls, f"Found external CDN tags in dist/index.html: {external_urls}"

    app = FastAPI()
    app.include_router(web_ui.router_ui, prefix="")
    client = TestClient(app)

    resp_root = client.get("/")
    assert resp_root.status_code == 200
    assert "text/html" in resp_root.headers.get("content-type", "")
    assert resp_root.headers.get("cache-control") == "no-store"

    resp_js = client.get(f"/assets/{js_files[0].name}")
    assert resp_js.status_code == 200
    assert "javascript" in resp_js.headers.get("content-type", "")


def test_unified_ui_source_hygiene() -> None:
    if not SRC_DIR.is_dir():
        pytest.skip("freqtrade/ui/src/ not created yet")

    forbidden_ext = [
        p for p in SRC_DIR.rglob("*") if p.is_file() and p.suffix.lower() in {".css", ".json"}
    ]
    assert not forbidden_ext, f"Found forbidden .css/.json files in src/: {forbidden_ext}"

    src_files = [
        p for p in SRC_DIR.rglob("*") if p.is_file() and p.suffix in {".ts", ".tsx", ".js", ".jsx"}
    ]
    assert src_files, f"No source files found in {SRC_DIR}"

    forbidden_patterns = (
        "dangerouslySetInnerHTML",
        ".innerHTML",
        "eval(",
        "from 'antd'",
        'from "antd"',
        "@tanstack/react-query",
        "@tanstack/react-table",
    )
    for file_path in src_files:
        content = file_path.read_text(encoding="utf-8")
        for pat in forbidden_patterns:
            assert pat not in content, f"Forbidden pattern {pat!r} found in {file_path}"
