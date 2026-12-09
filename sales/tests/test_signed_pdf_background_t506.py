"""T-506（使用者 2026-12-09 選 A）：簽署當下凍結 HTML 快照、簽完列印直接印快照、存檔 PDF 背景產生。

- 簽署交易內只存快照與 SHA-256、建立 SignedDocumentRender（pending），不呼叫 Chromium；PDF 欄位先留空。
- 背景轉檔：skip_locked 認領、轉檔不在交易內、寫回前檢查是否仍有效（不是就 superseded）、失敗重試與通知一次、補排。
- 快照網址：單號與編號要對得上、必須是目前有效的那份、雜湊不符回 409 不回內容；只讀；權限同列印（export）。
- 列印規則（§3.2／§3.3，判斷集中在 signed_pdf.print_source）。
- 簽名畫布倍率與「簽名太短」門檻換算（§5.3）。
鎖與交易的測試在 SignedPdfConcurrencyTests（TransactionTestCase，只在 PostgreSQL 跑：CI 的 PostgreSQL job）。
"""
import base64
import hashlib
import json
import re
import threading
import time
from datetime import timedelta
from io import BytesIO, StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.db import close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import (Notification, OrderAccountProfile, PrintCompany, SalesOrder, SignatureMethod,
                          SignedDocumentRender)
from sales.services import signed_pdf
from sales.services.document_signing import decode_signature, document_state, signature_scale
from sales.services.html_pdf import HtmlPdfError
from sales.tests import test_document_signing as signing
from sales.tests import test_order_flow as flow

Status = SignedDocumentRender.Status


def fake_pdf(text="fake"):
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.add_metadata({"/Title": text})
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


class FakeRenderer:
    """取代 html_to_pdf：記下每次呼叫與當下是否在交易內，回傳一份小 PDF。"""

    def __init__(self, error=None, during=None):
        self.calls = []
        self.error = error
        self.during = during

    def __call__(self, html, *, title="", author="", timeout=None):
        self.calls.append({"title": title, "author": author, "timeout": timeout,
                           "in_atomic": connection.in_atomic_block, "html": html})
        if self.during:
            self.during()
        if self.error:
            raise self.error
        return fake_pdf(title)


def stroke_png(scale, length=520, height=110):
    """依 signature-pad 的畫法模擬：CSS 600×200 的框、筆畫 2.6 CSS px，畫布像素 = CSS × 倍率。"""
    image = Image.new("RGBA", (int(600 * scale), int(200 * scale)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    points = [(40, 150), (40 + length * 0.3, 150 - height), (40 + length * 0.65, 150), (40 + length, 150 - height * 0.8)]
    draw.line([(x * scale, y * scale) for x, y in points], fill=(20, 20, 20, 255), width=max(1, round(2.6 * scale)))
    output = BytesIO()
    image.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


class SignedPdfBase:
    setUp_flow = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order
    sign = signing.DocumentSigningTests.sign

    def setUp(self):
        self.setUp_flow()
        self.admin = get_user_model().objects.create_superuser("admin", password="test-pass-123")

    def sign_frozen(self, order, documents=("contract", "privacy")):
        """簽署但不排程（模擬已提交、背景 job 還沒跑）。"""
        self.client.force_login(self.user)
        with mock.patch("sales.services.signed_pdf.schedule") as schedule:
            response = self.sign(order, documents=documents)
        self.assertEqual(response.status_code, 302, getattr(response, "content", b"")[:400])
        return [SignedDocumentRender.objects.get(pk=pk) for pk in schedule.call_args.args[0]]


class SigningFreezesSnapshotTests(SignedPdfBase, TestCase):
    def test_background_signing_freezes_snapshot_and_never_calls_chromium(self):
        order = self.make_order()
        renderer = FakeRenderer()
        with mock.patch("sales.services.html_pdf.html_to_pdf", renderer), \
                mock.patch("sales.services.html_pdf._render", side_effect=AssertionError("不應呼叫 Chromium")):
            started = time.monotonic()
            renders = self.sign_frozen(order)
            elapsed = time.monotonic() - started
        self.assertEqual(renderer.calls, [])
        self.assertLess(elapsed, 5)
        self.assertEqual([item.document for item in renders], ["contract", "privacy"])
        order.refresh_from_db()
        for render in renders:
            with self.subTest(document=render.document):
                field = {"contract": "signed_contract", "privacy": "privacy_consent"}[render.document]
                self.assertFalse(getattr(order, field))
                self.assertEqual(getattr(order, f"{field}_method"), SignatureMethod.ELECTRONIC)
                self.assertEqual(getattr(order, f"{field}_fingerprint"), render.fingerprint)
                self.assertEqual(render.status, Status.PENDING)
                self.assertEqual(render.layout, "html")
                with render.snapshot.open("rb") as handle:
                    content = handle.read()
                self.assertEqual(hashlib.sha256(content).hexdigest(), render.snapshot_sha256)
                self.assertTrue(render.snapshot.name.startswith("orders/signing-snapshots/"))
                html = content.decode()
                # 自給自足：樣式內嵌、簽名是 data URL、有簽署人與內容指紋，沒有 script。
                self.assertIn("<style>", html)
                self.assertIn("data:image/png;base64,", html)
                self.assertIn("簽署人 王小明", html)
                self.assertIn(render.fingerprint[:12].upper(), html)
                self.assertNotRegex(html, r"<script\b")
                self.assertEqual(document_state(order, render.document), "electronic")
                event = order.events.get(event_type=f"{render.document}_esigned")
                self.assertIn(f"簽署快照 SHA-256：{render.snapshot_sha256}", event.description)
                self.assertIn("存檔 PDF：背景產生中", event.description)
                self.assertIn("版面：網頁版", event.description)
        self.assertEqual(renders[0].contract_version, "ledger")
        self.assertEqual(renders[0].pdf_title, f"{order.number} 車輛訂購單")
        # 「電子簽署但沒檔」也算已簽：步驟、待辦、完成頁都看得到已簽。
        self.assertTrue(order.has_signed_contract)
        self.assertTrue(order.has_privacy_consent)
        self.assertTrue(order.signed_contract_is_electronic)
        self.assertEqual(order.signed_document_status, "2／2 已簽署")

    def test_without_redis_the_same_request_renders_right_after_commit(self):
        order = self.make_order()
        renderer = FakeRenderer()
        self.client.force_login(self.user)
        with mock.patch("sales.services.html_pdf.html_to_pdf", renderer):
            response = self.sign(order)
        self.assertRedirects(response, reverse("order_sign_done", args=[order.pk]))
        self.assertEqual(len(renderer.calls), 2)
        self.assertEqual({call["timeout"] for call in renderer.calls}, {signed_pdf.RENDER_TIMEOUT})
        self.assertEqual(renderer.calls[0]["title"], f"{order.number} 車輛訂購單")
        order.refresh_from_db()
        for render in SignedDocumentRender.objects.filter(order=order):
            field = {"contract": "signed_contract", "privacy": "privacy_consent"}[render.document]
            with self.subTest(document=render.document):
                self.assertEqual(render.status, Status.DONE)
                self.assertEqual(render.attempts, 1)
                stored = getattr(order, field)
                self.assertTrue(stored.name.endswith(".pdf"))
                with stored.open("rb") as handle:
                    self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), render.pdf_sha256)
                event = order.events.get(event_type=f"{render.document}_esign_pdf_ready")
                self.assertEqual(event.actor_name, "系統（背景存檔）")
                self.assertIn(f"檔案 SHA-256：{render.pdf_sha256}", event.description)
                self.assertIn(f"簽署快照 SHA-256：{render.snapshot_sha256}", event.description)
                self.assertIn("Chromium 版本：", event.description)
        # 轉好的 PDF 走既有的合併列印。
        printed = self.client.get(reverse("order_documents_print", args=[order.pk]), {"part": ["contract_customer"]})
        self.assertEqual(printed["Content-Type"], "application/pdf")

    @override_settings(REDIS_URL="redis://example.invalid:6379/0")
    def test_with_redis_enqueues_documents_queue_after_commit_with_retry(self):
        order = self.make_order()
        queue = mock.Mock()
        self.client.force_login(self.user)
        with mock.patch("django_rq.get_queue", return_value=queue) as get_queue, \
                self.captureOnCommitCallbacks(execute=True):
            response = self.sign(order)
        self.assertEqual(response.status_code, 302)
        get_queue.assert_called_with("documents")
        renders = list(SignedDocumentRender.objects.filter(order=order).order_by("pk"))
        from sales.jobs import run_signed_pdf_job
        calls = [call for call in queue.enqueue.call_args_list if call.args[0] is run_signed_pdf_job]
        self.assertEqual(len(calls), 2)
        for call, render in zip(calls, renders):
            self.assertEqual(call.args[1], render.pk)
            self.assertEqual(call.kwargs["job_id"], f"signed-pdf-{render.pk}")
            self.assertEqual(call.kwargs["job_timeout"], 90)
            self.assertEqual(call.kwargs["retry"].max, 3)
            self.assertEqual(call.kwargs["retry"].intervals, [30, 120, 600])
        self.assertTrue(all(render.status == Status.PENDING for render in renders))

    @override_settings(DMIS_SIGNED_PDF_BACKGROUND=False)
    def test_switch_off_restores_synchronous_pdf_and_creates_no_snapshot(self):
        order = self.make_order()
        renderer = FakeRenderer()
        self.client.force_login(self.user)
        with mock.patch("sales.services.html_pdf.html_to_pdf", renderer):
            self.sign(order)
        self.assertEqual(len(renderer.calls), 2)
        self.assertTrue(all(call["in_atomic"] for call in renderer.calls))
        self.assertFalse(SignedDocumentRender.objects.exists())
        order.refresh_from_db()
        self.assertTrue(order.signed_contract)
        self.assertIn("檔案 SHA-256：", order.events.get(event_type="contract_esigned").description)

    def test_signing_page_sends_canvas_scale(self):
        order = self.make_order()
        self.client.force_login(self.user)
        page = self.client.get(reverse("order_sign", args=[order.pk]))
        self.assertContains(page, 'name="signature_scale" value="1" data-signature-scale')

    def test_resigning_supersedes_previous_snapshot(self):
        order = self.make_order()
        first = self.sign_frozen(order, documents=("contract",))[0]
        second = self.sign_frozen(order, documents=("contract",))[0]
        first.refresh_from_db()
        self.assertEqual(first.status, Status.SUPERSEDED)
        self.assertEqual(signed_pdf.render_signed_document(first.pk), "skipped")
        with mock.patch("sales.services.html_pdf.html_to_pdf", FakeRenderer()):
            self.assertEqual(signed_pdf.render_signed_document(second.pk), "done")


class BackgroundRenderTests(SignedPdfBase, TestCase):
    def test_paper_upload_meanwhile_is_not_overwritten(self):
        order = self.make_order()
        render = self.sign_frozen(order, documents=("contract",))[0]
        SalesOrder.objects.filter(pk=order.pk).update(signed_contract_method=SignatureMethod.PAPER)
        order.refresh_from_db()
        order.signed_contract.save("paper.pdf", ContentFile(b"paper"), save=True)
        with mock.patch("sales.services.html_pdf.html_to_pdf", FakeRenderer()):
            self.assertEqual(signed_pdf.render_signed_document(render.pk), "superseded")
        render.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(render.status, Status.SUPERSEDED)
        with order.signed_contract.open("rb") as handle:
            self.assertEqual(handle.read(), b"paper")
        self.assertFalse(order.events.filter(event_type="contract_esign_pdf_ready").exists())

    def test_failures_retry_then_fail_and_notify_once(self):
        order = self.make_order()
        render = self.sign_frozen(order, documents=("contract",))[0]
        renderer = FakeRenderer(error=HtmlPdfError("文件產生逾時，請稍後再試一次。"))
        with mock.patch("sales.services.html_pdf.html_to_pdf", renderer):
            for attempt in range(1, signed_pdf.MAX_ATTEMPTS):
                with self.subTest(attempt=attempt), self.assertRaises(HtmlPdfError):
                    signed_pdf.render_signed_document(render.pk)
                render.refresh_from_db()
                self.assertEqual((render.status, render.attempts), (Status.PENDING, attempt))
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(signed_pdf.render_signed_document(render.pk), "failed")
            render.refresh_from_db()
            self.assertEqual((render.status, render.attempts), (Status.FAILED, signed_pdf.MAX_ATTEMPTS))
            self.assertIn("逾時", render.last_error)
            notices = Notification.objects.filter(event_key="signed_pdf_failed")
            self.assertEqual(set(notices.values_list("recipient__username", flat=True)), {"admin"})
            # 每天重試：仍失敗不重發通知。
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(signed_pdf.retry_failed(), {"retried": 1})
        render.refresh_from_db()
        self.assertEqual((render.status, render.attempts), (Status.FAILED, signed_pdf.MAX_ATTEMPTS + 1))
        self.assertEqual(Notification.objects.filter(event_key="signed_pdf_failed").count(), 1)
        # 失敗後仍可用快照列印，訂單頁標示失敗。
        self.client.force_login(self.user)
        page = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(page, "存檔 PDF 產生失敗・已通知管理員")
        self.assertEqual(signed_pdf.integrity_summary()["failed_count"], 1)

    def test_sweep_requeues_lost_pending_and_stuck_running(self):
        order = self.make_order()
        contract, privacy = self.sign_frozen(order)
        old = timezone.now() - timedelta(minutes=30)
        SignedDocumentRender.objects.filter(pk=contract.pk).update(created_at=old)
        SignedDocumentRender.objects.filter(pk=privacy.pk).update(created_at=old, status=Status.RUNNING, started_at=old)
        fresh = self.sign_frozen(self.make_order(), documents=("contract",))[0]
        renderer = FakeRenderer()
        out = StringIO()
        with mock.patch("sales.services.html_pdf.html_to_pdf", renderer):
            call_command("render_signed_documents", "--sweep", stdout=out)
        self.assertIn("卡住改回等待 1 筆；重新排入 2 筆", out.getvalue())
        self.assertEqual(SignedDocumentRender.objects.get(pk=contract.pk).status, Status.DONE)
        self.assertEqual(SignedDocumentRender.objects.get(pk=privacy.pk).status, Status.DONE)
        # 剛簽的（不到 2 分鐘）不補排，留給原本的 job。
        self.assertEqual(SignedDocumentRender.objects.get(pk=fresh.pk).status, Status.PENDING)

    def test_tampered_snapshot_is_never_rendered_and_verify_reports_it(self):
        order = self.make_order()
        render = self.sign_frozen(order, documents=("privacy",))[0]
        out = StringIO()
        call_command("render_signed_documents", "--verify", stdout=out)
        self.assertIn("核對 1 份簽署快照；不符 0 份", out.getvalue())
        render.snapshot.storage.delete(render.snapshot.name)
        render.snapshot.storage.save(render.snapshot.name, ContentFile(b"<html>changed</html>"))
        renderer = FakeRenderer()
        with mock.patch("sales.services.html_pdf.html_to_pdf", renderer):
            self.assertEqual(signed_pdf.render_signed_document(render.pk), "tampered")
        self.assertEqual(renderer.calls, [])
        render.refresh_from_db()
        self.assertEqual(render.status, Status.FAILED)
        with self.assertRaises(CommandError):
            call_command("render_signed_documents", "--verify", stdout=StringIO())

    def test_order_page_shows_pending_state_and_links_snapshot(self):
        order = self.make_order()
        contract, _privacy = self.sign_frozen(order)
        page = self.client.get(reverse("order_detail", args=[order.pk]))
        snapshot_url = reverse("order_signed_snapshot", args=[order.pk, contract.pk])
        self.assertContains(page, "存檔 PDF 產生中")
        self.assertContains(page, f'href="{snapshot_url}"')
        self.assertContains(page, '<small class="slot-row__note">存檔 PDF 產生中</small>')  # 附件分頁的文件格


class SnapshotUrlTests(SignedPdfBase, TestCase):
    def setUp(self):
        super().setUp()
        self.order = self.make_order()
        self.contract, self.privacy = self.sign_frozen(self.order)
        self.url = reverse("order_signed_snapshot", args=[self.order.pk, self.contract.pk])

    def test_returns_stored_bytes_with_locked_down_headers_and_no_writes(self):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        with self.contract.snapshot.open("rb") as handle:
            self.assertEqual(response.content, handle.read())
        self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("private", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["Content-Security-Policy"],
                         "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox")
        self.assertEqual(response["X-Frame-Options"], "DENY")
        writes = [q["sql"] for q in ctx.captured_queries
                  if re.match(r"^\s*(INSERT|UPDATE|DELETE)", q["sql"], re.I) and "django_session" not in q["sql"]]
        self.assertEqual(writes, [])
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_other_order_superseded_and_paper_return_404(self):
        other = self.make_order()
        self.assertEqual(self.client.get(reverse("order_signed_snapshot", args=[other.pk, self.contract.pk])).status_code, 404)
        # 改上傳紙本：快照不再有效。
        SalesOrder.objects.filter(pk=self.order.pk).update(privacy_consent_method=SignatureMethod.PAPER)
        privacy_url = reverse("order_signed_snapshot", args=[self.order.pk, self.privacy.pk])
        self.assertEqual(self.client.get(privacy_url).status_code, 404)
        # 再簽一次：舊的被取代。
        newer = self.sign_frozen(self.order, documents=("contract",))[0]
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(reverse("order_signed_snapshot", args=[self.order.pk, newer.pk])).status_code, 200)

    def test_tampered_snapshot_returns_409_without_content_and_notifies_admin_once(self):
        storage, name = self.contract.snapshot.storage, self.contract.snapshot.name
        storage.delete(name)
        storage.save(name, ContentFile("<html><body>竄改後的內容</body></html>".encode()))
        with self.assertLogs("sales.views", level="ERROR"), self.captureOnCommitCallbacks(execute=True):
            first = self.client.get(self.url)
        self.assertEqual(first.status_code, 409)
        self.assertNotIn("竄改後的內容", first.content.decode())
        with self.assertLogs("sales.views", level="ERROR"), self.captureOnCommitCallbacks(execute=True):
            self.client.get(self.url)
        self.assertEqual(Notification.objects.filter(event_key="signed_snapshot_tampered").count(), 1)

    def test_requires_export_permission(self):
        clerk = get_user_model().objects.create_user("t506-clerk")
        UserAccessState.objects.create(user=clerk, configured=True)
        grant = ScreenAccessGrant.objects.create(user=clerk, screen_key="orders", view=True, operate=True)
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        grant.export = True
        grant.save()
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_own_scope_cannot_open_other_accounts_snapshot(self):
        """訂單範圍同列印：order_scope＝own 只能取本人開的單的快照，看不到的單一律 404。"""
        clerk = get_user_model().objects.create_user("t506-own-clerk")
        OrderAccountProfile.objects.create(user=clerk, order_scope="own")
        UserAccessState.objects.create(user=clerk, configured=True)
        ScreenAccessGrant.objects.create(user=clerk, screen_key="orders", view=True, operate=True, export=True)
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        SalesOrder.objects.filter(pk=self.order.pk).update(submitted_by=clerk)
        self.assertEqual(self.client.get(self.url).status_code, 200)


class PrintRuleTests(SignedPdfBase, TestCase):
    """§3.2 表格每一列；判斷集中在 signed_pdf.print_source（§3.3）。"""

    def print_parts(self, order, parts, method="post"):
        url = reverse("order_documents_print", args=[order.pk])
        return getattr(self.client, method)(url, {"part": parts})

    def sources(self, response):
        match = re.search(r'<script id="signed-print-sources" type="application/json">(.*?)</script>',
                          response.content.decode(), re.S)
        return json.loads(match.group(1))

    def test_print_source_rule(self):
        order = self.make_order()
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.BLANK)
        self.sign_frozen(order, documents=("contract",))
        order.refresh_from_db()
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.SNAPSHOT)
        order.signed_contract.save("x.pdf", ContentFile(fake_pdf()), save=True)
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.PDF)
        SalesOrder.objects.filter(pk=order.pk).update(signed_contract_method=SignatureMethod.PAPER)
        order.refresh_from_db()
        self.assertEqual(signed_pdf.print_source(order, "contract"), signed_pdf.BLANK)

    def test_all_unsigned_prints_web_page(self):
        order = self.make_order()
        self.client.force_login(self.user)
        response = self.print_parts(order, ["contract_store", "privacy"])
        self.assertTrue(response["Content-Type"].startswith("text/html"))
        self.assertContains(response, 'data-order-doc="privacy"')
        self.assertNotContains(response, "signed-print-sources")

    def test_signed_with_pdf_ready_uses_existing_pdf_merge(self):
        order = self.make_order()
        self.client.force_login(self.user)
        with mock.patch("sales.services.html_pdf.html_to_pdf", FakeRenderer()):
            self.sign(order)
        response = self.print_parts(order, ["contract_customer", "privacy"])
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_pdf_not_ready_prints_snapshot_page_without_waiting(self):
        order = self.make_order()
        contract, privacy = self.sign_frozen(order)
        with mock.patch("sales.services.html_pdf.html_to_pdf", side_effect=AssertionError("列印不應轉檔")):
            response = self.print_parts(order, ["contract_customer", "privacy"])
        self.assertTrue(response["Content-Type"].startswith("text/html"))
        self.assertEqual(response["Cache-Control"], "private, no-store, max-age=0")
        self.assertContains(response, "客人簽署當下保存的內容")
        self.assertEqual(self.sources(response), [
            {"kind": "snapshot", "label": "車輛訂購單", "keep": ["customer"],
             "url": reverse("order_signed_snapshot", args=[order.pk, contract.pk])},
            {"kind": "snapshot", "label": "個人資料使用同意書", "keep": [],
             "url": reverse("order_signed_snapshot", args=[order.pk, privacy.pk])},
        ])
        self.assertContains(response, "js/signed-snapshot-print.js")

    def test_snapshot_page_also_uses_snapshot_for_documents_whose_pdf_is_ready(self):
        order = self.make_order()
        contract, privacy = self.sign_frozen(order)
        with mock.patch("sales.services.html_pdf.html_to_pdf", FakeRenderer()):
            signed_pdf.render_signed_document(contract.pk)
        response = self.print_parts(order, ["contract_store", "contract_customer", "privacy"])
        self.assertEqual([item["kind"] for item in self.sources(response)], ["snapshot", "snapshot"])
        self.assertEqual(self.sources(response)[0]["keep"], ["store", "customer"])

    def test_mixed_with_unsigned_document_adds_blank_into_same_frame(self):
        order = self.make_order()
        self.sign_frozen(order, documents=("contract",))
        response = self.print_parts(order, ["contract_customer", "privacy"])
        self.assertEqual([item["kind"] for item in self.sources(response)], ["snapshot", "blank"])
        html = response.content.decode()
        self.assertIn('<template id="signed-print-blank-0">', html)
        self.assertIn('<template id="signed-print-blank-style">', html)
        self.assertEqual(html.count('data-order-doc="privacy"'), 1)

    def test_old_order_with_pdf_only_gets_archive_pdf_button(self):
        order = self.make_order()
        self.sign_frozen(order, documents=("contract",))
        # T-506 以前簽的個資同意書：只有存檔 PDF，沒有快照。
        order.refresh_from_db()
        order.privacy_consent.save("old.pdf", ContentFile(fake_pdf()), save=False)
        order.privacy_consent_method = SignatureMethod.ELECTRONIC
        order.privacy_consent_fingerprint = order.document_fingerprint("privacy")
        order.save()
        response = self.print_parts(order, ["contract_customer", "privacy"], method="get")
        self.assertEqual([item["kind"] for item in self.sources(response)], ["snapshot"])
        self.assertContains(response, "列印存檔 PDF")
        self.assertContains(response, reverse("order_documents_print", args=[order.pk]) + "?part=privacy")
        self.assertContains(response, "data-legacy-pdf-notice")

    def test_tax_consent_prints_separately_from_snapshot_page(self):
        self.model.brand = "SUZUKI"
        self.model.save()
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(is_trade_in_subsidy=True)
        self.sign_frozen(order, documents=("contract",))
        response = self.print_parts(order, ["contract_customer", "tax_consent"])
        self.assertContains(response, "列印欣鈴退稅同意書（PDF）")
        self.assertContains(response, "data-tax-consent-notice")
        self.assertContains(response, 'method="post"')
        self.assertContains(response, 'name="part" value="tax_consent"')


class SignatureClarityTests(TestCase):
    def test_scale_three_gives_three_times_the_pixels(self):
        def cropped(scale):
            return Image.open(BytesIO(decode_signature(stroke_png(scale), scale))).size

        one, three = cropped(1), cropped(3)
        pad = 16  # 裁切時四邊各留 8 px
        self.assertAlmostEqual((three[0] - pad) / (one[0] - pad), 3, delta=0.15)
        self.assertAlmostEqual((three[1] - pad) / (one[1] - pad), 3, delta=0.2)

    def test_too_short_judgement_is_the_same_at_one_and_three_times(self):
        short = {"length": 18, "height": 6}
        for scale in (1, 3):
            with self.subTest(scale=scale):
                with self.assertRaises(ValidationError):
                    decode_signature(stroke_png(scale, **short), scale)
                self.assertTrue(decode_signature(stroke_png(scale), scale))
        # 不換算門檻的話，3 倍畫布上的同一筆短簽名會被放過。
        self.assertTrue(decode_signature(stroke_png(3, **short), 1))

    def test_small_signature_at_three_times_is_at_least_376_dpi(self):
        # 個資同意書簽名最高印 0.55 吋（訂購單 0.48 吋）；小簽名墨跡高約 63 CSS px。
        height = Image.open(BytesIO(decode_signature(stroke_png(3, height=63), 3))).size[1]
        self.assertGreaterEqual(height / 0.55, 376)

    def test_wide_desktop_pad_at_three_times_is_accepted(self):
        # 桌機簽名框 1338×240 CSS px，3 倍＝4014×720，超過舊的 4000 px 長邊上限，不能被拒收。
        image = Image.new("RGBA", (4014, 720), (0, 0, 0, 0))
        ImageDraw.Draw(image).line([(300, 500), (1500, 200), (2800, 520)], fill=(20, 20, 20, 255), width=8)
        output = BytesIO()
        image.save(output, format="PNG")
        self.assertTrue(decode_signature("data:image/png;base64," + base64.b64encode(output.getvalue()).decode(), 3))

    def test_canvas_over_pixel_limit_is_rejected(self):
        output = BytesIO()
        Image.new("RGBA", (12000, 1400), (0, 0, 0, 0)).save(output, format="PNG")
        with self.assertRaisesMessage(ValidationError, "簽名格式不正確"):
            decode_signature("data:image/png;base64," + base64.b64encode(output.getvalue()).decode(), 3)

    def test_scale_is_clamped_to_one_to_four(self):
        self.assertEqual(signature_scale(None), 1)
        self.assertEqual(signature_scale("abc"), 1)
        self.assertEqual(signature_scale("nan"), 1)
        self.assertEqual(signature_scale("0.5"), 1)
        self.assertEqual(signature_scale("3"), 3)
        self.assertEqual(signature_scale("9"), 4)


class SignedPdfImageTests(SignedPdfBase, TestCase):
    """真的用 Chromium 轉一次：PDF 內只有簽名圖，像素等於存下的簽名 PNG（不壓縮、不縮圖）。"""

    def test_pdf_only_embeds_signature_png_at_full_size(self):
        order = self.make_order()
        self.client.force_login(self.user)
        response = self.sign(order, documents=("contract",), signature=stroke_png(3), signature_scale="3")
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        render = SignedDocumentRender.objects.get(order=order)
        self.assertEqual(render.status, Status.DONE, render.last_error)
        with render.snapshot.open("rb") as handle:
            signature = re.search(r'src="data:image/png;base64,([^"]+)"', handle.read().decode())
        png = Image.open(BytesIO(base64.b64decode(signature.group(1))))
        with order.signed_contract.open("rb") as handle:
            pages = PdfReader(BytesIO(handle.read())).pages
        images = [image for page in pages for image in page.images]
        self.assertEqual(len(images), 2)  # 兩聯各一張簽名，沒有其他點陣圖
        for image in images:
            self.assertEqual(image.image.size, png.size)


@skipUnlessDBFeature("has_select_for_update_skip_locked", "has_select_for_update_nowait", "has_select_for_update_of")
class SignedPdfConcurrencyTests(SignedPdfBase, TransactionTestCase):
    """鎖與交易：只在 PostgreSQL 跑（CI 的 PostgreSQL job）。"""

    def setUp(self):
        super().setUp()
        # TransactionTestCase 每個測試後清空資料表，migration 0148 種下的本店公司（key="home"）會被清掉，
        # 簽署頁就回 409「請先確認開單公司」。這裡補回一筆（TestCase 的測試靠 migration 那筆，不受影響）。
        PrintCompany.objects.update_or_create(key="home", defaults=dict(
            legal_name="測試機車行", tax_id="12345678", address="測試地址", phone="02-1234"))

    def test_signing_is_fast_and_rendering_runs_outside_transaction_without_order_lock(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(source=None)  # 可空外鍵：寫回時 of=self 不鎖 join 的表
        locked_elsewhere = []

        def try_lock_order():
            def worker():
                close_old_connections()
                try:
                    with transaction.atomic():
                        SalesOrder.objects.select_for_update(nowait=True).get(pk=order.pk)
                    locked_elsewhere.append(True)
                except Exception as exc:  # noqa: BLE001
                    locked_elsewhere.append(exc)
                finally:
                    close_old_connections()
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(10)

        renderer = FakeRenderer(during=try_lock_order)
        self.client.force_login(self.user)
        # 先開一次簽署頁（同一組模板），量的是按下簽署後的時間，不含第一次載入模板。
        self.assertEqual(self.client.get(reverse("order_sign", args=[order.pk])).status_code, 200)
        with mock.patch("sales.services.html_pdf._render", side_effect=AssertionError("簽署不應呼叫 Chromium")):
            with mock.patch("sales.services.signed_pdf.schedule") as schedule:
                started = time.monotonic()
                response = self.sign(order)
                elapsed = time.monotonic() - started
        self.assertEqual(response.status_code, 302)
        self.assertLess(elapsed, 1)
        with mock.patch("sales.services.html_pdf.html_to_pdf", renderer):
            for render_id in schedule.call_args.args[0]:
                self.assertEqual(signed_pdf.render_signed_document(render_id), "done")
        self.assertEqual([call["in_atomic"] for call in renderer.calls], [False, False])
        self.assertEqual(locked_elsewhere, [True, True])
        order.refresh_from_db()
        self.assertTrue(order.signed_contract and order.privacy_consent)

    def test_only_one_of_two_concurrent_workers_renders(self):
        order = self.make_order()
        render = self.sign_frozen(order, documents=("contract",))[0]
        renderer = FakeRenderer(during=lambda: time.sleep(0.3))
        barrier = threading.Barrier(2)
        results = []

        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                results.append(signed_pdf.render_signed_document(render.pk))
            finally:
                close_old_connections()

        with mock.patch("sales.services.html_pdf.html_to_pdf", renderer):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(20)
        self.assertCountEqual(results, ["done", "skipped"])
        self.assertEqual(len(renderer.calls), 1)

    def test_claim_skips_row_locked_by_another_worker(self):
        order = self.make_order()
        render = self.sign_frozen(order, documents=("privacy",))[0]
        held, release, claimed = threading.Event(), threading.Event(), []

        def holder():
            close_old_connections()
            try:
                with transaction.atomic():
                    SignedDocumentRender.objects.select_for_update().get(pk=render.pk)
                    held.set()
                    release.wait(10)
            finally:
                close_old_connections()

        thread = threading.Thread(target=holder)
        thread.start()
        self.assertTrue(held.wait(10))
        started = time.monotonic()
        claimed.append(signed_pdf.claim(render.pk))
        self.assertLess(time.monotonic() - started, 2)  # skip_locked：不等鎖
        release.set()
        thread.join(10)
        self.assertIsNone(claimed[0])
        self.assertIsNotNone(signed_pdf.claim(render.pk))
        self.assertIsNone(signed_pdf.claim(render.pk))  # 已是 running

    def test_resign_while_rendering_marks_old_render_superseded(self):
        order = self.make_order()
        render = self.sign_frozen(order, documents=("contract",))[0]

        def resign():
            def worker():
                close_old_connections()
                try:
                    self.sign_frozen(order, documents=("contract",))
                finally:
                    close_old_connections()
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(20)

        with mock.patch("sales.services.html_pdf.html_to_pdf", FakeRenderer(during=resign)):
            self.assertEqual(signed_pdf.render_signed_document(render.pk), "superseded")
        render.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(render.status, Status.SUPERSEDED)
        self.assertFalse(order.signed_contract)
        latest = signed_pdf.latest_render(order, "contract")
        self.assertEqual(latest.status, Status.PENDING)
        self.assertEqual(order.signed_contract_fingerprint, latest.fingerprint)
