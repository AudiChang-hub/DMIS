"""身分證影本的卡片圖處理（T-517，使用者 2026-12-10）：黑白（灰階）＋清晰化，列印 PDF 與預覽共用同一個結果。

只用不產生新內容的傳統影像處理，每一步只調整亮度、對比或銳利度，不新增、不改變證件上的任何文字、數字或圖案；
不用 AI／學習式／生成式模型，也不用反卷積（會做出原本沒有的振鈴邊緣）。同一張輸入永遠得到同一張輸出。
1. 灰階：ITU-R BT.601 亮度（PIL `convert("L")`），保留 256 階，不做 1-bit 黑白。
2. 自動色階：最暗 0.5％ 對到 0、最亮 0.5％ 對到 255，放大倍數最多 1.5 倍（單調對應，不改形狀）。
3. 夾限銳化：unsharp mask（半徑 1 px、強度 0.3、差異小於 3 階的平坦區不動），結果夾在原圖鄰近像素的最暗～最亮之間，
   邊緣只會變陡，不會出現白邊（光暈）或黑邊（假邊緣）。
半徑與夾限範圍以 1012 px（85.6 mm @ 300 dpi）卡片為準，依輸出寬度等比換算。訂單上存的原圖不動。
"""
import cv2
import numpy as np
from PIL import Image

REFERENCE_WIDTH = 1012
LEVELS_CLIP_PERCENT = 0.5
LEVELS_MAX_GAIN = 1.5
SHARPEN_AMOUNT = 0.3
SHARPEN_SIGMA = 1.0
SHARPEN_THRESHOLD = 3


def _levels(gray):
    """自動色階（float32 陣列進出）；低對比照片的放大倍數有上限，雜訊不會被拉爆。"""
    low, high = np.percentile(gray, [LEVELS_CLIP_PERCENT, 100 - LEVELS_CLIP_PERCENT])
    span = max(float(high - low), 255.0 / LEVELS_MAX_GAIN)
    middle = (low + high) / 2
    low, high = max(middle - span / 2, 0.0), min(middle + span / 2, 255.0)
    return np.clip((gray - low) * (255.0 / max(high - low, 1.0)), 0, 255)


def _sharpen(gray):
    """夾限 unsharp mask（float32 陣列進出）。"""
    scale = gray.shape[1] / REFERENCE_WIDTH
    detail = gray - cv2.GaussianBlur(gray, (0, 0), max(0.5, SHARPEN_SIGMA * scale))
    detail[np.abs(detail) < SHARPEN_THRESHOLD] = 0
    radius = max(1, round(scale))
    kernel = np.ones((2 * radius + 1, 2 * radius + 1), np.uint8)
    return np.clip(gray + SHARPEN_AMOUNT * detail, cv2.erode(gray, kernel), cv2.dilate(gray, kernel))


def enhance(card):
    """卡片圖（PIL，任何模式）→ 灰階清晰化後的 PIL「L」圖，尺寸不變。"""
    gray = np.asarray(card.convert("L"), dtype=np.float32)
    out = _sharpen(_levels(gray).astype(np.float32))
    return Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8))
