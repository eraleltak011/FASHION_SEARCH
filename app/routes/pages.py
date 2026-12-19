"""画面（HTML）のルート。/search は検索画面、そのほかは共通の page.html を JS が描き分ける。"""

import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.config import get_settings
from app.debug import require_debug
from app.extraction import FABRIC_LABELS, MATERIAL_LABELS
from app.fabric_features import feature_axes, feature_labels
from app.material_label import blend_labels

ROOT = Path(__file__).resolve().parent.parent.parent
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
logger = logging.getLogger(__name__)
router = APIRouter()
DEBUG = [Depends(require_debug)]


def _page(name: str) -> FileResponse:
    return FileResponse(STATIC_DIR / name, headers={"Cache-Control": "no-cache"})


# 画面。/search は検索画面、そのほかは共通の page.html を JS（static/js/pages.js）が描き分ける
@router.get("/", include_in_schema=False)
def page_home() -> FileResponse:
    return _page("page.html")


@router.get("/search", include_in_schema=False)
def page_search() -> FileResponse:
    return _page("search.html")


@router.get("/brands", include_in_schema=False)
@router.get("/shops", include_in_schema=False)
@router.get("/sale", include_in_schema=False)
@router.get("/favorites", include_in_schema=False)
@router.get("/narrow", include_in_schema=False)
def page_simple() -> FileResponse:
    return _page("page.html")


@router.get("/brands/{slug}", include_in_schema=False)
@router.get("/shops/{slug}", include_in_schema=False)
# /products/{slug} は以前の URL（JS で /products/yahoo/... へ）
@router.get("/products/{slug}", include_in_schema=False)
def page_detail(slug: str = PathParam(max_length=200)) -> FileResponse:
    return _page("page.html")


def _feature_axes() -> list[dict]:
    """特徴の軸（画面の見出し）。素材の組み合わせ → 生地の名前 → つくり・ディテール… の順。
    categories は軸の対象アイテム（None はどのアイテムも）。"""
    return [
        {"id": "blend", "name": "素材の組み合わせ", "categories": None, "labels": blend_labels()},
        *(
            {"id": a.id, "name": a.name, "categories": a.categories, "labels": list(a.labels)}
            for a in feature_axes()
        ),
    ]


@router.get("/js/labels.js", include_in_schema=False)
def labels_js() -> Response:
    """素材・生地の表示名（app/extraction.py の一覧）を画面の JS に渡すモジュール。
    static/js/core.js が import する（一覧を Python と JS の2か所に持たない）。"""
    body = (
        f"export const MATERIALS = {json.dumps(MATERIAL_LABELS, ensure_ascii=False)};\n"
        f"export const FABRICS = {json.dumps(FABRIC_LABELS, ensure_ascii=False)};\n"
        f"export const BLENDS = {json.dumps(blend_labels(), ensure_ascii=False)};\n"
        f"export const FABRIC_FEATURES = {json.dumps(feature_labels(), ensure_ascii=False)};\n"
        f"export const FEATURE_AXES = {json.dumps(_feature_axes(), ensure_ascii=False)};\n"
    )
    return Response(
        body,
        media_type="text/javascript; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


class SiteConfig(BaseModel):
    debug_pages: bool  # メニューに「デバッグ」を出すか（DEBUG_PAGES）


@router.get("/api/site", response_model=SiteConfig, include_in_schema=False)
def api_site() -> SiteConfig:
    """画面の出し分けに使う設定（秘密の値は入れない）。"""
    return SiteConfig(debug_pages=get_settings().debug_pages)


# デバッグ・管理用のページ（DEBUG_PAGES=true のときだけ。オフなら 404）
@router.get("/debug", include_in_schema=False, dependencies=DEBUG)
@router.get("/debug/shops", include_in_schema=False, dependencies=DEBUG)
@router.get("/debug/no-measurements", include_in_schema=False, dependencies=DEBUG)
@router.get("/debug/groups", include_in_schema=False, dependencies=DEBUG)
@router.get("/debug/brands", include_in_schema=False, dependencies=DEBUG)
@router.get("/debug/brand-candidates", include_in_schema=False, dependencies=DEBUG)
def page_debug() -> FileResponse:
    return _page("page.html")


@router.get(
    "/debug/shops/{source}/{shop_id}",
    include_in_schema=False,
    dependencies=[Depends(require_debug)],
)
def page_debug_shop(
    source: str = PathParam(max_length=32), shop_id: str = PathParam(max_length=100)
) -> FileResponse:
    return _page("page.html")


@router.get("/products/{source}/{slug}", include_in_schema=False)
def page_product(
    source: str = PathParam(max_length=32), slug: str = PathParam(max_length=200)
) -> FileResponse:
    return _page("page.html")
