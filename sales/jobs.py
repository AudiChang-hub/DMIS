import logging

from django.utils import timezone

from .models import IdOcrJob
from .services.id_ocr import IdOcrError, recognize_id_card


logger = logging.getLogger(__name__)


def run_report_warm_job():
    """報表中心 3 個常用頁的預設篩選先算好（T-374）；由 sales.reporting.warm.schedule_warm 排入 search 佇列。"""
    from .reporting.warm import warm_common_reports

    warm_common_reports()


def run_signed_pdf_job(render_id):
    """T-506：簽署快照在背景轉成存檔 PDF；由 documents 佇列（ocr-worker）執行，失敗由 RQ Retry 重試。"""
    from .services.signed_pdf import render_signed_document

    return render_signed_document(render_id)


def delete_id_ocr_job_files(job):
    for field_name in ("front", "back"):
        stored_file = getattr(job, field_name)
        if stored_file:
            stored_file.delete(save=False)


def run_id_ocr_job(job_id, crops=None):
    """crops：使用者在調整視窗套用的裁切參數 {"front": ..., "back": ...}（T-190）；沒有就自動偵測。"""
    job = IdOcrJob.objects.get(pk=job_id)
    if job.status == IdOcrJob.Status.INVALIDATED:
        return
    job.status = IdOcrJob.Status.RUNNING
    job.attempts += 1
    job.started_at = timezone.now()
    job.error = ""
    job.save(update_fields=["status", "attempts", "started_at", "error", "updated_at"])
    try:
        with job.front.open("rb") as front, job.back.open("rb") as back:
            result = recognize_id_card(
                front.read(),
                back.read(),
                document_type=job.document_type,
                crops=crops,
            )
    except IdOcrError as exc:
        job.status = IdOcrJob.Status.FAILED
        job.error = str(exc)
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "error", "finished_at", "updated_at"])
        if job.attempts >= 3:
            delete_id_ocr_job_files(job)
        raise
    except Exception:
        logger.exception("背景身分證 OCR 發生未預期錯誤", extra={"ocr_job": str(job_id)})
        job.status = IdOcrJob.Status.FAILED
        job.error = "辨識服務暫時無法使用，請稍後再試。"
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "error", "finished_at", "updated_at"])
        if job.attempts >= 3:
            delete_id_ocr_job_files(job)
        raise
    job.refresh_from_db(fields=["status"])
    if job.status == IdOcrJob.Status.INVALIDATED:
        return
    job.status = IdOcrJob.Status.SUCCEEDED
    job.result = result
    job.error = ""
    job.finished_at = timezone.now()
    job.save(
        update_fields=["status", "result", "error", "finished_at", "updated_at"]
    )
    # OCR 工作只需保存辨識文字；原始訂單／草稿照片另有受保護儲存。
    # 立即刪除佇列暫存副本，避免長期累積證件照片塞滿磁碟。
    delete_id_ocr_job_files(job)
