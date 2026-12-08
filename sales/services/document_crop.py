"""補助文件圖片的裁切／旋轉（T-451，使用者 2026-12-08 選 B 案）。

原檔一律不改，只存裁切參數（SubsidyDocument.crop、OrderIntakeAttachment.crop；可空，NULL＝沒調整過）。
參數格式與新車主證件相同（id_card_crop：v、corners、turn、src_w、src_h、mode…），驗證共用 clean_params。

兩種模式：
- card：舊車主身分證正反面（補助文件 old_owner_id_front／back、沿用的下訂附件 old_id_front／back）。
  沿用新車主證件的卡片：輸出 85.6×54 mm（1012×638），沒存參數時自動偵測（快取、不寫回），依國民身分證版面判斷上下。
- document：存摺、行照、報廢證明、回收管制聯、聲明書、其他補助文件等圖片。自由比例，輸出比例依四邊長度算；
  不自動偵測（紙張邊緣不像證件那麼好抓，避免誤裁），沒存參數就照舊顯示原檔（縮圖照舊 ?size=thumb）。

新車主證件的裁切、OCR 與身分證影本列印都不經過這裡，行為不變。
"""
import hashlib
import io
import json
import logging
import math
from pathlib import Path

import numpy as np
from PIL import Image

from sales.services import id_card_crop

logger = logging.getLogger(__name__)

# 文件模式輸出的長邊：存摺、行照上的小字在畫面放大時仍看得清楚，又不會像手機原圖那麼大（T-450）。
DOCUMENT_LONG_EDGE = 1600
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}

SUBSIDY_CARD_SIDES = {"old_owner_id_front": "front", "old_owner_id_back": "back"}
SUBSIDY_DOCUMENT_TYPES = {
    "new_owner_bankbook", "old_owner_bankbook", "old_vehicle_registration", "scrap_certificate",
    "recycling_receipt", "owner_declaration", "other",
}
INTAKE_CARD_SIDES = {"old_id_front": "front", "old_id_back": "back"}
# 補助區會沿用的下訂附件：舊車主存摺，以及新車主存摺（同一人時也是舊車主存摺）。分期表、補充檔案不在補助區，不裁切。
INTAKE_DOCUMENT_KINDS = {"old_bankbook", "owner_bankbook"}


def is_image(name):
    return Path(name or "").suffix.lower() in IMAGE_SUFFIXES


def subsidy_kind(document):
    """補助文件的裁切模式：("card", 正反面) 或 ("document", None)；不是照片或不適用時 (None, None)。"""
    if not document or not document.file or not is_image(document.file.name):
        return None, None
    if document.document_type in SUBSIDY_CARD_SIDES:
        return "card", SUBSIDY_CARD_SIDES[document.document_type]
    if document.document_type in SUBSIDY_DOCUMENT_TYPES:
        return "document", None
    return None, None


def intake_kind(attachment):
    """沿用的下訂附件的裁切模式，規則同 subsidy_kind。"""
    if not attachment or not attachment.file or not is_image(attachment.name or attachment.file.name):
        return None, None
    if attachment.kind in INTAKE_CARD_SIDES:
        return "card", INTAKE_CARD_SIDES[attachment.kind]
    if attachment.kind in INTAKE_DOCUMENT_KINDS:
        return "document", None
    return None, None


# ---------- 文件模式（自由比例） ----------

def _sides(params):
    """依上緣（turn）排好的四角，回傳 (寬, 高) 的像素長度：上下兩邊平均、左右兩邊平均。"""
    corners = id_card_crop.pixel_corners(params)
    quad = [corners[(index + params["turn"]) % 4] for index in range(4)]

    def dist(a, b):
        return math.hypot(float(a[0] - b[0]), float(a[1] - b[1]))

    width = (dist(quad[0], quad[1]) + dist(quad[3], quad[2])) / 2
    height = (dist(quad[0], quad[3]) + dist(quad[1], quad[2])) / 2
    return width, height


def document_size(params, long_edge=DOCUMENT_LONG_EDGE):
    """文件模式的輸出尺寸：比例依四邊長度（與調整視窗的預覽相同），長邊不超過 long_edge，也不放大。"""
    width, height = _sides(params)
    scale = min(1.0, long_edge / max(width, height, 1.0))
    return max(1, round(width * scale)), max(1, round(height * scale))


def apply_document_crop(image, params, long_edge=DOCUMENT_LONG_EDGE):
    """依參數把原圖透視校正成文件（自由比例），再套用亮度與清晰度。"""
    width, height = document_size(params, long_edge)
    warped = id_card_crop.warp(np.asarray(image), id_card_crop.pixel_corners(params), params["turn"], width, height)
    return Image.fromarray(id_card_crop.adjust(warped, params.get("brightness", 0), params.get("sharpness", 0)))


# ---------- 參數 ----------

def stored_params(file_field, saved):
    """存的參數（照片尺寸相符才算數）；沒有或不屬於這張照片時回傳 None。"""
    size = id_card_crop.oriented_size(file_field) if saved else None
    return id_card_crop.clean_params(saved, size) if size else None


def display_params(file_field, saved, kind, side=None):
    """畫面用的參數：card 存的優先、沒有就自動偵測（快取、不寫回）；document 只有存的才算。讀不到照片時回傳 None。"""
    if kind == "card":
        try:
            return id_card_crop.stored_or_auto_params(file_field, saved, side)[0]
        except Exception:  # noqa: BLE001  壞檔或格式問題：照舊顯示原檔。
            logger.warning("補助文件證件偵測失敗，照舊顯示原檔", exc_info=True)
            return None
    if kind == "document":
        return stored_params(file_field, saved)
    return None


def describe(params):
    """卡片下方的標示，與 id-crop-editor.js 的 describe 相同。"""
    if not params:
        return ""
    if params.get("needs_review") and params.get("mode") != "manual":
        return "建議確認裁切"
    if params.get("mode") == "manual":
        return "已手動調整"
    if params.get("mode") == "full":
        return "使用整張圖片"
    if params.get("turn") == 2:
        return "已自動轉正 180°"
    if params.get("turn") in (1, 3):
        return "已自動轉正 90°"
    return "已自動裁切"


def digest(params):
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:10]


def view(file_field, saved, kind, side, original_url):
    """補助區顯示與調整視窗要用的資料；不能裁切（不是照片、讀不到尺寸）時回傳 None。

    card_url：裁切後的圖（原本受保護的網址加 ?card=1，c＝參數摘要，參數改了就換網址）；文件模式沒存參數時為空字串，照舊顯示原檔。
    """
    if not kind or not file_field:
        return None
    size = id_card_crop.oriented_size(file_field)
    if not size:
        return None
    params = display_params(file_field, saved, kind, side)
    if kind == "card" and params is None:
        return None
    stored = id_card_crop.clean_params(saved, size) if saved else None
    return {
        "kind": kind,
        "card_url": f"{original_url}?card=1&c={digest(params)}" if params else "",
        "card_name": f"{Path(file_field.name).stem}_card.jpg",
        "original_url": original_url,
        "view_src": f"{original_url}?size=view",
        "source_w": size[0],
        "source_h": size[1],
        "badge": describe(params),
        "needs_review": bool(params and params.get("needs_review") and params.get("mode") != "manual"),
        "params_json": json.dumps(stored, ensure_ascii=False) if stored else "",
        # 調整視窗的「自動偵測」：沒存參數時把畫面上的自動結果一起帶去，不必再問伺服器。
        "auto_json": json.dumps(params, ensure_ascii=False) if kind == "card" and not stored and params else "",
    }


def render(file_field, saved, kind, side=None):
    """?card=1 的 JPEG；文件模式沒存參數或讀不到照片時回傳 None（呼叫端照舊給原檔）。"""
    try:
        params = display_params(file_field, saved, kind, side)
        if params is None:
            return None
        with file_field.open("rb") as handle:
            image = id_card_crop.open_oriented(handle.read())
        if kind == "card":
            output = id_card_crop.apply_crop(image, params)
        else:
            output = apply_document_crop(image, params)
        buffer = io.BytesIO()
        output.save(buffer, format="JPEG", quality=90)
        return buffer.getvalue()
    except Exception:  # noqa: BLE001  壞檔或格式問題：照舊給原檔，不讓畫面缺圖。
        logger.warning("補助文件裁切圖產生失敗，改給原檔", exc_info=True)
        return None
