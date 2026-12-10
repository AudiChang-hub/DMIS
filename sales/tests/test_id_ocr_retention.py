"""T-498 方案 A：證件辨識暫存的保存期限（照片與辨識結果 1 天、資料列 7 天、孤兒檔 7 天）。

全部用暫存 MEDIA_ROOT 與合成小圖，不含真實證件。
"""
import os
import shutil
import tempfile
from datetime import date, timedelta
from io import BytesIO, StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from sales.jobs import run_id_ocr_job
from sales.models import IdOcrJob, OrderDraft, SalesOrder, SalesSource, VehicleColor, VehicleModel
from sales.services.id_ocr_retention import purge_id_ocr_jobs

# 每個測試類別各用一個目錄：CI 以 --parallel（Linux fork）跑時，兩個類別可能在不同行程同時執行，
# 共用目錄會被另一個類別 setUp／tearDownClass 的 rmtree 刪掉照片（T-519）。
MEDIA = tempfile.mkdtemp(prefix="t498-media-")
KEEPER_MEDIA = tempfile.mkdtemp(prefix="t498-keeper-media-")


def png_bytes(color="white"):
    stream = BytesIO()
    Image.new("RGB", (8, 8), color).save(stream, format="PNG")
    return stream.getvalue()


@override_settings(MEDIA_ROOT=MEDIA)
class IdOcrRetentionTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        shutil.rmtree(MEDIA, ignore_errors=True)
        os.makedirs(MEDIA, exist_ok=True)
        self.user = get_user_model().objects.create_superuser("t498-admin", password="test-only")
        self.storage = IdOcrJob._meta.get_field("front").storage

    def job(self, days=0, **fields):
        fields.setdefault("photo_token", "t498")
        job = IdOcrJob.objects.create(
            created_by=self.user,
            front=fields.pop("front", ContentFile(png_bytes(), name="front.png")),
            back=fields.pop("back", ContentFile(png_bytes(), name="back.png")),
            **fields,
        )
        if days:
            IdOcrJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(days=days))
        job.refresh_from_db()
        return job

    def exists(self, name):
        return bool(name) and self.storage.exists(name)

    def orphan(self, name, days):
        saved = self.storage.save(f"ocr_jobs/2026/11/{name}", ContentFile(png_bytes()))
        stamp = (timezone.now() - timedelta(days=days)).timestamp()
        os.utime(self.storage.path(saved), (stamp, stamp))
        return saved

    def test_failed_job_older_than_one_day_loses_photos_but_keeps_row(self):
        old = self.job(days=2, status=IdOcrJob.Status.FAILED, attempts=1, error="辨識失敗")
        fresh = self.job(status=IdOcrJob.Status.FAILED, attempts=1)
        old_names = (old.front.name, old.back.name)

        counts = purge_id_ocr_jobs()

        old.refresh_from_db()
        self.assertEqual(old.status, IdOcrJob.Status.FAILED)
        self.assertEqual((old.front.name, old.back.name), ("", ""))
        self.assertFalse(any(self.exists(name) for name in old_names))
        fresh.refresh_from_db()
        self.assertTrue(self.exists(fresh.front.name) and self.exists(fresh.back.name))
        self.assertEqual(counts["photos_deleted"], 2)
        self.assertEqual(counts["rows_cleared"], 1)
        self.assertEqual(counts["rows_deleted"], 0)

    @patch("sales.jobs.recognize_id_card")
    def test_stuck_queued_and_running_jobs_are_invalidated_and_worker_skips_them(self, recognize):
        queued = self.job(days=2, status=IdOcrJob.Status.QUEUED)
        running = self.job(days=2, status=IdOcrJob.Status.RUNNING, attempts=1)
        recent = self.job(status=IdOcrJob.Status.QUEUED)

        counts = purge_id_ocr_jobs()

        self.assertEqual(counts["invalidated"], 2)
        for job in (queued, running):
            job.refresh_from_db()
            self.assertEqual(job.status, IdOcrJob.Status.INVALIDATED)
            run_id_ocr_job(str(job.pk))
        recognize.assert_not_called()
        recent.refresh_from_db()
        self.assertEqual(recent.status, IdOcrJob.Status.QUEUED)
        self.assertTrue(self.exists(recent.front.name))

    def test_succeeded_job_older_than_one_day_has_result_cleared(self):
        job = self.job(
            days=2, status=IdOcrJob.Status.SUCCEEDED,
            result={"fields": {"name": "王小明", "id_number": "A123456789"}},
        )
        # 成功時照片已刪，但欄位還留著路徑：要以檔案實際存在與否判斷。
        stale_names = (job.front.name, job.back.name)
        for name in stale_names:
            self.storage.delete(name)
        recent = self.job(status=IdOcrJob.Status.SUCCEEDED, result={"fields": {"name": "李小華"}})

        counts = purge_id_ocr_jobs()

        job.refresh_from_db()
        self.assertEqual(job.result, {})
        self.assertEqual((job.front.name, job.back.name), ("", ""))
        self.assertEqual(counts["photos_deleted"], 0)
        self.assertEqual(counts["rows_cleared"], 1)
        recent.refresh_from_db()
        self.assertEqual(recent.result, {"fields": {"name": "李小華"}})
        self.assertTrue(self.exists(recent.front.name) and self.exists(recent.back.name))

    def test_new_job_reusing_an_old_stale_path_keeps_its_photos(self):
        old = self.job(days=2, status=IdOcrJob.Status.SUCCEEDED, result={"fields": {"name": "王小明"}})
        for name in (old.front.name, old.back.name):
            self.storage.delete(name)
        # 同名上傳拿到舊列還留著的同一個路徑。
        new = self.job(status=IdOcrJob.Status.QUEUED)
        self.assertEqual((new.front.name, new.back.name), (old.front.name, old.back.name))

        counts = purge_id_ocr_jobs()

        self.assertTrue(self.exists(new.front.name) and self.exists(new.back.name))
        new.refresh_from_db()
        self.assertEqual(new.status, IdOcrJob.Status.QUEUED)
        old.refresh_from_db()
        self.assertEqual((old.front.name, old.back.name, old.result), ("", "", {}))
        self.assertEqual(counts["photos_deleted"], 0)

    def test_rows_older_than_seven_days_are_deleted_in_every_status(self):
        old = [self.job(days=8, status=status) for status, _label in IdOcrJob.Status.choices]
        old_names = [name for job in old for name in (job.front.name, job.back.name)]
        keep = self.job(days=6, status=IdOcrJob.Status.FAILED)

        counts = purge_id_ocr_jobs()

        self.assertEqual(counts["rows_deleted"], len(old))
        self.assertEqual(list(IdOcrJob.objects.values_list("pk", flat=True)), [keep.pk])
        self.assertFalse(any(self.exists(name) for name in old_names))

    def test_orphan_files_older_than_seven_days_are_deleted(self):
        stale = self.orphan("stale.png", days=8)
        young = self.orphan("young.png", days=3)
        referenced = self.job(days=0)
        stamp = (timezone.now() - timedelta(days=30)).timestamp()
        os.utime(self.storage.path(referenced.front.name), (stamp, stamp))

        counts = purge_id_ocr_jobs()

        self.assertFalse(self.exists(stale))
        self.assertTrue(self.exists(young))
        self.assertTrue(self.exists(referenced.front.name))
        self.assertEqual(counts["orphans_deleted"], 1)

    def test_paths_outside_ocr_jobs_are_never_deleted(self):
        outside = [
            self.storage.save("orders/id/2026/11/front.png", ContentFile(png_bytes())),
            self.storage.save("drafts/id/2026/11/back.png", ContentFile(png_bytes())),
            self.storage.save("ocr_jobs_other/old.png", ContentFile(png_bytes())),
        ]
        stamp = (timezone.now() - timedelta(days=30)).timestamp()
        for name in outside:
            os.utime(self.storage.path(name), (stamp, stamp))
        job = self.job(days=2, status=IdOcrJob.Status.FAILED)
        IdOcrJob.objects.filter(pk=job.pk).update(front=outside[0], back="ocr_jobs/../" + outside[1])

        counts = purge_id_ocr_jobs()

        for name in outside:
            self.assertTrue(self.exists(name), name)
        self.assertEqual(counts["photos_deleted"], 0)
        self.assertEqual(counts["orphans_deleted"], 0)

    def test_dry_run_changes_nothing_and_matches_real_run(self):
        queued = self.job(days=2, status=IdOcrJob.Status.QUEUED)
        done = self.job(days=2, status=IdOcrJob.Status.SUCCEEDED, result={"fields": {"name": "王小明"}})
        self.job(days=8, status=IdOcrJob.Status.FAILED)
        orphan = self.orphan("stale.png", days=8)
        before = list(IdOcrJob.objects.order_by("pk").values())

        preview = purge_id_ocr_jobs(dry_run=True)

        self.assertEqual(list(IdOcrJob.objects.order_by("pk").values()), before)
        self.assertTrue(self.exists(orphan))
        for job in (queued, done):
            self.assertTrue(self.exists(job.front.name) and self.exists(job.back.name))
        self.assertEqual(purge_id_ocr_jobs(), preview)
        self.assertEqual(preview, {
            "invalidated": 1, "photos_deleted": 6, "rows_cleared": 3,
            "rows_deleted": 1, "orphans_deleted": 1, "errors": 0,
        })

    def test_second_run_is_a_no_op(self):
        self.job(days=2, status=IdOcrJob.Status.FAILED)
        self.orphan("stale.png", days=8)
        purge_id_ocr_jobs()
        self.assertEqual(set(purge_id_ocr_jobs().values()), {0})

    def test_delete_failure_keeps_path_for_next_run(self):
        job = self.job(days=2, status=IdOcrJob.Status.FAILED, result={"fields": {"name": "王小明"}})
        with patch.object(FileSystemStorage, "delete", side_effect=OSError("busy")):
            counts = purge_id_ocr_jobs()
        job.refresh_from_db()
        self.assertEqual(counts["errors"], 2)
        self.assertEqual(counts["photos_deleted"], 0)
        self.assertEqual(job.result, {})
        self.assertTrue(job.front.name and job.back.name)

        purge_id_ocr_jobs()
        job.refresh_from_db()
        self.assertEqual((job.front.name, job.back.name), ("", ""))

    def test_command_dry_run_and_real_run(self):
        job = self.job(days=2, status=IdOcrJob.Status.RUNNING)
        out = StringIO()
        call_command("purge_id_ocr_jobs", "--dry-run", stdout=out)
        self.assertIn("dry-run", out.getvalue())
        job.refresh_from_db()
        self.assertEqual(job.status, IdOcrJob.Status.RUNNING)
        self.assertTrue(self.exists(job.front.name))

        call_command("purge_id_ocr_jobs", stdout=StringIO())
        job.refresh_from_db()
        self.assertEqual(job.status, IdOcrJob.Status.INVALIDATED)
        self.assertEqual(job.front.name, "")

    def test_command_fails_when_files_cannot_be_deleted(self):
        self.job(days=2, status=IdOcrJob.Status.FAILED)
        with patch.object(FileSystemStorage, "delete", side_effect=OSError("busy")):
            with self.assertRaises(CommandError):
                call_command("purge_id_ocr_jobs", stdout=StringIO())


@override_settings(MEDIA_ROOT=KEEPER_MEDIA)
class IdOcrRetentionKeepsOrderAndDraftTests(TestCase):
    """使用者 2026-12-10 的條件：清理不能影響訂單與客戶資料。"""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(KEEPER_MEDIA, ignore_errors=True)

    def setUp(self):
        shutil.rmtree(KEEPER_MEDIA, ignore_errors=True)
        os.makedirs(KEEPER_MEDIA, exist_ok=True)
        self.user = get_user_model().objects.create_superuser("t498-keeper", password="test-only")
        self.client.force_login(self.user)
        model = VehicleModel.objects.create(brand="QA", name="清理車型", energy_type="gas")
        color = VehicleColor.objects.create(vehicle_model=model, name="白")
        source = SalesSource.objects.create(name="示範來源", source_type="store")
        self.order = SalesOrder.objects.create(
            source_type="store", source=source, order_date=date(2026, 12, 1), owner_type="local",
            owner_name="示範車主", owner_birth_date=date(1990, 1, 2), owner_id_number="A123456789",
            owner_phone="0900000000", owner_address="示範地址一段1號",
            vehicle_model=model, color=color, vehicle_price=70000, actual_balance=70000, calculated_balance=70000,
            payment_type="cash", delivery_method="store_pickup",
            id_front=ContentFile(png_bytes("red"), name="front.png"),
            id_back=ContentFile(png_bytes("blue"), name="back.png"),
        )
        self.draft = OrderDraft.objects.create(
            owner_account=self.user, created_by=self.user.username,
            data={"owner_name": "草稿車主", "owner_birth_date": "1991-03-15",
                  "owner_id_number": "B123456780", "owner_address": "草稿地址二段2號"},
            id_front=ContentFile(png_bytes("green"), name="front.png"),
            id_back=ContentFile(png_bytes("black"), name="back.png"),
        )

    def customer_fields(self):
        order = SalesOrder.objects.values(
            "owner_name", "owner_birth_date", "owner_id_number", "owner_address",
            "id_front", "id_back",
        ).get(pk=self.order.pk)
        draft = OrderDraft.objects.values("data", "id_front", "id_back").get(pk=self.draft.pk)
        return order, draft

    @patch("sales.views.django_rq.get_queue")
    def test_purge_keeps_order_and_draft_photos_and_customer_fields(self, get_queue):
        get_queue.return_value.count = 0
        for source in (f"draft:{self.draft.pk}", f"order:{self.order.pk}"):
            response = self.client.post(reverse("id_card_ocr"), {"source": source})
            self.assertEqual(response.status_code, 202, response.content)
        jobs = list(IdOcrJob.objects.all())
        self.assertEqual(len(jobs), 2)
        job_names = [name for job in jobs for name in (job.front.name, job.back.name)]
        self.assertTrue(all(name.startswith("ocr_jobs/") for name in job_names))
        IdOcrJob.objects.filter(pk=jobs[0].pk).update(
            created_at=timezone.now() - timedelta(days=2), status=IdOcrJob.Status.SUCCEEDED,
            result={"fields": {"name": "示範車主", "id_number": "A123456789"}},
        )
        IdOcrJob.objects.filter(pk=jobs[1].pk).update(created_at=timezone.now() - timedelta(days=8))
        # 同時有超過 7 天的孤兒掃描與資料列刪除；把訂單／草稿照片的時間也調舊，確認掃描不會碰到。
        stamp = (timezone.now() - timedelta(days=30)).timestamp()
        storage = IdOcrJob._meta.get_field("front").storage
        photos = [self.order.id_front.name, self.order.id_back.name,
                  self.draft.id_front.name, self.draft.id_back.name]
        contents = {}
        for name in photos:
            with storage.open(name) as handle:
                contents[name] = handle.read()
        for name in photos:
            os.utime(storage.path(name), (stamp, stamp))
        before = self.customer_fields()

        counts = purge_id_ocr_jobs()

        self.assertEqual(counts["photos_deleted"], 4)
        self.assertEqual(counts["rows_deleted"], 1)
        self.assertFalse(any(storage.exists(name) for name in job_names))
        self.assertEqual(self.customer_fields(), before)
        for name in photos:
            self.assertTrue(storage.exists(name), name)
            with storage.open(name) as handle:
                self.assertEqual(handle.read(), contents[name])
