"""T-506（使用者 2026-12-09 選 A）：簽署當下凍結 HTML 快照，存檔 PDF 在背景產生。

- 簽署交易內：把 `render_archive_html` 的結果存成快照檔、當下算 SHA-256，新增一筆 `SignedDocumentRender`（pending）；
  訂單的方式、指紋照舊寫入，PDF 欄位先留空。不呼叫 Chromium，簽署約 1 秒內完成。
- 交易提交後排進 documents 佇列（ocr-worker 執行）；沒有 Redis（開發、測試）時同一個請求內接著轉，執行的是同一支程式。
- 背景轉檔：`skip_locked` 認領 → 重算快照 SHA-256 → 不開交易、不鎖訂單轉 PDF → 短交易寫回；寫回前確認仍是最新一筆、
  仍是電子簽署、PDF 欄位空著、指紋相符，否則標成 superseded（期間改上傳紙本或再簽一次都不會被覆蓋）。
- 失敗：RQ 重試 3 次（30 秒、2 分、10 分）；最後一次失敗標 failed、通知接單人／下單人／admin 一次、記 ERROR。
  `render_signed_documents --sweep`（每 10 分鐘）補排遺失或卡住的；`--retry`（每天 03:55）重試失敗的；`--verify` 核對雜湊。
- 簽完的列印直接印快照（`order_signed_snapshot`）；PDF 好了之後補印用哪一份集中在 `print_source`（§3.3，T-508 可能調整）。
- 設定 DMIS_SIGNED_PDF_BACKGROUND=0 回到 T-489 的同步轉檔；退稅同意書、reportlab 版不在範圍，維持同步。
"""
import hashlib
import logging
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

QUEUE = "documents"
RETRY_INTERVALS = [30, 120, 600]
MAX_ATTEMPTS = len(RETRY_INTERVALS) + 1
RENDER_TIMEOUT = 45
JOB_TIMEOUT = 90
STALE_PENDING = timedelta(minutes=2)
STALE_RUNNING = timedelta(minutes=5)
SYSTEM_ACTOR = "系統（背景存檔）"
LAYOUT_HTML = "html"

# §3.3 補印規則的三種來源。
BLANK = "blank"
PDF = "pdf"
SNAPSHOT = "snapshot"


def background_enabled():
    return bool(getattr(settings, "DMIS_SIGNED_PDF_BACKGROUND", True))


def uses_background(document):
    """這份文件簽署時是否只凍結快照、PDF 改在背景產生（網頁版面的訂購單與個資同意書）。"""
    from sales.services.order_document import uses_web_layout

    return background_enabled() and uses_web_layout(document)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def _field(document):
    from sales.services.document_signing import DOCUMENTS

    return DOCUMENTS[document]["field"]


def _label(document):
    from sales.services.document_signing import DOCUMENTS

    return DOCUMENTS[document]["label"]


def job_id(render_id):
    return f"signed-pdf-{render_id}"


# ── 簽署交易內 ──────────────────────────────────────────────

def freeze_snapshot(order, document, *, html, fingerprint, signed_at, version, title, author):
    """在簽署交易內呼叫（訂單列已鎖）：存 HTML 快照並算 SHA-256，新增 pending 紀錄；同一份文件之前的紀錄標成 superseded。"""
    from sales.models import SignedDocumentRender

    Status = SignedDocumentRender.Status
    now = timezone.now()
    SignedDocumentRender.objects.filter(order=order, document=document).exclude(status=Status.SUPERSEDED).update(
        status=Status.SUPERSEDED, finished_at=now)
    content = html.encode("utf-8")
    render = SignedDocumentRender(
        order=order, document=document, contract_version=version if document == "contract" else "",
        layout=LAYOUT_HTML, snapshot_sha256=sha256(content), fingerprint=fingerprint, signed_at=signed_at,
        pdf_title=title[:200], pdf_author=(author or "")[:200], created_at=now,
    )
    render.snapshot.save(f"{order.number}-{document}-{signed_at:%Y%m%d%H%M%S}.html", ContentFile(content), save=False)
    render.save()
    return render


# ── 排程 ────────────────────────────────────────────────

def schedule(render_ids):
    """簽署交易提交後呼叫：有 Redis 排進 documents 佇列；沒有（開發、測試）就在同一個請求內接著轉。"""
    ids = [render_id for render_id in render_ids if render_id]
    if not ids:
        return
    if not settings.REDIS_URL:
        for render_id in ids:
            run_inline(render_id)
        return
    transaction.on_commit(lambda: [enqueue(render_id) for render_id in ids])


def run_inline(render_id):
    try:
        render_signed_document(render_id, retry=False)
    except Exception:  # noqa: BLE001 — 簽名已存好；轉檔失敗只記錄，狀態寫在資料表，補排會再試
        logger.exception("存檔 PDF 產生失敗", extra={"signed_render": render_id})


def enqueue(render_id):
    import django_rq
    from rq import Retry

    from sales.jobs import run_signed_pdf_job

    try:
        django_rq.get_queue(QUEUE).enqueue(
            run_signed_pdf_job, render_id, job_id=job_id(render_id), job_timeout=JOB_TIMEOUT,
            retry=Retry(max=len(RETRY_INTERVALS), interval=RETRY_INTERVALS),
            result_ttl=300, failure_ttl=7 * 86400,
        )
        return True
    except Exception:  # noqa: BLE001 — 簽名已存好，排不進佇列由 --sweep 補排
        logger.exception("存檔 PDF 無法排入背景佇列，等補排", extra={"signed_render": render_id})
        return False


def _job_active(render_id):
    """RQ 裡這筆 job 還在排隊、執行中或等重試；查不到（或沒有 Redis）都算不在。"""
    if not settings.REDIS_URL:
        return False
    try:
        import django_rq
        from rq.exceptions import NoSuchJobError
        from rq.job import Job

        try:
            job = Job.fetch(job_id(render_id), connection=django_rq.get_connection(QUEUE))
        except NoSuchJobError:
            return False
        return job.get_status(refresh=True) in ("queued", "started", "scheduled", "deferred")
    except Exception:  # noqa: BLE001 — Redis 讀不到時當作不在，重排也只會被 skip_locked／狀態擋下
        logger.exception("讀取存檔 PDF 背景 job 狀態失敗", extra={"signed_render": render_id})
        return False


def _dispatch(render_id):
    if settings.REDIS_URL:
        return enqueue(render_id)
    run_inline(render_id)
    return True


# ── 背景轉檔 ──────────────────────────────────────────────

def claim(render_id):
    """用 skip_locked 認領 pending 的一筆並標成 running；別人正在認領或已經不是 pending 時回傳 None。"""
    from sales.models import SignedDocumentRender

    Status = SignedDocumentRender.Status
    with transaction.atomic():
        render = (SignedDocumentRender.objects.select_for_update(skip_locked=True)
                  .filter(pk=render_id, status=Status.PENDING).first())
        if render is None:
            return None
        render.status = Status.RUNNING
        render.attempts += 1
        render.started_at = timezone.now()
        render.finished_at = None
        render.save(update_fields=["status", "attempts", "started_at", "finished_at"])
    return render


def render_signed_document(render_id, *, retry=True):
    """documents 佇列的 job 本體。轉檔不在交易內、不鎖訂單；retry=False（同請求內、指令）失敗就直接標 failed。

    回傳 skipped／done／superseded／failed／tampered；還有重試機會的失敗會把例外拋給 RQ 重試。"""
    from sales.services.html_pdf import browser_version, html_to_pdf

    render = claim(render_id)
    if render is None:
        return "skipped"
    try:
        with render.snapshot.open("rb") as handle:
            content = handle.read()
    except OSError as exc:
        return _failed(render, f"讀不到簽署快照：{exc}", final=True)
    if sha256(content) != render.snapshot_sha256:
        logger.error("簽署快照 SHA-256 與紀錄不符，不轉檔", extra={"signed_render": render.pk})
        return _failed(render, "簽署快照的 SHA-256 與紀錄不符，未產生 PDF。", final=True, result="tampered")
    try:
        pdf = html_to_pdf(content.decode("utf-8"), title=render.pdf_title, author=render.pdf_author,
                          timeout=RENDER_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 — 任何失敗都記進資料表；還能重試就交給 RQ
        final = not retry or render.attempts >= MAX_ATTEMPTS
        result = _failed(render, str(exc) or exc.__class__.__name__, final=final)
        if final:
            return result
        raise
    return _write_back(render, pdf, browser_version())


def _failed(render, error, *, final, result="failed"):
    from sales.models import SignedDocumentRender

    Status = SignedDocumentRender.Status
    with transaction.atomic():
        locked = SignedDocumentRender.objects.select_for_update().get(pk=render.pk)
        if locked.status != Status.RUNNING:
            return "superseded"  # 轉檔期間客人再簽一次，這筆已被取代
        locked.last_error = error[:500]
        locked.status = Status.FAILED if final else Status.PENDING
        locked.finished_at = timezone.now() if final else None
        locked.save(update_fields=["last_error", "status", "finished_at"])
    if final:
        logger.error("存檔 PDF 產生失敗（%s 次）：%s", locked.attempts, error, extra={"signed_render": locked.pk})
        notify_failure(locked)
    return result if final else "retry"


def notify_failure(render):
    """接單人、下單人與 admin 各收一次（同一筆紀錄不重複通知，dedupe 依紀錄編號）。"""
    from django.contrib.auth import get_user_model

    from sales.services.notifications import notify, order_recipients

    order = render.order
    users = order_recipients(order)
    admin = get_user_model().objects.filter(username="admin", is_superuser=True, is_active=True).first()
    if admin and admin not in users:
        users.append(admin)
    notify(
        "signed_pdf_failed", order, f"訂單 {order.number} {_label(render.document)}存檔 PDF 產生失敗",
        "簽名已經存好，列印用簽署當下的快照不受影響；系統每天凌晨會再試一次，"
        "持續失敗請系統管理員執行 render_signed_documents --retry。",
        recipients=users, dedupe_suffix=str(render.pk),
    )


def is_latest(render):
    from sales.models import SignedDocumentRender

    latest = (SignedDocumentRender.objects.filter(order_id=render.order_id, document=render.document)
              .order_by("-pk").values_list("pk", flat=True).first())
    return latest == render.pk


def _write_back(render, pdf, chromium_version):
    """短交易寫回：先鎖訂單（of=self，可空 FK 的 join 不鎖）再鎖這筆；仍有效才把 PDF 存回原附件欄位。"""
    from sales.models import OrderEvent, SalesOrder, SignatureMethod, SignedDocumentRender

    Status = SignedDocumentRender.Status
    field = _field(render.document)
    pdf_hash = sha256(pdf)
    with transaction.atomic():
        order = (SalesOrder.all_objects.select_for_update(of=("self",))
                 .select_related("source", "vehicle_model", "color").get(pk=render.order_id))
        locked = SignedDocumentRender.objects.select_for_update().get(pk=render.pk)
        current = (
            locked.status == Status.RUNNING
            and is_latest(locked)
            and getattr(order, f"{field}_method") == SignatureMethod.ELECTRONIC
            and not getattr(order, field)
            and getattr(order, f"{field}_fingerprint") == locked.fingerprint
        )
        now = timezone.now()
        if not current:
            if locked.status == Status.RUNNING:
                locked.status = Status.SUPERSEDED
                locked.finished_at = now
                locked.save(update_fields=["status", "finished_at"])
            return "superseded"
        signed_at = timezone.localtime(locked.signed_at)
        getattr(order, field).save(f"{order.number}-{locked.document}-esign-{signed_at:%Y%m%d%H%M%S}.pdf",
                                   ContentFile(pdf), save=False)
        order.save(update_fields=[field, "updated_at"])
        OrderEvent.objects.create(
            order=order,
            event_type=f"{locked.document}_esign_pdf_ready",
            description=(
                f"{_label(locked.document)}存檔 PDF 已在背景產生。檔案 SHA-256：{pdf_hash}；"
                f"簽署快照 SHA-256：{locked.snapshot_sha256}；Chromium 版本：{chromium_version or '未知'}"
            ),
            actor_name=SYSTEM_ACTOR,
        )
        locked.status = Status.DONE
        locked.pdf_sha256 = pdf_hash
        locked.last_error = ""
        locked.finished_at = now
        locked.save(update_fields=["status", "pdf_sha256", "last_error", "finished_at"])
    return "done"


# ── 補排、重試、核對（render_signed_documents 指令）──────────────────

def sweep(now=None):
    """補排：pending 超過 2 分鐘而佇列裡沒有、running 超過 5 分鐘（worker 被中斷）的，改回 pending 重新排。"""
    from sales.models import SignedDocumentRender

    Status = SignedDocumentRender.Status
    now = now or timezone.now()
    stuck = list(SignedDocumentRender.objects.filter(status=Status.RUNNING, started_at__lt=now - STALE_RUNNING)
                 .values_list("pk", flat=True))
    if stuck:
        SignedDocumentRender.objects.filter(pk__in=stuck, status=Status.RUNNING).update(status=Status.PENDING)
    pending = list(SignedDocumentRender.objects.filter(status=Status.PENDING, created_at__lt=now - STALE_PENDING)
                   .order_by("pk").values_list("pk", flat=True))
    queued = [render_id for render_id in pending if render_id in stuck or not _job_active(render_id)]
    for render_id in queued:
        _dispatch(render_id)
    return {"stuck": len(stuck), "queued": len(queued)}


def retry_failed():
    """每天重試一次失敗的（attempts 累計，不重發通知）。"""
    from sales.models import SignedDocumentRender

    Status = SignedDocumentRender.Status
    ids = list(SignedDocumentRender.objects.filter(status=Status.FAILED).order_by("pk").values_list("pk", flat=True))
    SignedDocumentRender.objects.filter(pk__in=ids, status=Status.FAILED).update(status=Status.PENDING)
    for render_id in ids:
        _dispatch(render_id)
    return {"retried": len(ids)}


def verify():
    """重算每份快照的 SHA-256；目前有效且已產生 PDF 的，另核對訂單附件的 PDF SHA-256。回傳不符的清單。"""
    from sales.models import SignedDocumentRender

    Status = SignedDocumentRender.Status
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
            continue
        stored = getattr(render.order, _field(render.document))
        if render.status == Status.DONE and stored and snapshot_is_current(render, render.order):
            try:
                with stored.open("rb") as handle:
                    if sha256(handle.read()) != render.pdf_sha256:
                        problems.append(f"{label}：存檔 PDF SHA-256 不符")
            except OSError:
                problems.append(f"{label}：讀不到存檔 PDF")
    return {"checked": checked, "problems": problems}


def integrity_summary(now=None):
    """完整性報告：產生失敗的，以及等超過 15 分鐘還沒好的。"""
    from sales.models import SignedDocumentRender

    Status = SignedDocumentRender.Status
    now = now or timezone.now()
    failed = SignedDocumentRender.objects.filter(status=Status.FAILED).select_related("order").order_by("-pk")
    waiting = SignedDocumentRender.objects.filter(
        status__in=(Status.PENDING, Status.RUNNING), created_at__lt=now - timedelta(minutes=15)).count()
    return {
        "failed": [{"number": item.order.number, "order_id": item.order_id, "document": _label(item.document),
                    "error": item.last_error, "attempts": item.attempts} for item in failed[:20]],
        "failed_count": failed.count(),
        "waiting_count": waiting,
    }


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
    """T-514：2.62.x 已電子簽署、存檔 PDF 沒產生（背景轉檔中或失敗）的單，目前有效的簽署快照；其他回傳 None。
    檔案總覽、打包下載、NAS 同步與刪除用（T-514 起新簽的單當場就有 PDF，不會走到這裡）。"""
    if document not in ("contract", "privacy") or print_source(order, document) != SNAPSHOT:
        return None
    return current_render(order, document)


def print_source(order, document):
    """§3.3 補印規則，集中在這裡（T-508 統一字型的結果可能調整）：
    - blank：未簽（含紙本上傳）印網頁空白文件；
    - pdf：已電子簽署且存檔 PDF 已產生，印 PDF（T-506 以前簽的舊單只有 PDF，也是這一類）；
    - snapshot：已電子簽署但 PDF 還沒好（產生中或失敗），印簽署當下的快照。"""
    field = _field(document)
    if not getattr(order, f"{field}_is_electronic"):
        return BLANK
    if getattr(order, field):
        return PDF
    return SNAPSHOT


def pdf_state(order, document):
    """訂單頁、附件分頁用：已電子簽署而 PDF 還沒產生時回傳 {"state": pending|failed, "render": …}，其他回傳 None。"""
    from sales.models import SignedDocumentRender

    field = _field(document)
    if not getattr(order, f"{field}_is_electronic") or getattr(order, field):
        return None
    render = current_render(order, document)
    failed = render is not None and render.status == SignedDocumentRender.Status.FAILED
    return {"state": "failed" if failed else "pending", "render": render}


def order_pdf_states(order):
    return {document: pdf_state(order, document) for document in ("contract", "privacy")}


PDF_STATE_TEXT = {"pending": "存檔 PDF 產生中", "failed": "存檔 PDF 產生失敗・已通知管理員"}
