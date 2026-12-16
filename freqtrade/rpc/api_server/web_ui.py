"""Static asset router serving the unified Mantine SPA from freqtrade/ui/dist/."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.exceptions import HTTPException
from starlette.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from freqtrade import __version__


router_ui = APIRouter(include_in_schema=False, tags=["Web UI"])

_UI_DIST = (Path(__file__).resolve().parents[2] / "ui" / "dist").resolve()

_MIME_TYPES: dict[str, str] = {
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ico": "image/x-icon",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
}

_LLM_REDIRECT_MAP: dict[str, str] = {
    "logs": "/llm/logs",
    "providers": "/llm/providers",
    "prompts": "/llm/prompts",
    "eval": "/llm/eval",
}

# Minimal valid 1x1 24-bit ICO returned if dist/favicon.ico has not been built yet.
_FALLBACK_ICO = (
    b"\x00\x00\x01\x00\x01\x00\x01\x01\x00\x00\x01\x00\x18\x000\x00\x00\x00\x16\x00\x00\x00"
    b"(\x00\x00\x00\x01\x00\x00\x00\x02\x00\x00\x00\x01\x00\x18\x00\x00\x00\x00\x00"
    b"\x08\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b'\x88U"\x00\x00\x00\x00\x00'
)

_UNBUILT_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Freqtrade UI</title>
</head>
<body style="font-family: -apple-system, BlinkMacSystemFont, sans-serif; padding: 32px;">
  <h2>Freqtrade UI 静态资源尚未构建 / Freqtrade UI assets not built</h2>
  <p>请在 <code>freqtrade/ui</code> 目录执行
  <code>npm ci &amp;&amp; npm run build</code> 后刷新页面。</p>
  <p>Run <code>cd freqtrade/ui &amp;&amp; npm ci &amp;&amp; npm run build</code>
  and refresh this page.</p>
</body>
</html>
"""


def _has_unsafe_segment(raw_path: str) -> bool:
    if raw_path.startswith("/") or "\\" in raw_path:
        return True
    return any(seg == ".." or seg.startswith(".") for seg in raw_path.split("/") if seg)


def _cache_headers(candidate: Path, uibase: Path) -> dict[str, str]:
    if candidate.name == "index.html":
        return {"Cache-Control": "no-store"}
    rel_parts = candidate.relative_to(uibase).parts
    if rel_parts and rel_parts[0] == "assets":
        return {"Cache-Control": "public, max-age=31536000, immutable"}
    return {"Cache-Control": "public, max-age=3600"}


def _serve_index(uibase: Path) -> Response:
    index_file = uibase / "index.html"
    if index_file.is_file() and index_file.resolve().is_relative_to(uibase):
        return FileResponse(str(index_file), headers={"Cache-Control": "no-store"})
    return HTMLResponse(_UNBUILT_HTML, status_code=200, headers={"Cache-Control": "no-store"})


@router_ui.get("/favicon.ico")
async def favicon() -> Response:
    ico = _UI_DIST / "favicon.ico"
    if ico.is_file():
        return FileResponse(
            str(ico),
            media_type="image/x-icon",
            headers={"Cache-Control": "public, max-age=3600"},
        )
    svg = _UI_DIST / "favicon.svg"
    if svg.is_file():
        return FileResponse(
            str(svg),
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=3600"},
        )
    return Response(
        content=_FALLBACK_ICO,
        media_type="image/x-icon",
        headers={"Cache-Control": "no-store"},
    )


@router_ui.get("/ui_version")
async def ui_version() -> dict[str, str]:
    from freqtrade.commands.deploy_ui import read_ui_version

    version = read_ui_version(_UI_DIST)
    if version:
        return {"version": version}
    if (_UI_DIST / "index.html").is_file():
        return {"version": __version__}
    return {"version": "not_installed"}


@router_ui.get("/llm-ui")
@router_ui.get("/llm-ui/{subpath:path}")
async def redirect_legacy_llm_ui(subpath: str = "") -> Response:
    if _has_unsafe_segment(subpath):
        raise HTTPException(status_code=404, detail="Not Found")
    trimmed = subpath.strip("/")
    head = trimmed.split("/", 1)[0] if trimmed else ""
    target = _LLM_REDIRECT_MAP.get(head, "/llm/logs")
    return RedirectResponse(url=target, status_code=307)


@router_ui.get("/{rest_of_path:path}")
async def index_html(rest_of_path: str) -> Response:
    """Serve built SPA assets or fall back to index.html for client-side routes."""
    if (
        rest_of_path == "api"
        or rest_of_path.startswith("api/")
        or _has_unsafe_segment(rest_of_path)
    ):
        raise HTTPException(status_code=404, detail="Not Found")

    uibase = _UI_DIST
    if rest_of_path:
        candidate = (uibase / rest_of_path).resolve()
        if not candidate.is_relative_to(uibase):
            raise HTTPException(status_code=404, detail="Not Found")
        if candidate.is_file():
            media_type = _MIME_TYPES.get(candidate.suffix.lower())
            headers = _cache_headers(candidate, uibase)
            return FileResponse(str(candidate), media_type=media_type, headers=headers)
        if "." in Path(rest_of_path).name:
            raise HTTPException(status_code=404, detail="Not Found")

    return _serve_index(uibase)
