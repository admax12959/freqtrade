"""Tests for the self-contained Chinese /llm-ui/ SPA assets and security hygiene."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


UI_ROOT = Path(__file__).resolve().parents[2] / "freqtrade" / "llm" / "ui"
DIST_DIR = UI_ROOT / "dist"
SRC_DIR = UI_ROOT / "src"


def test_llm_ui_dist_exists() -> None:
    index_html = DIST_DIR / "index.html"
    assets_dir = DIST_DIR / "assets"

    assert index_html.is_file(), f"Missing built SPA entrypoint: {index_html}"
    assert assets_dir.is_dir(), f"Missing built assets directory: {assets_dir}"

    js_files = list(assets_dir.glob("*.js"))
    css_files = list(assets_dir.glob("*.css"))
    assert js_files, "Expected at least one compiled JS bundle in dist/assets/"
    assert css_files, "Expected at least one compiled CSS bundle in dist/assets/"

    html = index_html.read_text(encoding="utf-8")
    assert "/llm-ui/assets/" in html


def test_llm_ui_no_external_cdn_links() -> None:
    html = (DIST_DIR / "index.html").read_text(encoding="utf-8")
    external_urls = re.findall(
        r"""<(?:script|link)\b[^>]*(?:src|href)\s*=\s*["']https?://[^"']+["']""",
        html,
        flags=re.IGNORECASE,
    )
    assert not external_urls, f"Found external CDN tags in dist/index.html: {external_urls}"


def test_llm_ui_no_dangerous_html_in_src() -> None:
    src_files = [
        p for p in SRC_DIR.rglob("*") if p.is_file() and p.suffix in {".ts", ".tsx", ".js", ".jsx"}
    ]
    assert src_files, f"No source files found in {SRC_DIR}"

    forbidden_patterns = ("dangerouslySetInnerHTML", ".innerHTML", "eval(")
    for file_path in src_files:
        content = file_path.read_text(encoding="utf-8")
        for pat in forbidden_patterns:
            assert pat not in content, f"Forbidden pattern {pat!r} found in {file_path}"


def test_llm_ui_uses_antd_zh_cn_and_jwt_auth() -> None:
    app_tsx = (SRC_DIR / "App.tsx").read_text(encoding="utf-8")
    assert "antd/locale/zh_CN" in app_tsx
    assert "ConfigProvider" in app_tsx

    client_ts = (SRC_DIR / "api" / "client.ts").read_text(encoding="utf-8")
    assert "/api/v1/token/login" in client_ts
    assert "/api/v1/token/refresh" in client_ts
    assert "sessionStorage" in client_ts


def test_llm_ui_router_serves_and_blocks_traversal() -> None:
    try:
        llm_ui_mod = importlib.import_module("freqtrade.rpc.api_server.llm_ui")
    except ModuleNotFoundError:
        pytest.skip("freqtrade.rpc.api_server.llm_ui is not yet created by backend worker")

    router = getattr(llm_ui_mod, "router_llm_ui", None)
    assert router is not None, "Expected router_llm_ui in freqtrade.rpc.api_server.llm_ui"

    app = FastAPI()
    # Mount cleanly whether router defines /llm-ui internally or expects prefix="/llm-ui"
    has_prefix = any(getattr(r, "path", "").startswith("/llm-ui") for r in router.routes)
    if has_prefix:
        app.include_router(router)
    else:
        app.include_router(router, prefix="/llm-ui")

    client = TestClient(app)

    resp_root = client.get("/llm-ui/")
    assert resp_root.status_code == 200
    assert "text/html" in resp_root.headers.get("content-type", "")
    assert "Freqtrade Qwen 4" in resp_root.text

    js_asset = next((DIST_DIR / "assets").glob("*.js"))
    resp_js = client.get(f"/llm-ui/assets/{js_asset.name}")
    assert resp_js.status_code == 200
    assert "javascript" in resp_js.headers.get("content-type", "")

    # Path traversal must never return files outside dist/
    for payload in (
        "/llm-ui/../../pyproject.toml",
        "/llm-ui/%2e%2e/%2e%2e/pyproject.toml",
    ):
        resp_trav = client.get(payload)
        assert "[project]" not in resp_trav.text
        assert resp_trav.status_code in {200, 400, 403, 404}
