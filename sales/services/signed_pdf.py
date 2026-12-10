"""T-506 簽署快照（2.62.0–2.62.1 簽的單）的唯讀存取。

- 2.62.x 簽署時只凍結 HTML 快照（含 SHA-256，`SignedDocumentRender`），存檔 PDF 原本在背景用 Chromium 轉。
  T-514 起新簽的單當場用 reportlab 產生 PDF，不再建快照；T-516（使用者 2026-12-10 選 A）收掉背景轉檔、
  documents 佇列、補排／重試 timer 與 Chromium，沒轉成 PDF 的舊單就一直只有快照。
- 快照照舊永久保留、可檢視、可列印（`order_signed_snapshot`、快照列印頁），檔案總覽、打包下載、NAS 列快照原件，
  也可以刪除簽署；補印用哪一份集中在 `print_source`（§3.3）。
- `render_signed_documents --verify` 唯讀重算每份快照的 SHA-256。
"""
import hashlib

# §3.3 補印規則的三種來源。
BLANK = "blank"
PDF = "pdf"
SNAPSHOT = "snapshot"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def _field(document):
    from sales.services.document_signing import DOCUMENTS

    return DOCUMENTS[document]["field"]


def _label(document):
    from sales.services.document_signing import DOCUMENTS

    return DOCUMENTS[document]["label"]


def is_latest(render):
    from sales.models import SignedDocumentRender

    latest = (SignedDocumentRender.objects.filter(order_id=render.order_id, document=render.document)
              .order_by("-pk").values_list("pk", flat=True).first())
    return latest == render.pk


# ── 核對（render_signed_documents --verify）──────────────────

def verify():
    """重算每份快照的 SHA-256，回傳不符或讀不到的清單；只讀。"""
    from sales.models import SignedDocumentRender

    problems = []
    checked = 0
    for render in SignedDocumentRender.objects.select_related("order").order_by("pk").iterator():
        checked += 1
        label = f"{render.order.number} {_label(render.document)}（#{render.pk}）"
        try:
            with render.snapshot.open("rb") as handle:
                if sha256(handle.read()) != render.snapshot_sha256:
                    problems.append(f"{label}：快照 SHA-256 不符")
        except OSError:
            problems.append(f"{label}：讀不到快照檔")
    return {"checked": checked, "problems": problems}


# ── 列印與畫面 ──────────────────────────────────────────────

def latest_render(order, document):
    from sales.models import SignedDocumentRender

    return SignedDocumentRender.objects.filter(order_id=order.pk, document=document).order_by("-pk").first()


def snapshot_is_current(render, order):
    """這份快照是不是訂單目前有效的那份：沒被取代、是同一份文件最新一筆、訂單仍是電子簽署且指紋相同。"""
    from sales.models import SignatureMethod, SignedDocumentRender

    field = _field(render.document)
    return (
        render.status != SignedDocumentRender.Status.SUPERSEDED
        and is_latest(render)
        and getattr(order, f"{field}_method") == SignatureMethod.ELECTRONIC
        and getattr(order, f"{field}_fingerprint") == render.fingerprint
    )


def current_render(order, document):
    render = latest_render(order, document)
    return render if render is not None and snapshot_is_current(render, order) else None


def legacy_snapshot(order, document):
    """T-514：2.62.x 已電子簽署、存檔 PDF 沒產生的單，目前有效的簽署快照；其他回傳 None。
    檔案總覽、打包下載、NAS 同步與刪除用（T-514 起新簽的單當場就有 PDF，不會走到這裡）。"""
    if document not in ("contract", "privacy") or print_source(order, document) != SNAPSHOT:
        return None
    return current_render(order, document)


def print_source(order, document):
    """§3.3 補印規則，集中在這裡（T-508 統一字型的結果可能調整）：
    - blank：未簽（含紙本上傳）印網頁空白文件；
    - pdf：已電子簽署且有存檔 PDF，印 PDF（T-514 起新簽的單、T-506 以前簽的舊單都是這一類）；
    - snapshot：2.62.x 已電子簽署但沒有存檔 PDF，印簽署當下的快照（T-516 起不再補產生 PDF）。"""
    field = _field(document)
    if not getattr(order, f"{field}_is_electronic"):
        return BLANK
    if getattr(order, field):
        return PDF
    return SNAPSHOT


def pdf_state(order, document):
    """訂單頁、附件分頁用：已電子簽署而沒有存檔 PDF（2.62.x 只有簽署快照的舊單）時回傳
    {"state": "snapshot_only", "render": 目前有效的快照或 None}，其他回傳 None。"""
    field = _field(document)
    if not getattr(order, f"{field}_is_electronic") or getattr(order, field):
        return None
    return {"state": "snapshot_only", "render": current_render(order, document)}


def order_pdf_states(order):
    return {document: pdf_state(order, document) for document in ("contract", "privacy")}


SNAPSHOT_ONLY_TEXT = "只有簽署快照（無存檔 PDF）"
