"""證件辨識暫存（IdOcrJob）的保存期限（T-498 方案 A）。

規則寫在 docs/context/BUSINESS_RULES.md〈證件裁切與草稿範圍〉；由 `purge_id_ocr_jobs` 指令每天排程執行。
只動 IdOcrJob 與 `ocr_jobs/` 底下的暫存照片：訂單、草稿的證件照片在 `orders/id/`、`drafts/id/`，
辨識時另存一份新檔進 `ocr_jobs/`，這裡一律不碰。
"""
import logging
import posixpath
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from sales.models import IdOcrJob

logger = logging.getLogger(__name__)

OCR_JOB_PREFIX = "ocr_jobs/"
CONTENT_DAYS = 1  # 照片、辨識結果
ROW_DAYS = 7  # 資料列、沒有資料列引用的孤兒檔
PHOTO_FIELDS = ("front", "back")


def _storage():
    return IdOcrJob._meta.get_field("front").storage


def _is_ocr_job_file(name):
    """只認 `ocr_jobs/` 底下、沒有 `..` 的相對路徑。"""
    if not name or not name.startswith(OCR_JOB_PREFIX):
        return False
    normalized = posixpath.normpath(name)
    return normalized.startswith(OCR_JOB_PREFIX) and ".." not in normalized.split("/")


def _walk_files(storage, path):
    try:
        dirs, files = storage.listdir(path)
    except FileNotFoundError:
        return
    for name in files:
        yield f"{path}/{name}"
    for name in dirs:
        yield from _walk_files(storage, f"{path}/{name}")


def purge_id_ocr_jobs(now=None, dry_run=False):
    """清理過期的證件辨識暫存；回傳各項筆數。dry_run 只計算、不寫入也不刪檔。

    順序：作廢卡住的工作 → 刪照片再清欄位 → 刪資料列 → 掃孤兒檔。
    先刪檔再清欄位：刪檔失敗時保留路徑，下次排程再試。
    """
    now = now or timezone.now()
    content_cutoff = now - timedelta(days=CONTENT_DAYS)
    row_cutoff = now - timedelta(days=ROW_DAYS)
    storage = _storage()
    counts = {
        "invalidated": 0,
        "photos_deleted": 0,
        "rows_cleared": 0,
        "rows_deleted": 0,
        "orphans_deleted": 0,
        "errors": 0,
    }

    # 1. 超過 1 天還在排隊中或辨識中：改成已作廢，worker 之後跑到會直接跳過。
    stale = IdOcrJob.objects.filter(
        created_at__lt=content_cutoff,
        status__in=[IdOcrJob.Status.QUEUED, IdOcrJob.Status.RUNNING],
    )
    if dry_run:
        counts["invalidated"] = stale.count()
    else:
        counts["invalidated"] = stale.update(
            status=IdOcrJob.Status.INVALIDATED, finished_at=now, updated_at=now
        )

    # 2. 超過 1 天、任何狀態：刪照片（檔案實際存在才算），清空 result／front／back。
    #    照片刪掉後欄位還留著舊路徑，同名的新上傳可能拿到同一個路徑；新工作還在用的路徑不刪。
    in_use = set()
    for front, back in IdOcrJob.objects.filter(created_at__gte=content_cutoff).values_list("front", "back"):
        in_use.update(name for name in (front, back) if name)
    expired = (
        IdOcrJob.objects.filter(created_at__lt=content_cutoff)
        .exclude(Q(result={}) & Q(front="") & Q(back=""))
        .only("pk", "front", "back")
    )
    for job in expired.iterator():
        failed = False
        for field_name in PHOTO_FIELDS:
            name = getattr(job, field_name).name
            if not _is_ocr_job_file(name) or name in in_use or not storage.exists(name):
                continue
            counts["photos_deleted"] += 1
            if dry_run:
                continue
            try:
                storage.delete(name)
            except OSError:
                failed = True
                counts["photos_deleted"] -= 1
                counts["errors"] += 1
                logger.warning("證件辨識暫存照片刪除失敗", extra={"ocr_job": str(job.pk)})
        counts["rows_cleared"] += 1
        if dry_run:
            continue
        fields = {"result": {}, "updated_at": now}
        if not failed:
            fields.update(front="", back="")
        IdOcrJob.objects.filter(pk=job.pk).update(**fields)

    # 3. 超過 7 天：刪資料列（Django 不會連帶刪檔，照片已在上一步處理）。
    old_rows = IdOcrJob.objects.filter(created_at__lt=row_cutoff)
    if dry_run:
        counts["rows_deleted"] = old_rows.count()
    else:
        counts["rows_deleted"], _detail = old_rows.delete()

    # 4. `ocr_jobs/` 底下超過 7 天、沒有資料列引用的檔案：刪除。
    #    引用以資料庫當下的 front／back 為準；dry-run 時舊列還沒清，它們的照片已算在第 2 步，不會重複計。
    referenced = set()
    for front, back in IdOcrJob.objects.values_list("front", "back").iterator():
        referenced.update(name for name in (front, back) if name)
    for name in _walk_files(storage, OCR_JOB_PREFIX.rstrip("/")):
        if name in referenced or not _is_ocr_job_file(name):
            continue
        try:
            if storage.get_modified_time(name) >= row_cutoff:
                continue
            if not dry_run:
                storage.delete(name)
        except OSError:
            counts["errors"] += 1
            logger.warning("證件辨識孤兒檔處理失敗")
            continue
        counts["orphans_deleted"] += 1

    logger.info("證件辨識暫存清理完成", extra={"dry_run": dry_run, **counts})
    return counts
