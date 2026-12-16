"""Static asset router serving the self-contained Chinese LLM Console at /llm-ui."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from starlette.responses import FileResponse, HTMLResponse, Response


router_llm_ui = APIRouter(include_in_schema=False, tags=["LLM UI"])

_LLM_UI_DIST = (Path(__file__).resolve().parents[2] / "llm" / "ui" / "dist").resolve()

_FALLBACK_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>Freqtrade LLM 控制台</title></head>
<body style="font-family: -apple-system, BlinkMacSystemFont, sans-serif; padding: 32px;">
  <h2>Freqtrade LLM 控制台静态资源尚未构建</h2>
  <p>请在 <code>freqtrade/llm/ui</code> 目录执行
  <code>npm install &amp;&amp; npm run build</code> 后刷新页面。</p>
</body>
</html>
"""


def _serve_llm_ui_path(rest_of_path: str) -> Response:
    if ".." in rest_of_path.split("/") or rest_of_path.startswith("."):
        raise HTTPException(status_code=404, detail="Not Found")

    uibase = _LLM_UI_DIST
    if rest_of_path:
        candidate = (uibase / rest_of_path).resolve()
        if not candidate.is_relative_to(uibase):
            raise HTTPException(status_code=404, detail="Not Found")
        if candidate.is_file():
            media_type = "application/javascript" if candidate.suffix == ".js" else None
            headers = (
                {"Cache-Control": "no-store"}
                if candidate.name == "index.html"
                else {"Cache-Control": "public, max-age=31536000, immutable"}
            )
            return FileResponse(str(candidate), media_type=media_type, headers=headers)
        # Missing asset file (has an extension) -> 404 instead of SPA HTML fallback
        if "." in Path(rest_of_path).name:
            raise HTTPException(status_code=404, detail="Not Found")

    index_file = uibase / "index.html"
    if index_file.is_file() and index_file.resolve().is_relative_to(uibase):
        return FileResponse(str(index_file), headers={"Cache-Control": "no-store"})
    return HTMLResponse(_FALLBACK_HTML, status_code=200, headers={"Cache-Control": "no-store"})


@router_llm_ui.get("")
@router_llm_ui.get("/")
async def llm_ui_root() -> Response:
    return _serve_llm_ui_path("")


@router_llm_ui.get("/{rest_of_path:path}")
async def llm_ui_catchall(rest_of_path: str) -> Response:
    return _serve_llm_ui_path(rest_of_path)
