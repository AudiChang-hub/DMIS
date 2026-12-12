import re
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook
from PIL import Image
from pypdf import PdfReader, PdfWriter

from sales.services.order_steps import order_step_url
from sales.forms import (
    AccessoryFormSet,
    AccessoryLineForm,
    OtherFeeFormSet,
    OtherFeeLineForm,
    PaymentRecordForm,
    SalesOrderForm,
)
from sales.models import (
    AccessoryProduct,
    AccessoryLine,
    OrderChange,
    OrderEvent,
    OrderOperationsProfile,
    OtherFeeLine,
    InstallmentCompany,
    InstallmentPlanOption,
    InstallmentPlanVersion,
    RegistrationDocument,
    PaymentRecord,
    SalesOrder,
    SalesSource,
    Store,
    SubsidyDocument,
    SubsidyItem,
    SubsidyProgram,
    VehicleBrand,
    VehicleColor,
    VehicleFactoryModelCode,
    VehicleInventory,
    VehicleInventoryHistory,
    VehicleModel,
    VehicleModelFamily,
    VehiclePriceVersion,
    VehicleSettlementCostRule,
)
from sales.forms import RegistrationStageForm
from sales.services.secret_fields import decrypt_secret
from sales.services.vehicle_model_family import correct_vehicle_model_year
from sales.tests.campaign_helpers import legacy_incentive_rule
from sales.tests.order_document_page import print_pages, signed_document
from sales.tests.order_form_page import order_form_text


def uploaded_test_pdf(filename="document.pdf"):
    stream = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=200)
    writer.write(stream)
    return SimpleUploadedFile(
        filename, stream.getvalue(), content_type="application/pdf"
    )


def uploaded_test_jpeg(filename="photo.jpg"):
    stream = BytesIO()
    Image.new("RGB", (32, 24), "white").save(stream, format="JPEG")
    return SimpleUploadedFile(filename, stream.getvalue(), content_type="image/jpeg")


def uploaded_test_xlsx(filename="document.xlsx"):
    stream = BytesIO()
    workbook = Workbook()
    workbook.active["A1"] = "測試"
    workbook.save(stream)
    return SimpleUploadedFile(
        filename,
        stream.getvalue(),
        content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
    )


class OrderFlowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="tester", password="test-pass-123"
        )
        self.store_a = Store.objects.create(name="總店", code="HQ")
        self.store_b = Store.objects.create(name="二店", code="B02")
        self.dealer = SalesSource.objects.create(
            name="測試車行",
            source_type=SalesSource.SourceType.DEALER,
        )
        self.model = VehicleModel.objects.create(
            brand="測試廠牌", name="通勤 125", energy_type=VehicleModel.EnergyType.GAS
        )
        self.color = VehicleColor.objects.create(
            vehicle_model=self.model, name="白"
        )
        self.settlement_rule = VehicleSettlementCostRule.objects.create(
            vehicle_model=self.model,
            amount=Decimal("60000"),
            effective_from=date(2026, 1, 1),
        )
        self.vehicle = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-001",
            ownership_store=self.store_b,
            location_store=self.store_b,
        )

    def make_order(self, signed=False):
        from sales.services.print_company import initialize_company
        order = SalesOrder(
            owner_name="王小明",
            owner_phone="0912345678",
            owner_address="新北市測試區",
            owner_id_number="A123456789",
            vehicle_model=self.model,
            color=self.color,
            vehicle_price=Decimal("79800"),
            deposit_amount=Decimal("4600"),
            actual_balance=Decimal("75200"),
            id_verified=True,
            status=SalesOrder.Status.ALLOCATION_PENDING,
        )
        initialize_company(order, self.user)
        if signed:
            order.signed_contract = SimpleUploadedFile(
                "signed.pdf", b"signed contract", content_type="application/pdf"
            )
            order.status = SalesOrder.Status.ALLOCATION_PENDING
        order.save()
        order.calculated_balance = order.calculate_balance()
        order.save(update_fields=["calculated_balance", "updated_at"])
        return order

    def assert_vehicle_model_business_redirect(self, response, vehicle_model):
        # 儲存後留在機種工作區的「規格與車色」分頁；售價等設定在上方分頁。
        expected = reverse("vehicle_model_edit", args=[vehicle_model.pk])
        if getattr(response, "redirect_chain", None):
            self.assertEqual(response.redirect_chain[-1][0], expected)
            return
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], expected)

    def test_unsigned_contract_can_allocate(self):
        order = self.make_order(signed=False)

        order.allocate(self.vehicle)

        self.vehicle.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.vehicle.status, VehicleInventory.Status.RESERVED)
        self.assertEqual(order.status, SalesOrder.Status.ALLOCATED)

    def test_edit_page_remains_available_after_delivery(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_detail", args=[order.pk]), {"tab": "order"})
        self.assertEqual(response.status_code, 200)
        content = order_form_text(response)
        # 1.82.0：訂單頁直接編輯並自動儲存，沒有「編輯訂單」按鈕與取消／儲存鈕；領牌日由領牌步驟維護。
        self.assertIn('id="order-form"', content)
        self.assertIn("data-inline-order", content)
        self.assertNotIn("取消修改", content)
        self.assertNotIn(">編輯訂單</a>", content)
        self.assertIn("beforeunload", content)
        self.assertIn('<input type="hidden" name="registration_date"', content)

        order.status = SalesOrder.Status.DELIVERED_DOCS_PENDING
        order.save(update_fields=["status", "updated_at"])
        delivered = self.client.get(reverse("order_detail", args=[order.pk]), {"tab": "order"})
        self.assertEqual(delivered.status_code, 200)
        self.assertContains(delivered, "完成後修正")

    def test_order_detail_uses_consistent_section_spacing(self):
        css = (
            __import__("pathlib").Path("static/css/app.css").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn(
            ".detail-grid { display: grid; grid-template-columns: 1fr 1fr; margin-bottom: var(--stack-gap); gap: var(--stack-gap); }",
            css,
        )

    def test_order_detail_formats_money_for_quick_recognition(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_detail", args=[order.pk]))

        self.assertContains(response, "$79,800")
        self.assertContains(response, "$75,200")

    def test_desktop_and_mobile_use_distinct_page_shells(self):
        from pathlib import Path

        css = Path("static/css/app.css").read_text(encoding="utf-8")
        base = Path("templates/base.html").read_text(encoding="utf-8")
        detail = Path("templates/sales/order_detail.html").read_text(encoding="utf-8")
        form = Path("templates/sales/_order_form_content.html").read_text(encoding="utf-8")
        form_shell = Path("templates/sales/order_form.html").read_text(encoding="utf-8")

        self.assertIn("--shell-wide: 1560px", css)
        self.assertIn(".page-shell--wide { max-width: var(--shell-wide); }", css)
        self.assertIn("width: min(100% - 24px, 700px)", css)
        self.assertIn('class="app-header-inner"', base)
        self.assertIn('class="brand-copy"', base)
        self.assertIn("data-brand-clock", base)
        self.assertIn("brand-clock.js' %}\"", base)
        self.assertNotIn("brand-clock.js' %}?v=", base)
        self.assertNotIn('class="brand-mark"', base)
        self.assertIn("app.css' %}\"", base)
        self.assertNotIn("app.css' %}?v=", base)
        self.assertIn("app-update.js' %}\"", base)
        self.assertNotIn("app-update.js' %}?v=", base)
        self.assertIn("page-shell--wide", detail)
        self.assertIn("page-shell--form", form_shell)
        self.assertIn(
            "grid-template-columns: repeat(6, minmax(0, 1fr));",
            css,
        )
        self.assertIn("overflow-x: auto;", css)

    def test_primary_pages_have_consistent_context_navigation(self):
        self.client.force_login(self.user)
        order = self.make_order()

        for route in (
            reverse("inventory_list"),
            reverse("inventory_create"),
            reverse("order_create"),
            reverse("order_detail", args=[order.pk]),
        ):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'class="page-context-nav"')

        # 上一層就是首頁的第一層頁面不放返回列，主選單的「首頁」就是返回。
        for route_name in ("dashboard", "order_list", "data_maintenance", "operations_report"):
            with self.subTest(route_name=route_name):
                response = self.client.get(reverse(route_name))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'class="page-context-nav"')

    def inventory_payload(self, vehicle=None, **overrides):
        vehicle = vehicle or self.vehicle
        payload = {
            "vehicle_model": vehicle.vehicle_model_id,
            "color": vehicle.color_id,
            "engine_number": vehicle.engine_number or "",
            "frame_number": vehicle.frame_number or "",
            "current_dealer": vehicle.current_dealer_id or "",
            "received_on": vehicle.received_on.isoformat(),
            "condition_note": vehicle.condition_note,
            "condition_resolution": vehicle.condition_resolution,
        }
        payload.update(overrides)
        return payload

    def test_available_inventory_can_be_edited(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("inventory_edit", args=[self.vehicle.pk]),
            self.inventory_payload(
                engine_number="eng-updated",
                current_dealer=self.dealer.pk,
                condition_note="到店檢查正常",
            ),
        )

        self.assertRedirects(response, reverse("inventory_list"))
        self.vehicle.refresh_from_db()
        self.assertEqual(self.vehicle.engine_number, "ENG-UPDATED")
        self.assertEqual(self.vehicle.current_dealer, self.dealer)
        self.assertEqual(self.vehicle.actual_location_label, "測試車行")
        self.assertEqual(self.vehicle.condition_note, "到店檢查正常")
        history = self.vehicle.history_entries.get()
        self.assertEqual(
            history.event_type,
            VehicleInventoryHistory.EventType.TRANSFERRED,
        )
        self.assertEqual(history.from_location_label, "本店")
        self.assertEqual(history.to_location_label, "測試車行")
        self.assertEqual(history.actor_name, "tester")
        self.assertEqual(history.reason, "")
        self.assertEqual(
            history.condition_note_snapshot,
            "到店檢查正常",
        )

    def test_inventory_edit_records_optional_reason_and_friendly_changes(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("inventory_edit", args=[self.vehicle.pk]),
            self.inventory_payload(
                condition_note="右側車殼刮傷",
                condition_resolution="已安排補漆",
            ),
        )

        self.assertRedirects(response, reverse("inventory_list"))
        history = self.vehicle.history_entries.get()
        self.assertEqual(
            history.event_type,
            VehicleInventoryHistory.EventType.UPDATED,
        )
        self.assertEqual(history.reason, "")
        self.assertEqual(history.changes["condition_note"]["label"], "車況說明")
        self.assertEqual(history.changes["condition_note"]["after"], "右側車殼刮傷")

    def test_vehicle_model_edit_separates_specs_from_business_settings(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_edit", args=[self.model.pk]))

        self.assertEqual(response.status_code, 200)
        # 商務設定改為機種工作區的分頁，不在規格頁混入表單。
        self.assertContains(response, ">售價<")
        self.assertContains(response, ">傭金與獎勵<")
        self.assertContains(response, ">原廠獎勵與補助<")
        self.assertContains(response, 'name="motor_power_kw"')
        self.assertContains(response, 'name="horsepower_hp"')
        self.assertNotContains(response, 'name="suggested_price"')
        self.assertNotContains(response, 'name="price-suggested_retail_price"')
        self.assertContains(
            response,
            reverse("vehicle_model_price_versions", args=[self.model.pk]),
        )

    def test_vehicle_model_edit_links_installment_tab_with_version_count(self):
        company = InstallmentCompany.objects.create(name="和潤")
        current = InstallmentPlanVersion.objects.create(
            vehicle_model=self.model,
            effective_from=timezone.localdate(),
        )
        InstallmentPlanOption.objects.create(
            version=current,
            periods=24,
            monthly_amount=Decimal("1537"),
            company=company,
            opening_fee=Decimal("2000"),
        )
        future = InstallmentPlanVersion.objects.create(
            vehicle_model=self.model,
            effective_from=timezone.localdate() + timezone.timedelta(days=30),
        )
        InstallmentPlanOption.objects.create(
            version=future,
            periods=36,
            monthly_amount=Decimal("1200"),
            company=company,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_edit", args=[self.model.pk]))

        # 規格頁的分期分頁標示版本數；方案內容在「分期」分頁查看。
        self.assertEqual(response.status_code, 200)
        installment_url = reverse("vehicle_installment_plan_list", args=[self.model.pk])
        self.assertContains(response, f'href="{installment_url}"')
        self.assertContains(response, "（已設定：2 個分期方案版本）")
        response = self.client.get(installment_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "和潤")
        self.assertEqual(response.context["current_plan"], current)

    def test_vehicle_model_edit_exposes_safe_family_correction(self):
        target = VehicleModelFamily.objects.create(
            brand=self.model.brand,
            name="正確通勤車",
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_edit", args=[self.model.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "年式資料修正")
        self.assertContains(response, "修正年份")
        self.assertContains(response, "移至或合併其他機種")
        self.assertContains(response, "若目標已有相同年份與型式")
        self.assertContains(response, "確認移動／合併")
        self.assertContains(response, "刪除未使用的年式")
        self.assertContains(response, "所有關聯資料都會保留")
        self.assertContains(response, "目前年份")
        self.assertContains(response, 'name="action" value="correct_year"')
        self.assertContains(response, f'value="{target.pk}"')
        self.assertTrue(response.context["form"].fields["existing_family"].disabled)

    def test_vehicle_model_year_can_be_corrected_in_place_with_relations(self):
        self.model.model_year = 2022
        self.model.model_code = VehicleModel.ModelType.FRONT_DISC_REAR_DRUM
        self.model.save()
        original_pk = self.model.pk
        original_count = VehicleModel.objects.count()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {"action": "correct_year", "model_year": 2023},
            follow=True,
        )

        self.assertEqual(
            response.redirect_chain[-1][0],
            f'{reverse("vehicle_model_edit", args=[self.model.pk])}#data-correction',
        )
        self.assertContains(response, "年份已由 2022 修正為 2023")
        self.model.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.settlement_rule.refresh_from_db()
        self.assertEqual(self.model.pk, original_pk)
        self.assertEqual(self.model.model_year, 2023)
        self.assertEqual(VehicleModel.objects.count(), original_count)
        self.assertEqual(self.vehicle.vehicle_model_id, original_pk)
        self.assertEqual(self.settlement_rule.vehicle_model_id, original_pk)

    def test_vehicle_model_year_correction_does_not_lock_nullable_family_join(self):
        self.model.model_year = None
        self.model.save(update_fields=["model_year", "updated_at"])

        with CaptureQueriesContext(connection) as queries:
            corrected_model, original_year = correct_vehicle_model_year(
                vehicle_model_id=self.model.pk,
                model_year=2025,
            )

        model_selects = [
            query["sql"]
            for query in queries.captured_queries
            if "FROM \"sales_vehiclemodel\"" in query["sql"]
        ]
        self.assertTrue(model_selects)
        self.assertNotIn("LEFT OUTER JOIN", model_selects[0])
        self.assertIsNone(original_year)
        self.assertEqual(corrected_model.model_year, 2025)

    def test_vehicle_model_year_correction_rejects_duplicate_year_and_type(self):
        self.model.model_year = 2022
        self.model.model_code = VehicleModel.ModelType.FRONT_DISC_REAR_DRUM
        self.model.save()
        VehicleModel.objects.create(
            brand=self.model.brand,
            name=self.model.name,
            model_number="TARGET-2023",
            model_year=2023,
            model_code=VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=125,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {"action": "correct_year", "model_year": 2023},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "此機種已存在 2023 年")
        self.assertContains(response, "不能直接覆蓋")
        self.model.refresh_from_db()
        self.assertEqual(self.model.model_year, 2022)

    def test_duplicate_vehicle_model_year_can_be_merged_with_relations(self):
        self.model.model_number = "GSX250F"
        self.model.model_year = 2022
        self.model.model_code = VehicleModel.ModelType.ABS_DUAL_DISC
        self.model.displacement_cc = 249
        self.model.save()
        duplicate = VehicleModel.objects.create(
            brand=self.model.brand,
            name=self.model.name,
            model_number="LEGACY-GSX250F",
            model_year=2022,
            model_code="",
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=None,
            base_dealer_commission=5000,
        )
        VehiclePriceVersion.objects.create(
            vehicle_model=duplicate,
            cash_price=Decimal("148000"),
            effective_from=date(2026, 4, 9),
        )
        duplicate_color = VehicleColor.objects.create(
            vehicle_model=duplicate,
            name="賽車藍",
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[duplicate.pk]),
            {"action": "merge_version", "target_model": self.model.pk},
        )

        self.assertEqual(
            response["Location"],
            f'{reverse("vehicle_model_edit", args=[self.model.pk])}#data-correction',
        )
        self.model.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.assertFalse(VehicleModel.objects.filter(pk=duplicate.pk).exists())
        self.assertEqual(self.model.base_dealer_commission, Decimal("5000"))
        self.assertEqual(self.vehicle.vehicle_model, self.model)
        self.assertTrue(
            self.model.price_versions.filter(cash_price=Decimal("148000")).exists()
        )
        self.assertTrue(
            self.model.colors.filter(pk=duplicate_color.pk, name="賽車藍").exists()
        )

    def test_duplicate_vehicle_model_merge_stops_on_business_rule_conflict(self):
        self.model.model_number = "GSX250F"
        self.model.model_year = 2022
        self.model.model_code = VehicleModel.ModelType.ABS_DUAL_DISC
        self.model.displacement_cc = 249
        self.model.save()
        duplicate = VehicleModel.objects.create(
            brand=self.model.brand,
            name=self.model.name,
            model_number="LEGACY-GSX250F",
            model_year=2022,
            model_code="",
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=None,
        )
        effective_from = date(2026, 4, 9)
        VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            cash_price=Decimal("148000"),
            effective_from=effective_from,
        )
        VehiclePriceVersion.objects.create(
            vehicle_model=duplicate,
            cash_price=Decimal("150000"),
            effective_from=effective_from,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[duplicate.pk]),
            {"action": "merge_version", "target_model": self.model.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "相同生效日的商務設定")
        self.assertContains(response, "售價版本 1 筆")
        self.assertTrue(VehicleModel.objects.filter(pk=duplicate.pk).exists())

    def test_vehicle_model_year_can_move_to_existing_family_with_relations(self):
        source_family = self.model.family
        self.model.model_number = "TEST-2026"
        self.model.model_year = 2026
        self.model.model_code = VehicleModel.ModelType.FRONT_DISC_REAR_DRUM
        self.model.save()
        target = VehicleModelFamily.objects.create(
            brand=self.model.brand,
            name="正確通勤車",
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {"action": "move_family", "target_family": target.pk},
        )

        self.assertEqual(
            response["Location"],
            f'{reverse("vehicle_model_edit", args=[self.model.pk])}#data-correction',
        )
        self.model.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.settlement_rule.refresh_from_db()
        self.assertEqual(self.model.family, target)
        self.assertEqual(self.model.name, target.name)
        self.assertEqual(self.vehicle.vehicle_model, self.model)
        self.assertEqual(self.settlement_rule.vehicle_model, self.model)
        self.assertTrue(
            self.model.factory_model_codes.filter(code="TEST-2026").exists()
        )
        self.assertFalse(VehicleModelFamily.objects.filter(pk=source_family.pk).exists())

    def test_vehicle_model_move_merges_duplicate_year_and_type(self):
        source_family = self.model.family
        self.model.model_year = 2026
        self.model.model_code = VehicleModel.ModelType.FRONT_DISC_REAR_DRUM
        self.model.save()
        target = VehicleModelFamily.objects.create(
            brand=self.model.brand,
            name="正確通勤車",
        )
        duplicate = VehicleModel.objects.create(
            brand=target.brand,
            name=target.name,
            model_number="TARGET-2026",
            model_year=2026,
            model_code=VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=125,
        )
        source_price = VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            suggested_price=Decimal("79800"),
            cash_price=Decimal("74800"),
            effective_from=date(2026, 1, 1),
            source_note="歷史價格資料匯入",
        )
        target_price = VehiclePriceVersion.objects.create(
            vehicle_model=duplicate,
            suggested_price=Decimal("79800"),
            cash_price=Decimal("74800"),
            effective_from=date(2026, 1, 1),
            source_note="歷史價格資料匯入",
        )
        order = self.make_order()
        order.price_version = source_price
        order.save(update_fields=["price_version", "updated_at"])
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {"action": "move_family", "target_family": target.pk},
        )

        self.assertEqual(
            response["Location"],
            f'{reverse("vehicle_model_edit", args=[duplicate.pk])}#data-correction',
        )
        self.vehicle.refresh_from_db()
        order.refresh_from_db()
        self.assertFalse(VehicleModel.objects.filter(pk=self.model.pk).exists())
        self.assertFalse(VehicleModelFamily.objects.filter(pk=source_family.pk).exists())
        self.assertEqual(self.vehicle.vehicle_model, duplicate)
        self.assertEqual(order.vehicle_model, duplicate)
        self.assertEqual(order.price_version, target_price)
        self.assertEqual(duplicate.price_versions.count(), 1)

    def test_vehicle_model_cross_family_merge_stops_on_different_price_versions(self):
        self.model.model_year = 2026
        self.model.model_code = VehicleModel.ModelType.FRONT_DISC_REAR_DRUM
        self.model.save()
        target = VehicleModelFamily.objects.create(
            brand=self.model.brand,
            name="正確通勤車",
        )
        duplicate = VehicleModel.objects.create(
            brand=target.brand,
            name=target.name,
            model_number="TARGET-2026",
            model_year=2026,
            model_code=VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=125,
        )
        effective_from = date(2026, 1, 1)
        VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            cash_price=Decimal("74800"),
            effective_from=effective_from,
        )
        VehiclePriceVersion.objects.create(
            vehicle_model=duplicate,
            cash_price=Decimal("75800"),
            effective_from=effective_from,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {"action": "move_family", "target_family": target.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "相同生效日的商務設定")
        self.assertContains(response, "售價版本 1 筆")
        self.assertTrue(VehicleModel.objects.filter(pk=self.model.pk).exists())
        self.assertEqual(duplicate.price_versions.count(), 1)

    def test_unused_vehicle_model_year_can_be_permanently_deleted(self):
        unused = VehicleModel.objects.create(
            brand="測試廠牌",
            name="誤建機種",
            model_number="WRONG-2026",
            model_year=2026,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=50,
        )
        source_family_id = unused.family_id
        VehicleColor.objects.create(vehicle_model=unused, name="白")
        # 沿用建立帶來的本年式設定不擋刪除，會一併刪除。
        from sales.models import VehiclePriceVersion, VehicleSettlementCostRule
        VehiclePriceVersion.objects.create(vehicle_model=unused, cash_price=Decimal("60000"), effective_from=date(2026, 10, 1))
        VehicleSettlementCostRule.objects.create(vehicle_model=unused, amount=Decimal("50000"), effective_from=date(2026, 10, 1))
        legacy_incentive_rule(vehicle_model=unused, sales_bonus=Decimal("1000"), effective_from=date(2026, 10, 1))
        self.client.force_login(self.user)
        page = self.client.get(reverse("vehicle_model_edit", args=[unused.pk]))
        self.assertContains(page, "將一併刪除本年式的：售價版本 1 筆")

        response = self.client.post(
            reverse("vehicle_model_edit", args=[unused.pk]),
            {"action": "delete_model"},
        )

        self.assertRedirects(response, reverse("vehicle_model_list"))
        self.assertFalse(VehicleModel.objects.filter(pk=unused.pk).exists())
        self.assertFalse(VehiclePriceVersion.objects.filter(vehicle_model_id=unused.pk).exists())
        self.assertFalse(
            VehicleModelFamily.objects.filter(pk=source_family_id).exists()
        )

    def test_vehicle_model_year_with_relations_cannot_be_deleted(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {"action": "delete_model"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "不能永久刪除")
        self.assertContains(response, "庫存 1 筆")
        self.assertTrue(VehicleModel.objects.filter(pk=self.model.pk).exists())

    def test_vehicle_model_workspace_tabs_share_direct_back_and_fixed_hierarchy(self):
        self.client.force_login(self.user)
        # 機種工作區的分頁共用固定返回：直接回機種清單，不以瀏覽器上一頁在分頁間來回。
        model_url = reverse("vehicle_model_edit", args=[self.model.pk])
        list_url = reverse("vehicle_model_list")
        for route_name in ("vehicle_model_price_versions", "vehicle_installment_plan_list", "vehicle_model_commission"):
            with self.subTest(route_name=route_name):
                response = self.client.get(reverse(route_name, args=[self.model.pk]))

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'href="{model_url}"')
                self.assertContains(response, f'href="{list_url}"')
                self.assertContains(response, "回到機種與售價")
                self.assertNotContains(response, "data-smart-back")
                self.assertContains(response, "資料維護區")

        program_list_url = reverse("dealer_sales_program_list")
        response = self.client.get(
            reverse("vehicle_model_commission", args=[self.model.pk]), {"from": "programs"}
        )
        self.assertContains(response, f'href="{program_list_url}"')
        self.assertContains(response, "回到車行傭金與銷售獎勵")

    def test_vehicle_model_edit_has_fixed_model_parent_and_direct_back(self):
        self.client.force_login(self.user)
        list_url = reverse("vehicle_model_list")

        response = self.client.get(reverse("vehicle_model_edit", args=[self.model.pk]))

        self.assertContains(response, f'href="{list_url}"')
        self.assertContains(response, "回到機種與售價")
        self.assertContains(response, "機種與售價")
        self.assertNotContains(response, "data-smart-back")

    def test_maintenance_pages_return_to_fixed_parent_not_browser_history(self):
        self.client.force_login(self.user)
        maintenance_url = reverse("data_maintenance")

        for route_name in (
            "customer_list",
            "inventory_list",
            "vehicle_brand_list",
            "vehicle_model_list",
            "accessory_product_list",
            "sales_source_list",
            "installment_company_list",
            "business_holiday_list",
            "brand_registration_fee_rule_list",
            # T-205：結算成本的上一層改為機種與售價（另見 test_settlement_costs_in_models_t205）。
            "incentive_rule_list",
            "positioned_template_list",
            "system_diagnostics",
        ):
            with self.subTest(route_name=route_name):
                response = self.client.get(reverse(route_name))

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'href="{maintenance_url}"')
                self.assertContains(response, "資料維護區")
                # 返回鍵寫明目的地、固定回上一層，不再用瀏覽器上一頁。
                self.assertContains(response, 'aria-label="回到資料維護區"')
                self.assertContains(response, "data-return-to")
                self.assertNotContains(response, "回到上一畫面")
                self.assertNotContains(response, "data-smart-back")

        brand, _created = VehicleBrand.objects.get_or_create(name="測試品牌")
        editing_brand = self.client.get(
            f'{reverse("vehicle_brand_list")}?edit={brand.pk}'
        )
        self.assertContains(editing_brand, f'href="{maintenance_url}"')
        self.assertContains(editing_brand, "data-return-to")

    def test_vehicle_model_type_supports_drum(self):
        self.client.force_login(self.user)

        create_response = self.client.get(reverse("vehicle_model_create"))

        self.assertEqual(create_response.status_code, 200)
        self.assertContains(
            create_response,
            '<option value="drum">鼓</option>',
            html=True,
        )

        response = self.client.post(
            reverse("vehicle_model_create"),
            self.vehicle_model_master_payload(
                model_code=VehicleModel.ModelType.DRUM,
                **{
                    "colors-TOTAL_FORMS": "1",
                    "colors-0-name": "黑",
                    "colors-1-name": "",
                    "colors-1-active": "",
                },
            ),
        )

        model = VehicleModel.objects.get(model_number="SUI125-ABS")
        self.assert_vehicle_model_business_redirect(response, model)
        self.assertEqual(model.model_code, VehicleModel.ModelType.DRUM)
        self.assertEqual(model.get_model_code_display(), "鼓")

    def test_vehicle_model_type_supports_hub_front_disc(self):
        self.client.force_login(self.user)

        create_response = self.client.get(reverse("vehicle_model_create"))

        self.assertEqual(create_response.status_code, 200)
        self.assertContains(
            create_response,
            '<option value="hub_front_disc">輪轂前碟</option>',
            html=True,
        )

        response = self.client.post(
            reverse("vehicle_model_create"),
            self.vehicle_model_master_payload(
                model_code=VehicleModel.ModelType.HUB_FRONT_DISC,
                **{
                    "colors-TOTAL_FORMS": "1",
                    "colors-0-name": "銀",
                    "colors-1-name": "",
                    "colors-1-active": "",
                },
            ),
        )

        model = VehicleModel.objects.get(model_number="SUI125-ABS")
        self.assert_vehicle_model_business_redirect(response, model)
        self.assertEqual(model.model_code, VehicleModel.ModelType.HUB_FRONT_DISC)
        self.assertEqual(model.get_model_code_display(), "輪轂前碟")

    def test_vehicle_model_type_supports_hub_front_drum(self):
        self.client.force_login(self.user)

        create_response = self.client.get(reverse("vehicle_model_create"))

        self.assertEqual(create_response.status_code, 200)
        self.assertContains(
            create_response,
            '<option value="hub_front_drum">輪轂前鼓</option>',
            html=True,
        )

        response = self.client.post(
            reverse("vehicle_model_create"),
            self.vehicle_model_master_payload(
                model_code=VehicleModel.ModelType.HUB_FRONT_DRUM,
                **{
                    "colors-TOTAL_FORMS": "1",
                    "colors-0-name": "藍",
                    "colors-1-name": "",
                    "colors-1-active": "",
                },
            ),
        )

        model = VehicleModel.objects.get(model_number="SUI125-ABS")
        self.assert_vehicle_model_business_redirect(response, model)
        self.assertEqual(model.model_code, VehicleModel.ModelType.HUB_FRONT_DRUM)
        self.assertEqual(model.get_model_code_display(), "輪轂前鼓")

    def test_quick_inventory_entry_includes_manufactured_year_month(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_quick_create"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "出廠年月")
        self.assertContains(response, 'name="vehicles-0-manufactured_year_month"')

    def test_inventory_create_hides_ownership_and_sets_internal_compatibility_value(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("inventory_create"),
            {
                "vehicle_model": self.model.pk,
                "color": self.color.pk,
                "engine_number": "ENG-NEW",
                "frame_number": "",
                "location_store": self.store_a.pk,
                "received_on": "2026-07-30",
                "condition_note": "",
                "condition_resolution": "",
            },
        )

        self.assertRedirects(response, reverse("inventory_list"))
        vehicle = VehicleInventory.objects.get(engine_number="ENG-NEW")
        self.assertEqual(vehicle.ownership_store, self.store_a)
        self.assertEqual(
            vehicle.history_entries.get().event_type,
            VehicleInventoryHistory.EventType.CREATED,
        )

    def quick_inventory_payload(self, rows):
        payload = {
            "vehicles-TOTAL_FORMS": str(max(5, len(rows))),
            "vehicles-INITIAL_FORMS": "0",
            "vehicles-MIN_NUM_FORMS": "0",
            "vehicles-MAX_NUM_FORMS": "100",
        }
        for index in range(max(5, len(rows))):
            row = rows[index] if index < len(rows) else {}
            for field in (
                "vehicle_model",
                "color",
                "identifier",
                "received_on",
                "condition_note",
            ):
                payload[f"vehicles-{index}-{field}"] = row.get(field, "")
        return payload

    def test_quick_inventory_entry_creates_gas_and_electric_rows_atomically(self):
        electric_model = VehicleModel.objects.create(
            brand="測試廠牌",
            name="電動車",
            energy_type=VehicleModel.EnergyType.ELECTRIC,
        )
        electric_color = VehicleColor.objects.create(
            vehicle_model=electric_model,
            name="銀",
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("inventory_quick_create"),
            self.quick_inventory_payload(
                [
                    {
                        "vehicle_model": self.model.pk,
                        "color": self.color.pk,
                        "identifier": " quick-eng-01 ",
                        "received_on": "2026-07-30",
                        "condition_note": "外觀正常",
                    },
                    {
                        "vehicle_model": electric_model.pk,
                        "color": electric_color.pk,
                        "identifier": "frame-quick-02",
                        "received_on": "2026-07-30",
                        "condition_note": "",
                    },
                ]
            ),
        )

        self.assertRedirects(response, reverse("inventory_list"))
        gas = VehicleInventory.objects.get(engine_number="QUICK-ENG-01")
        electric = VehicleInventory.objects.get(frame_number="FRAME-QUICK-02")
        self.assertEqual(gas.location_store, self.store_a)
        self.assertEqual(gas.ownership_store, self.store_a)
        self.assertEqual(gas.condition_note, "外觀正常")
        self.assertIsNone(electric.engine_number)
        self.assertEqual(gas.history_entries.count(), 1)
        self.assertEqual(electric.history_entries.count(), 1)

    def test_quick_inventory_entry_marks_duplicate_row_and_creates_nothing(self):
        self.client.force_login(self.user)
        before_count = VehicleInventory.objects.count()

        response = self.client.post(
            reverse("inventory_quick_create"),
            self.quick_inventory_payload(
                [
                    {
                        "vehicle_model": self.model.pk,
                        "color": self.color.pk,
                        "identifier": "BATCH-DUPLICATE",
                        "received_on": "2026-07-30",
                    },
                    {
                        "vehicle_model": self.model.pk,
                        "color": self.color.pk,
                        "identifier": "batch-duplicate",
                        "received_on": "2026-07-30",
                    },
                ]
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "與第 1 列重複")
        self.assertEqual(VehicleInventory.objects.count(), before_count)

    def test_quick_inventory_entry_rejects_existing_identifier(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("inventory_quick_create"),
            self.quick_inventory_payload(
                [
                    {
                        "vehicle_model": self.model.pk,
                        "color": self.color.pk,
                        "identifier": self.vehicle.engine_number,
                        "received_on": "2026-07-30",
                    }
                ]
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "此號碼已存在：")
        self.assertEqual(VehicleInventory.objects.count(), 1)

    def test_quick_inventory_page_is_list_based_and_hides_location(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_quick_create"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "快速進車")
        self.assertContains(response, 'id="quick-entry-rows"')
        self.assertContains(response, "車況說明（選填）")
        self.assertContains(response, "刪除此列")
        self.assertNotContains(response, 'name="location_store"')
        self.assertNotContains(response, "複製")

    def vehicle_model_master_payload(self, **overrides):
        payload = {
            "brand": "SUZUKI",
            "energy_type": VehicleModel.EnergyType.GAS,
            "name": "SUI 125",
            "model_number": "SUI125-ABS",
            "model_year": "2026",
            "model_code": VehicleModel.ModelType.CBS_DISC,
            "displacement_cc": "125",
            "active": "on",
            "colors-TOTAL_FORMS": "2",
            "colors-INITIAL_FORMS": "0",
            "colors-MIN_NUM_FORMS": "0",
            "colors-MAX_NUM_FORMS": "1000",
            "colors-0-name": "白",
            "colors-0-active": "on",
            "colors-1-name": "灰",
            "colors-1-active": "on",
        }
        payload.update(overrides)
        return payload

    def test_vehicle_model_form_offers_and_saves_light_electric_energy_type(self):
        self.client.force_login(self.user)

        page = self.client.get(reverse("vehicle_model_create"))
        self.assertContains(
            page,
            '<option value="light_electric">輕型電動車</option>',
            html=True,
        )

        response = self.client.post(
            reverse("vehicle_model_create"),
            self.vehicle_model_master_payload(
                name="輕型電動測試車",
                model_number="LIGHT-EV-TEST",
                energy_type=VehicleModel.EnergyType.LIGHT_ELECTRIC,
                displacement_cc="",
                motor_power_kw="1.50",
                electric_registration_class="",
            ),
        )

        model = VehicleModel.objects.get(model_number="LIGHT-EV-TEST")
        self.assert_vehicle_model_business_redirect(response, model)
        self.assertEqual(
            model.electric_registration_class,
            VehicleModel.ElectricRegistrationClass.LIGHT,
        )

    def test_vehicle_model_color_rows_default_to_one_and_edit_has_no_blank_extra(self):
        self.client.force_login(self.user)

        create_response = self.client.get(reverse("vehicle_model_create"))
        edit_response = self.client.get(
            reverse("vehicle_model_edit", args=[self.model.pk])
        )

        self.assertEqual(
            create_response.context["color_formset"].total_form_count(),
            1,
        )
        self.assertEqual(
            edit_response.context["color_formset"].total_form_count(),
            self.model.colors.count(),
        )

    def test_vehicle_model_color_rows_show_active_colors_before_inactive_colors(self):
        inactive_color = VehicleColor.objects.create(
            vehicle_model=self.model,
            name="停用色",
            active=False,
        )
        active_color = VehicleColor.objects.create(
            vehicle_model=self.model,
            name="啟用色",
            active=True,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("vehicle_model_edit", args=[self.model.pk])
        )

        color_instances = [
            form.instance for form in response.context["color_formset"].forms
        ]
        self.assertLess(
            color_instances.index(active_color),
            color_instances.index(inactive_color),
        )
        first_inactive_index = next(
            index
            for index, color in enumerate(color_instances)
            if not color.active
        )
        self.assertTrue(
            all(color.active for color in color_instances[:first_inactive_index])
        )
        self.assertTrue(
            all(not color.active for color in color_instances[first_inactive_index:])
        )

    def test_vehicle_model_master_create_and_list_preserve_shared_records(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_create"),
            self.vehicle_model_master_payload(),
        )

        model = VehicleModel.objects.get(
            brand="SUZUKI",
            name="SUI 125",
            model_year=2026,
            model_number="SUI125-ABS",
            model_code=VehicleModel.ModelType.CBS_DISC,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            reverse("vehicle_model_edit", args=[model.pk]),
        )
        edit_response = self.client.get(reverse("vehicle_model_edit", args=[model.pk]))
        self.assertContains(edit_response, reverse("vehicle_model_price_versions", args=[model.pk]))
        self.assertContains(edit_response, "年式／規格已儲存")
        self.assertEqual(model.model_number, "SUI125-ABS")
        self.assertFalse(model.price_versions.exists())
        self.assertEqual(
            str(model),
            "SUZUKI／SUI 125／SUI125-ABS／2026／CBS碟",
        )
        self.assertEqual(
            list(model.colors.order_by("name").values_list("name", flat=True)),
            ["灰", "白"],
        )
        self.vehicle.refresh_from_db()
        self.assertEqual(self.vehicle.vehicle_model, self.model)

        list_response = self.client.get(
            reverse("vehicle_model_list"),
            {"q": "SUI125-ABS", "energy_type": VehicleModel.EnergyType.GAS},
        )
        self.assertContains(list_response, "SUI 125")
        self.assertContains(list_response, "SUI125-ABS")
        self.assertContains(list_response, "2 種")

    def test_vehicle_model_edit_save_stays_on_model_and_targets_business_settings(self):
        model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="測試通勤車",
            model_number="TEST-125",
            model_year=2026,
            model_code=VehicleModel.ModelType.CBS_DISC,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=125,
        )
        color = VehicleColor.objects.create(vehicle_model=model, name="白")
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[model.pk]),
            {
                "action": "save_model",
                "brand": model.brand,
                "energy_type": model.energy_type,
                "name": model.name,
                "model_number": model.model_number,
                "model_year": model.model_year,
                "model_code": model.model_code,
                "displacement_cc": model.displacement_cc,
                "active": "on",
                "colors-TOTAL_FORMS": "1",
                "colors-INITIAL_FORMS": "1",
                "colors-MIN_NUM_FORMS": "0",
                "colors-MAX_NUM_FORMS": "1000",
                "colors-0-id": color.pk,
                "colors-0-name": color.name,
                "colors-0-active": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            reverse("vehicle_model_edit", args=[model.pk]),
        )
        follow_response = self.client.get(reverse("vehicle_model_edit", args=[model.pk]))
        self.assertContains(follow_response, "年式／規格已儲存")
        self.assertContains(follow_response, 'aria-current="page"')

    def test_vehicle_model_edit_renames_family_and_all_linked_years(self):
        self.model.model_number = "COMMUTE-2025"
        self.model.model_year = 2025
        self.model.model_code = VehicleModel.ModelType.FRONT_DISC_REAR_DRUM
        self.model.displacement_cc = 125
        self.model.save()
        family = self.model.family
        other_year = VehicleModel.objects.create(
            brand=self.model.brand,
            name=self.model.name,
            model_number="COMMUTE-2026",
            model_year=2026,
            model_code=VehicleModel.ModelType.CBS_DISC,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=125,
        )
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {
                "action": "save_model",
                "brand": self.model.brand,
                "energy_type": self.model.energy_type,
                "name": "全新通勤機種",
                "model_number": self.model.model_number,
                "model_year": self.model.model_year,
                "model_code": self.model.model_code,
                "displacement_cc": self.model.displacement_cc,
                "active": "on",
                "colors-TOTAL_FORMS": "1",
                "colors-INITIAL_FORMS": "1",
                "colors-MIN_NUM_FORMS": "0",
                "colors-MAX_NUM_FORMS": "1000",
                "colors-0-id": self.color.pk,
                "colors-0-name": self.color.name,
                "colors-0-active": "on",
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "機種已由「通勤 125」改為「全新通勤機種」，共更新 2 個年式",
        )
        family.refresh_from_db()
        self.model.refresh_from_db()
        other_year.refresh_from_db()
        self.vehicle.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(family.name, "全新通勤機種")
        self.assertEqual(self.model.family, family)
        self.assertEqual(other_year.family, family)
        self.assertEqual(self.model.name, "全新通勤機種")
        self.assertEqual(other_year.name, "全新通勤機種")
        self.assertEqual(self.vehicle.vehicle_model, self.model)
        self.assertEqual(order.vehicle_model, self.model)

    def test_vehicle_model_edit_rejects_existing_family_name_without_splitting(self):
        self.model.model_number = "COMMUTE-2026"
        self.model.model_year = 2026
        self.model.model_code = VehicleModel.ModelType.FRONT_DISC_REAR_DRUM
        self.model.displacement_cc = 125
        self.model.save()
        original_family = self.model.family
        VehicleModelFamily.objects.create(
            brand=self.model.brand,
            name="既有運動車",
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {
                "action": "save_model",
                "brand": self.model.brand,
                "energy_type": self.model.energy_type,
                "name": "既有運動車",
                "model_number": self.model.model_number,
                "model_year": self.model.model_year,
                "model_code": self.model.model_code,
                "displacement_cc": self.model.displacement_cc,
                "active": "on",
                "colors-TOTAL_FORMS": "1",
                "colors-INITIAL_FORMS": "1",
                "colors-MIN_NUM_FORMS": "0",
                "colors-MAX_NUM_FORMS": "1000",
                "colors-0-id": self.color.pk,
                "colors-0-name": self.color.name,
                "colors-0-active": "on",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "已有「既有運動車」機種")
        self.assertContains(response, "合併或移動功能")
        original_family.refresh_from_db()
        self.model.refresh_from_db()
        self.assertEqual(original_family.name, "通勤 125")
        self.assertEqual(self.model.family, original_family)
        self.assertEqual(self.model.name, "通勤 125")

    def test_vehicle_model_edit_explains_family_name_scope(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_edit", args=[self.model.pk]))

        self.assertContains(response, "機種名稱（套用所有年式）")
        self.assertContains(response, "機種名稱是共用資料")
        self.assertContains(response, "同步更新同機種的 1 個年式")

    def test_vehicle_model_list_displays_energy_specific_power_specification(self):
        self.model.displacement_cc = 125
        self.model.save(update_fields=["displacement_cc", "updated_at"])
        electric_model = VehicleModel.objects.create(
            brand="eMOVING",
            name="BOBE",
            model_number="EM6D9",
            model_year=2026,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.ELECTRIC,
            motor_power_kw=Decimal("7.50"),
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "動力規格")
        self.assertNotContains(response, "<th>排氣量</th>", html=True)
        self.assertNotContains(response, "<th>馬達功率（kW）</th>", html=True)
        self.assertContains(response, "125 c.c.")
        self.assertContains(response, "7.50 kW")
        self.assertContains(response, 'data-label="動力規格"', count=2, html=False)
        self.assertNotContains(response, '<th>成本版本</th>', html=True)
        self.assertNotContains(response, '<th>獎勵補助</th>', html=True)
        self.assertContains(response, f'href="{reverse("vehicle_model_edit", args=[electric_model.pk])}"')

    def test_vehicle_model_list_brand_groups_are_collapsible_and_filters_expand_them(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<details class="vehicle-brand-group" data-brand-group="測試廠牌">',
            html=False,
        )
        self.assertContains(response, '<summary class="vehicle-brand-group__header">', html=False)
        self.assertContains(response, "展開")
        self.assertContains(response, "收合")
        self.assertContains(response, "vehicle-brand-groups.js")

        filtered_response = self.client.get(reverse("vehicle_model_list"), {"q": "通勤"})

        self.assertEqual(filtered_response.status_code, 200)
        self.assertContains(
            filtered_response,
            '<details class="vehicle-brand-group" data-brand-group="測試廠牌" open>',
            html=False,
        )

    def test_vehicle_model_list_links_only_to_available_inventory(self):
        VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-SOLD-001",
            ownership_store=self.store_a,
            location_store=self.store_a,
            status=VehicleInventory.Status.SOLD,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "1 台可售")
        self.assertContains(response, "查看庫存")
        self.assertContains(
            response,
            (
                f'href="{reverse("inventory_list")}?status=available&amp;'
                f'vehicle_model={self.model.pk}"'
            ),
            html=False,
        )
        self.assertNotContains(response, "共 2 台")

        inventory_response = self.client.get(
            reverse("inventory_list"),
            {
                "status": VehicleInventory.Status.AVAILABLE,
                "vehicle_model": self.model.pk,
            },
        )
        self.assertEqual(list(inventory_response.context["vehicles"]), [self.vehicle])

    def test_vehicle_model_list_places_fully_inactive_machines_last(self):
        inactive_model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="AAA 停用機種",
            model_number="AAA-OFF",
            model_year=2027,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            active=False,
        )
        active_model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="ZZZ 啟用機種",
            model_number="ZZZ-ON",
            model_year=2026,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            active=True,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_list"), {"q": "機種"})

        self.assertEqual(response.status_code, 200)
        suzuki_group = next(
            group
            for group in response.context["vehicle_model_groups"]
            if group["name"] == "SUZUKI"
        )
        family_ids = [
            family["display_model"].pk for family in suzuki_group["families"]
        ]
        self.assertEqual(family_ids, [active_model.pk])
        inactive_response = self.client.get(
            reverse("vehicle_model_list"), {"q": "機種", "status": "inactive"}
        )
        self.assertContains(inactive_response, inactive_model.name)
        self.assertNotContains(inactive_response, active_model.name)
        self.assertContains(response, "啟用中機種")
        self.assertContains(response, "已停用機種")
        self.assertNotContains(response, "vehicle-model-status--active")
        self.assertNotContains(response, "vehicle-model-status--inactive")

    def test_vehicle_model_list_displays_latest_active_year_before_inactive_year(self):
        active_model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="排序測試車",
            model_number="SORT-2025",
            model_year=2025,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            active=True,
        )
        inactive_model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="排序測試車",
            model_number="SORT-2026",
            model_year=2026,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            active=False,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("vehicle_model_list"),
            {"q": "排序測試車"},
        )

        family = next(
            family
            for group in response.context["vehicle_model_groups"]
            for family in group["families"]
            if family["name"] == "排序測試車"
        )
        self.assertEqual(family["display_model"].pk, active_model.pk)
        self.assertEqual([model.pk for model in family["models"]], [active_model.pk])
        inactive_response = self.client.get(
            reverse("vehicle_model_list"), {"q": "排序測試車", "status": "inactive"}
        )
        inactive_family = next(
            family
            for group in inactive_response.context["vehicle_model_groups"]
            for family in group["families"]
            if family["name"] == "排序測試車"
        )
        self.assertEqual([model.pk for model in inactive_family["models"]], [inactive_model.pk])

    def test_vehicle_model_list_groups_factory_codes_under_one_machine(self):
        first = VehicleModel.objects.create(
            brand="eMOVING",
            name="eReady Fun",
            model_number="EV060L",
            model_year=2025,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.ELECTRIC,
        )
        second = VehicleModel.objects.create(
            brand="eMOVING",
            name="eReady Fun",
            model_number="EV062",
            model_year=2026,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.ELECTRIC,
        )
        VehicleModel.objects.create(
            brand="eMOVING",
            name="eReady Fun",
            model_number="EV062-OLD",
            model_year=2024,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.ELECTRIC,
            active=False,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("vehicle_model_list"), {"q": "EV062"})

        self.assertEqual(first.family_id, second.family_id)
        self.assertEqual(response.context["vehicle_model_count"], 1)
        self.assertEqual(response.context["vehicle_model_version_count"], 2)
        family = next(
            family
            for group in response.context["vehicle_model_groups"]
            for family in group["families"]
            if family["name"] == "eReady Fun"
        )
        self.assertEqual(family["version_count"], 2)
        self.assertEqual(family["active_year_count"], 2)
        self.assertEqual(family["display_model"].pk, second.pk)
        self.assertFalse(family["display_is_search_match"])
        self.assertNotContains(response, 'rowspan="2"', html=False)
        self.assertContains(response, 'class="vehicle-model-family-group"', html=False)
        self.assertNotContains(response, '<details class="vehicle-model-family-group"', html=False)
        self.assertNotContains(response, 'class="vehicle-model-year-history-row"', html=False)
        self.assertNotContains(response, "3 個原廠型號")
        self.assertContains(response, "EV060L、EV062", count=1)
        self.assertContains(response, "<span>2 個年式</span>", count=1, html=True)
        self.assertNotContains(response, "<span>3 個年式</span>", html=True)
        self.assertContains(response, 'data-open-year-panel="vehicle-year-panel-', html=False)
        self.assertContains(response, 'class="vehicle-year-drawer"', html=False)

        year_response = self.client.get(reverse("vehicle_model_list"), {"q": "2025"})
        year_family = next(
            family
            for group in year_response.context["vehicle_model_groups"]
            for family in group["families"]
            if family["name"] == "eReady Fun"
        )
        self.assertEqual(year_family["display_model"].pk, first.pk)
        self.assertTrue(year_family["display_is_search_match"])
        self.assertContains(year_response, "符合搜尋")
        self.assertNotContains(year_response, "vehicle-model-year-history")
        self.assertEqual(year_response.context["vehicle_model_count"], 1)

    def test_vehicle_model_list_hides_single_year_count_without_history(self):
        VehicleModel.objects.create(
            brand="SUZUKI",
            name="單一年式顯示測試",
            model_number="ONLY-2026",
            model_year=2026,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            active=True,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("vehicle_model_list"),
            {"q": "單一年式顯示測試"},
        )

        self.assertNotContains(response, "1 個年式")
        self.assertNotContains(response, "查看歷史資料")
        self.assertNotContains(response, "查看年式資料")

    def test_vehicle_model_list_labels_inactive_versions_as_history(self):
        VehicleModel.objects.create(
            brand="SUZUKI",
            name="歷史年式顯示測試",
            model_number="HISTORY-2026",
            model_year=2026,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            active=True,
        )
        VehicleModel.objects.create(
            brand="SUZUKI",
            name="歷史年式顯示測試",
            model_number="HISTORY-2025",
            model_year=2025,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            active=False,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("vehicle_model_list"),
            {"q": "歷史年式顯示測試"},
        )

        self.assertNotContains(response, "查看歷史資料")
        inactive_response = self.client.get(
            reverse("vehicle_model_list"),
            {"q": "歷史年式顯示測試", "status": "inactive"},
        )
        self.assertContains(inactive_response, "歷史年式顯示測試")

    def test_vehicle_model_list_labels_same_year_active_versions_as_year_data(self):
        VehicleModel.objects.create(
            brand="SUZUKI",
            name="同年式資料顯示測試",
            model_number="SAME-YEAR-A",
            model_year=2026,
            model_code=VehicleModel.ModelType.DRUM,
            energy_type=VehicleModel.EnergyType.GAS,
            active=True,
        )
        VehicleModel.objects.create(
            brand="SUZUKI",
            name="同年式資料顯示測試",
            model_number="SAME-YEAR-B",
            model_year=2026,
            model_code=VehicleModel.ModelType.DISC,
            energy_type=VehicleModel.EnergyType.GAS,
            active=True,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("vehicle_model_list"),
            {"q": "同年式資料顯示測試"},
        )

        self.assertContains(response, "查看年式資料", count=1)
        self.assertNotContains(response, "<span>1 個年式</span>", html=True)

    def test_legacy_dr_z4sm_label_is_normalized_to_machine_name(self):
        model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="DRZ-4SM",
            model_number="DRZ-4SM",
            model_year=2026,
            model_code=VehicleModel.ModelType.ABS_DUAL_DISC,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=398,
        )

        self.assertEqual(model.name, "DR-Z4SM (滑胎版)")
        self.assertEqual(model.model_number, "DR-Z4SM")
        self.assertEqual(model.family.name, "DR-Z4SM (滑胎版)")
        self.assertEqual(
            list(model.factory_model_codes.values_list("code", flat=True)),
            ["DR-Z4SM"],
        )

        second = VehicleModel.objects.create(
            brand="SUZUKI",
            name="DR-Z4SM (滑胎版)",
            model_number="DR-Z4SM",
            model_year=2025,
            model_code=VehicleModel.ModelType.ABS_DUAL_DISC,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=398,
        )

        self.assertEqual(second.family_id, model.family_id)
        self.assertEqual(VehicleFactoryModelCode.objects.count(), 1)

    def test_dr_z4s_model_number_is_normalized_without_changing_machine_name(self):
        model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="DR-Z4S (越野版)",
            model_number="DRZ-4S",
            model_year=2026,
            model_code=VehicleModel.ModelType.ABS_DUAL_DISC,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=398,
        )

        self.assertEqual(model.name, "DR-Z4S (越野版)")
        self.assertEqual(model.model_number, "DR-Z4S")
        self.assertEqual(model.family.name, "DR-Z4S (越野版)")
        self.assertEqual(
            list(model.factory_model_codes.values_list("code", flat=True)),
            ["DR-Z4S"],
        )

    def test_gsx250f_legacy_long_model_number_is_normalized(self):
        model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="GIXXER SF 250 ABS",
            model_number="GSX250F GIXXER SF 250",
            model_year=2024,
            model_code=VehicleModel.ModelType.ABS_DUAL_DISC,
            energy_type=VehicleModel.EnergyType.GAS,
            displacement_cc=249,
        )

        self.assertEqual(model.model_number, "GSX250F")
        self.assertEqual(
            list(model.factory_model_codes.values_list("code", flat=True)),
            ["GSX250F"],
        )

    def test_vehicle_model_list_counts_only_active_colors(self):
        VehicleColor.objects.create(
            vehicle_model=self.model,
            name="黑",
            active=True,
        )
        VehicleColor.objects.create(
            vehicle_model=self.model,
            name="停用灰",
            active=False,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("vehicle_model_list"),
            {"q": self.model.name},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "啟用顏色")
        self.assertContains(response, '<strong>2 種</strong>', html=True)
        # 主表顯示數量與色名，點開的清單列出每個啟用顏色。
        self.assertContains(response, 'popovertarget="vm-colors-', html=False)
        self.assertContains(response, '<li>黑</li>', html=True)
        self.assertNotContains(response, '停用灰')

        self.model.colors.filter(active=True).update(active=False)
        response = self.client.get(
            reverse("vehicle_model_list"),
            {"q": self.model.name},
        )
        self.assertContains(response, '尚無啟用顏色')

    def test_vehicle_model_number_is_required_when_maintaining_master(self):
        self.client.force_login(self.user)
        payload = self.vehicle_model_master_payload()
        payload["model_number"] = ""

        response = self.client.post(reverse("vehicle_model_create"), payload)

        self.assertEqual(response.status_code, 200)
        self.assertIn("model_number", response.context["form"].errors)
        self.assertFalse(
            VehicleModel.objects.filter(brand="SUZUKI", name="SUI 125").exists()
        )

    def test_one_machine_version_accepts_multiple_factory_model_codes(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("vehicle_model_create"),
            self.vehicle_model_master_payload(
                brand="eMOVING",
                name="eReady Fun",
                model_number="EV060L、EV062\nEV062FL",
                energy_type=VehicleModel.EnergyType.ELECTRIC,
                displacement_cc="",
                electric_registration_class=(
                    VehicleModel.ElectricRegistrationClass.LIGHT
                ),
            ),
        )

        model = VehicleModel.objects.get(brand="eMOVING", name="eReady Fun")
        self.assert_vehicle_model_business_redirect(response, model)
        self.assertEqual(model.model_number, "EV060L")
        self.assertEqual(model.family.versions.count(), 1)
        self.assertEqual(
            set(model.factory_model_codes.values_list("code", flat=True)),
            {"EV060L", "EV062", "EV062FL"},
        )
        self.assertEqual(model.family.factory_model_codes.count(), 3)

    def test_new_year_can_reuse_existing_machine_without_retyping_name(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("vehicle_model_create"),
            self.vehicle_model_master_payload(
                existing_family=str(self.model.family_id),
                brand="",
                name="",
                model_number="COMMUTE-2027",
                model_year="2027",
            ),
        )

        reused = VehicleModel.objects.get(model_number="COMMUTE-2027")
        self.assert_vehicle_model_business_redirect(response, reused)
        self.assertEqual(reused.family_id, self.model.family_id)
        self.assertEqual(reused.brand, self.model.brand)
        self.assertEqual(reused.name, self.model.name)

    def test_vehicle_model_with_inventory_cannot_change_energy_type(self):
        self.client.force_login(self.user)
        color = self.model.colors.get()
        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            {
                "brand": self.model.brand,
                "energy_type": VehicleModel.EnergyType.ELECTRIC,
                "name": self.model.name,
                "model_number": "TEST-125",
                "model_year": "2026",
                "model_code": VehicleModel.ModelType.ABS_DISC,
                "displacement_cc": "",
                "active": "on",
                "colors-TOTAL_FORMS": "1",
                "colors-INITIAL_FORMS": "1",
                "colors-MIN_NUM_FORMS": "0",
                "colors-MAX_NUM_FORMS": "1000",
                "colors-0-id": color.pk,
                "colors-0-name": color.name,
                "colors-0-active": "on",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "不能變更能源別")
        self.model.refresh_from_db()
        self.assertEqual(self.model.energy_type, VehicleModel.EnergyType.GAS)

    def test_used_vehicle_color_stale_delete_is_safely_converted_to_deactivation(self):
        self.client.force_login(self.user)
        color = self.color
        base = {
            "brand": self.model.brand,
            "energy_type": self.model.energy_type,
            "name": self.model.name,
            "model_number": "TEST-125",
            "model_year": "2026",
            "model_code": VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
            "displacement_cc": "125",
            "active": "on",
            "colors-TOTAL_FORMS": "1",
            "colors-INITIAL_FORMS": "1",
            "colors-MIN_NUM_FORMS": "0",
            "colors-MAX_NUM_FORMS": "1000",
            "colors-0-id": color.pk,
            "colors-0-name": color.name,
            "colors-0-active": "on",
            "colors-0-DELETE": "on",
        }
        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            base,
        )
        self.assert_vehicle_model_business_redirect(response, self.model)
        color.refresh_from_db()
        self.assertFalse(color.active)

    def test_used_vehicle_color_shows_deactivation_guidance_instead_of_delete(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("vehicle_model_edit", args=[self.model.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-used-color="true"')
        self.assertContains(response, "保留歷史資料")
        self.assertContains(response, "取消勾選「啟用中」即可")

    def test_unused_vehicle_color_can_still_be_permanently_deleted(self):
        unused_color = VehicleColor.objects.create(
            vehicle_model=self.model,
            name="灰",
            active=True,
        )
        self.client.force_login(self.user)
        payload = self.vehicle_model_master_payload(
            **{
                "brand": self.model.brand,
                "name": self.model.name,
                "model_number": "TEST-125",
                "model_code": VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
                "colors-TOTAL_FORMS": "2",
                "colors-INITIAL_FORMS": "2",
                "colors-0-id": self.color.pk,
                "colors-0-name": self.color.name,
                "colors-0-active": "on",
                "colors-1-id": unused_color.pk,
                "colors-1-name": unused_color.name,
                "colors-1-active": "on",
                "colors-1-DELETE": "on",
            }
        )

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            payload,
        )

        self.assert_vehicle_model_business_redirect(response, self.model)
        self.assertFalse(VehicleColor.objects.filter(pk=unused_color.pk).exists())

    def test_renaming_used_color_to_existing_inactive_color_reuses_existing_record(self):
        old_gold = VehicleColor.objects.create(
            vehicle_model=self.model,
            name="金",
            active=False,
        )
        red = VehicleColor.objects.create(
            vehicle_model=self.model,
            name="紅",
            active=False,
        )
        order = self.make_order()
        order.color = red
        order.save(update_fields=["color", "updated_at"])
        self.client.force_login(self.user)
        payload = self.vehicle_model_master_payload(
            **{
                "brand": self.model.brand,
                "name": self.model.name,
                "model_number": "TEST-125",
                "model_code": VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
                "colors-TOTAL_FORMS": "3",
                "colors-INITIAL_FORMS": "3",
                "colors-0-id": self.color.pk,
                "colors-0-name": self.color.name,
                "colors-0-active": "on",
                "colors-1-id": red.pk,
                "colors-1-name": "金",
                "colors-1-active": "on",
                "colors-2-id": old_gold.pk,
                "colors-2-name": "金",
                "colors-2-active": "",
            }
        )

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            payload,
            follow=True,
        )

        self.assert_vehicle_model_business_redirect(response, self.model)
        old_gold.refresh_from_db()
        red.refresh_from_db()
        order.refresh_from_db()
        self.assertTrue(old_gold.active)
        self.assertEqual(red.name, "紅")
        self.assertFalse(red.active)
        self.assertEqual(order.color, red)
        self.assertEqual(
            VehicleColor.objects.filter(vehicle_model=self.model, name="金").count(),
            1,
        )
        self.assertContains(response, "已沿用並重新啟用既有的「金」")
        self.assertContains(response, "原顏色「紅」已保留為停用歷史資料")

    def test_new_duplicate_color_reactivates_existing_inactive_color(self):
        old_gold = VehicleColor.objects.create(
            vehicle_model=self.model,
            name="金",
            active=False,
        )
        self.client.force_login(self.user)
        payload = self.vehicle_model_master_payload(
            **{
                "brand": self.model.brand,
                "name": self.model.name,
                "model_number": "TEST-125",
                "model_code": VehicleModel.ModelType.FRONT_DISC_REAR_DRUM,
                "colors-TOTAL_FORMS": "3",
                "colors-INITIAL_FORMS": "2",
                "colors-0-id": self.color.pk,
                "colors-0-name": self.color.name,
                "colors-0-active": "on",
                "colors-1-id": old_gold.pk,
                "colors-1-name": "金",
                "colors-1-active": "",
                "colors-2-id": "",
                "colors-2-name": "金",
                "colors-2-active": "on",
            }
        )

        response = self.client.post(
            reverse("vehicle_model_edit", args=[self.model.pk]),
            payload,
        )

        self.assert_vehicle_model_business_redirect(response, self.model)
        old_gold.refresh_from_db()
        self.assertTrue(old_gold.active)
        self.assertEqual(
            VehicleColor.objects.filter(vehicle_model=self.model, name="金").count(),
            1,
        )

    def test_reserved_inventory_locks_core_fields_but_allows_condition_updates(self):
        self.vehicle.status = VehicleInventory.Status.RESERVED
        self.vehicle.save(update_fields=["status", "updated_at"])
        other_model = VehicleModel.objects.create(
            brand="其他", name="不可換車型", energy_type=VehicleModel.EnergyType.GAS
        )
        other_color = VehicleColor.objects.create(
            vehicle_model=other_model, name="黑"
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("inventory_edit", args=[self.vehicle.pk]),
            self.inventory_payload(
                vehicle_model=other_model.pk,
                color=other_color.pk,
                engine_number="TAMPERED",
                current_dealer=self.dealer.pk,
                condition_note="調車前發現刮痕",
                condition_resolution="待確認",
            ),
        )

        self.assertRedirects(response, reverse("inventory_list"))
        self.vehicle.refresh_from_db()
        self.assertEqual(self.vehicle.vehicle_model, self.model)
        self.assertEqual(self.vehicle.color, self.color)
        self.assertEqual(self.vehicle.engine_number, "ENG-001")
        self.assertEqual(self.vehicle.ownership_store, self.store_b)
        self.assertEqual(self.vehicle.current_dealer, self.dealer)
        self.assertEqual(self.vehicle.condition_note, "調車前發現刮痕")

    def test_inventory_list_is_filterable_sortable_table(self):
        second = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-999",
            ownership_store=self.store_a,
            location_store=self.store_a,
            received_on=date(2026, 1, 1),
            status=VehicleInventory.Status.CONDITION_ISSUE,
            condition_note="測試異常",
            current_dealer=self.dealer,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("inventory_list"),
            {
                "q": "ENG-999",
                "status": VehicleInventory.Status.CONDITION_ISSUE,
                "ownership_store": self.store_a.pk,
                "sort": "identifier",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["vehicles"]), [second])
        self.assertContains(response, 'class="inventory-table inventory-table--stock"')
        self.assertContains(response, "查看／編輯")
        self.assertNotContains(response, 'class="inventory-card"')
        self.assertContains(response, 'name="vehicle_family"')
        self.assertContains(response, 'name="color"')
        self.assertContains(response, 'name="location"')
        self.assertContains(response, 'name="sort"')
        self.assertContains(response, 'class="inventory-row--condition-issue"')
        self.assertContains(response, "車況異常")
        self.assertContains(response, "測試車行")
        # T-308 B：有操作權限者的實際位置改成下拉（PM 同意改此斷言），該列只選目前位置一個選項。
        row = self.inventory_row_html(response, second)
        self.assertEqual(self.selected_option_labels(row), ["測試車行"])
        self.assertNotContains(response, "<span>車行</span>", html=True)
        self.assertNotContains(response, "庫存歸屬")
        self.assertNotContains(response, 'name="ownership_store"')

    def test_inventory_list_displays_store_location_only_once_per_vehicle(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_list"), {"q": "ENG-001"})

        self.assertEqual(response.status_code, 200)
        # T-308 B：有操作權限者的實際位置改成下拉（PM 同意改此斷言）。下拉只選目前位置一個選項，
        # 而且同一列除了這個下拉，其他格子不再用文字顯示一次位置。
        row = self.inventory_row_html(response, self.vehicle)
        self.assertEqual(self.selected_option_labels(row), ["本店"])
        row_without_select = re.sub(r"<select\b.*?</select>", "", row, flags=re.S)
        self.assertNotIn("本店", re.sub(r"<[^>]+>", "", row_without_select))
        self.assertNotContains(response, "<span>本店</span>", html=True)

    def inventory_row_html(self, response, vehicle):
        """現有庫存列表中這台車那一列的 HTML（以位置下拉的 id 找）。"""
        match = re.search(
            r'<tr\b(?:(?!</tr>).)*?id="inventory-location-%d"(?:(?!</tr>).)*</tr>' % vehicle.pk,
            response.content.decode(),
            re.S,
        )
        self.assertIsNotNone(match, "找不到這台車的實際位置下拉")
        return match.group(0)

    @staticmethod
    def selected_option_labels(row_html):
        return re.findall(r"<option\b[^>]*\bselected\b[^>]*>([^<]*)</option>", row_html)

    def test_inventory_model_filter_lists_each_family_once_and_filters_all_years(self):
        newer_model = VehicleModel.objects.create(
            brand=self.model.brand,
            name=self.model.name,
            energy_type=VehicleModel.EnergyType.GAS,
            model_year=2027,
            model_code=VehicleModel.ModelType.CBS_DISC,
        )
        newer_color = VehicleColor.objects.create(
            vehicle_model=newer_model,
            name="黑",
        )
        newer_vehicle = VehicleInventory.objects.create(
            vehicle_model=newer_model,
            color=newer_color,
            engine_number="ENG-2027",
            ownership_store=self.store_a,
            location_store=self.store_a,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("inventory_list"),
            {"vehicle_family": self.model.family_id},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["vehicle_families"]),
            [self.model.family],
        )
        self.assertEqual(
            set(response.context["vehicles"]),
            {self.vehicle, newer_vehicle},
        )
        # T-66：複選下拉不列「全部機種」，沒勾就是全部。
        self.assertNotContains(response, "全部機種")

    def test_inventory_list_defaults_to_current_inventory(self):
        delivered = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-DELIVERED",
            ownership_store=self.store_a,
            location_store=self.store_a,
            status=VehicleInventory.Status.DELIVERED,
        )
        inactive = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-INACTIVE",
            ownership_store=self.store_a,
            location_store=self.store_a,
            status=VehicleInventory.Status.INACTIVE,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected"]["scope"], "current")
        self.assertEqual(list(response.context["vehicles"]), [self.vehicle])
        self.assertEqual(response.context["inventory_counts"]["current"], 1)
        # 已交車不列入庫存列表，停用車輛分頁只算停用。
        self.assertEqual(response.context["inventory_counts"]["history"], 1)
        self.assertContains(response, "現有庫存共 1 台")
        self.assertNotContains(response, delivered.identifier)
        self.assertNotContains(response, inactive.identifier)
        self.assertContains(response, 'name="scope" value="current"')

    def test_inventory_history_scope_only_shows_inactive_vehicles(self):
        sold = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-SOLD",
            ownership_store=self.store_a,
            location_store=self.store_a,
            status=VehicleInventory.Status.SOLD,
        )
        delivered = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-DELIVERED",
            ownership_store=self.store_a,
            location_store=self.store_a,
            status=VehicleInventory.Status.DELIVERED,
        )
        inactive = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-INACTIVE",
            ownership_store=self.store_a,
            location_store=self.store_a,
            status=VehicleInventory.Status.INACTIVE,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_list"), {"scope": "history"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected"]["scope"], "history")
        self.assertEqual(list(response.context["vehicles"]), [inactive])
        self.assertContains(response, "停用車輛共 1 台")
        self.assertContains(response, inactive.identifier)
        self.assertNotContains(response, sold.identifier)
        self.assertNotContains(response, delivered.identifier)
        self.assertNotContains(response, self.vehicle.identifier)
        self.assertContains(response, 'name="scope" value="history"')
        # 狀態篩選已取消（T-63），停用範圍只靠分頁切換。
        self.assertNotContains(response, 'id="inventory-status"')
        self.assertNotContains(response, "調車中（含待調車）")

    def test_sold_vehicles_only_listed_in_sold_scope(self):
        sold = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-OLD-LINK",
            ownership_store=self.store_a,
            location_store=self.store_a,
            status=VehicleInventory.Status.SOLD,
        )
        self.client.force_login(self.user)

        for params in ({"q": "ENG-OLD-LINK"}, {"scope": "history", "q": "ENG-OLD-LINK"}):
            response = self.client.get(reverse("inventory_list"), params)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(sold, list(response.context["vehicles"]))
        # 已售出另列「已售出／調出」分頁；只篩已售出狀態時自動切到該分頁。
        for params in ({"scope": "sold"}, {"status": VehicleInventory.Status.SOLD}):
            response = self.client.get(reverse("inventory_list"), params)
            self.assertEqual(response.context["selected"]["scope"], "sold")
            self.assertIn(sold, list(response.context["vehicles"]))
        # 資料保留：從訂單等處直接開啟車輛頁仍可查看。
        self.assertEqual(
            self.client.get(reverse("inventory_edit", args=[sold.pk])).status_code, 200
        )

    def test_inventory_edit_page_explains_locked_fields(self):
        self.vehicle.status = VehicleInventory.Status.RESERVED
        self.vehicle.save(update_fields=["status", "updated_at"])
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("inventory_edit", args=[self.vehicle.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "編輯庫存")
        self.assertContains(response, "已進入配車或交付流程")
        self.assertContains(response, "套用修改")
        self.assertContains(response, 'name="engine_number"')
        self.assertContains(response, "disabled")

    def test_inventory_form_uses_compact_choices_and_searchable_location(self):
        self.model.model_number = "MODEL-125"
        self.model.model_year = 2026
        self.model.save(update_fields=["model_number", "model_year", "updated_at"])
        other_model = VehicleModel.objects.create(
            brand="其他廠牌",
            name="其他車型",
            model_number="OTHER-001",
            model_year=2025,
            energy_type=VehicleModel.EnergyType.GAS,
        )
        VehicleColor.objects.create(vehicle_model=other_model, name="黑")
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_edit", args=[self.vehicle.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, ">MODEL-125／2026</option>")
        self.assertContains(response, ">白</option>")
        self.assertNotContains(response, ">黑</option>")
        self.assertContains(response, 'data-search-placeholder="輸入型號或年份"')
        self.assertContains(
            response,
            'data-search-placeholder="輸入本店或車行名稱"',
        )
        self.assertContains(response, "實際位置")
        self.assertNotContains(response, "實際位置／車行")

    def test_inventory_dropdown_filters_are_searchable_and_multiple(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_list"))

        self.assertEqual(response.status_code, 200)
        # 使用者 2026-10-21 T-63：取消「狀態」「車輛來源」篩選；其餘都能打字搜尋，提示只寫「全部」（上方已有欄名）。
        # T-66：排序下拉移除，改在表頭排序。
        searchable_filters = {
            "inventory-brand": "全部",
            "inventory-model": "全部",
            "inventory-color": "全部",
            "inventory-location": "全部",
        }
        for element_id, placeholder in searchable_filters.items():
            with self.subTest(element_id=element_id):
                self.assertContains(
                    response,
                    f'id="{element_id}"',
                )
                self.assertRegex(
                    response.content.decode(),
                    rf'id="{element_id}"[^>]*data-search-placeholder="{placeholder}"',
                )
        self.assertNotContains(response, 'id="inventory-status"')
        self.assertNotContains(response, 'id="inventory-acquisition"')
        self.assertNotContains(response, 'id="inventory-sort"')
        self.assertContains(response, 'data-searchable-select="1"', count=4)
        self.assertContains(response, 'data-searchable-multiple="1"', count=4)
        self.assertContains(response, ' multiple data-searchable-select="1"', count=4)
        self.assertContains(response, 'data-searchable-search-icon="1"', count=4)
        self.assertNotContains(response, "並複選")
        self.assertNotContains(response, "可搜尋複選")
        self.assertNotContains(response, "實際位置／車行")

    def test_inventory_list_accepts_removed_filter_parameters(self):
        # 舊網址或書籤仍帶 status／acquisition 時照常開啟，不報錯。
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_list"), {"status": "available", "acquisition": "new"})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="status"')
        self.assertNotContains(response, 'name="acquisition"')

    def test_inventory_color_filter_deduplicates_names_and_filters_all_models(self):
        other_model = VehicleModel.objects.create(
            brand="其他廠牌",
            name="其他車型",
            energy_type=VehicleModel.EnergyType.GAS,
        )
        same_color = VehicleColor.objects.create(
            vehicle_model=other_model,
            name="白",
        )
        other_vehicle = VehicleInventory.objects.create(
            vehicle_model=other_model,
            color=same_color,
            engine_number="ENG-WHITE-002",
            ownership_store=self.store_a,
            location_store=self.store_a,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("inventory_list"), {"color": "白"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["colors"],
            [{"value": "白", "label": "白", "ids": [self.color.pk, same_color.pk], "count": 2}],
        )
        self.assertEqual(response.context["selected"]["color"], "白")
        self.assertEqual(response.context["selected"]["colors"], ["白"])
        self.assertEqual(
            set(response.context["vehicles"]),
            {self.vehicle, other_vehicle},
        )
        self.assertContains(response, '<option value="白" selected>白（2）</option>', count=1)
        self.assertNotContains(response, "通勤 125／白")

    def test_inventory_color_filter_accepts_legacy_numeric_links(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("inventory_list"),
            {"color": str(self.color.pk)},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected"]["color"], "白")
        self.assertEqual(list(response.context["vehicles"]), [self.vehicle])

    def test_inventory_multi_filters_use_or_within_field_and_and_across_fields(self):
        black = VehicleColor.objects.create(vehicle_model=self.model, name="黑")
        same_family_reserved = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=black,
            engine_number="ENG-SAME-FAMILY",
            ownership_store=self.store_a,
            location_store=self.store_a,
            status=VehicleInventory.Status.RESERVED,
        )
        other_model = VehicleModel.objects.create(
            brand="其他廠牌",
            name="其他機種",
            energy_type=VehicleModel.EnergyType.GAS,
        )
        other_color = VehicleColor.objects.create(vehicle_model=other_model, name="白")
        VehicleInventory.objects.create(
            vehicle_model=other_model,
            color=other_color,
            engine_number="ENG-OTHER-FAMILY",
            ownership_store=self.store_a,
            location_store=self.store_a,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("inventory_list"),
            {
                "status": [
                    VehicleInventory.Status.AVAILABLE,
                    VehicleInventory.Status.RESERVED,
                ],
                "vehicle_family": [str(self.model.family_id)],
                "color": ["白", "黑"],
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.context["vehicles"]),
            {self.vehicle, same_family_reserved},
        )
        self.assertEqual(
            response.context["selected"]["statuses"],
            [VehicleInventory.Status.AVAILABLE, VehicleInventory.Status.RESERVED],
        )
        self.assertEqual(response.context["selected"]["colors"], ["白", "黑"])
        self.assertEqual(
            response.context["selected"]["vehicle_family_ids"],
            [self.model.family_id],
        )

    def test_inventory_location_filter_combines_store_and_selected_dealers(self):
        other_dealer = SalesSource.objects.create(
            name="另一間車行",
            source_type=SalesSource.SourceType.DEALER,
        )
        dealer_vehicle = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-DEALER-ONE",
            ownership_store=self.store_a,
            location_store=self.store_a,
            current_dealer=self.dealer,
        )
        VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-DEALER-TWO",
            ownership_store=self.store_a,
            location_store=self.store_a,
            current_dealer=other_dealer,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("inventory_list"),
            {"location": ["store", f"dealer-{self.dealer.pk}"]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.context["vehicles"]),
            {self.vehicle, dealer_vehicle},
        )
        self.assertTrue(response.context["selected"]["store_selected"])
        self.assertEqual(
            response.context["selected"]["dealer_ids"],
            [self.dealer.pk],
        )

    def test_delivered_inventory_locks_location_but_allows_resolution(self):
        self.vehicle.status = VehicleInventory.Status.DELIVERED
        self.vehicle.save(update_fields=["status", "updated_at"])
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("inventory_edit", args=[self.vehicle.pk]),
            self.inventory_payload(
                current_dealer=self.dealer.pk,
                condition_resolution="交付後補登檢查結果",
            ),
        )

        self.assertRedirects(response, reverse("inventory_list"))
        self.vehicle.refresh_from_db()
        self.assertIsNone(self.vehicle.current_dealer)
        self.assertEqual(
            self.vehicle.condition_resolution,
            "交付後補登檢查結果",
        )

    def test_inventory_list_ignores_malformed_filter_ids(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("inventory_list"),
            {
                "vehicle_family": "not-a-number",
                "color": "bad",
                "ownership_store": "invalid",
                "location": "invalid",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.vehicle.identifier)

    def test_navigation_refactor_preserves_critical_order_controls(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("order_create"))

        self.assertContains(response, 'data-photo-preview="id_front"')
        self.assertContains(response, 'data-photo-preview="id_back"')
        self.assertContains(response, 'data-clear-file="id_id_front"')
        self.assertContains(response, 'data-clear-file="id_id_back"')
        self.assertContains(response, "刪除此筆配件")
        self.assertContains(response, "刪除此筆費用")
        self.assertContains(response, 'id="add-accessory"')
        self.assertContains(response, 'id="add-other-fee"')

    def test_dashboard_searches_all_business_and_related_fields(self):
        order = self.make_order()
        order.owner_email = "owner@example.com"
        order.delivery_destination = "汐止區康寧街測試倉庫"
        order.old_vehicle_tax = Decimal("4321")
        order.actual_balance += Decimal("4321")
        order.save()
        AccessoryLine.objects.create(
            order=order,
            name="專用後靠背",
            quantity=1,
            line_type=AccessoryLine.LineType.PURCHASE,
            amount=Decimal("876"),
            note="客戶指定黑色",
        )
        OtherFeeLine.objects.create(
            order=order, name="特殊文件代辦", amount=Decimal("345")
        )
        OrderEvent.objects.create(
            order=order,
            event_type="manual_note",
            description="已電話確認週六交車",
            actor_name="Staffc",
        )
        RegistrationDocument.objects.create(
            order=order,
            document_type=RegistrationDocument.DocumentType.OTHER_INSURANCE,
            name="第三人責任險",
            file=SimpleUploadedFile("liability.pdf", b"pdf"),
            uploaded_by="admin",
        )
        self.client.force_login(self.user)

        cases = (
            ("owner@example.com", "Email", "owner@example.com"),
            ("康寧街測試倉庫", "送達地點／託運目的地", "汐止區康寧街測試倉庫"),
            ("4321", "舊車未繳稅金", "4321"),
            ("專用後靠背", "配件名稱", "專用後靠背"),
            ("特殊文件代辦", "其他費用項目", "特殊文件代辦"),
            ("週六交車", "處理紀錄內容", "已電話確認週六交車"),
            ("第三人責任險", "領牌文件名稱", "第三人責任險"),
            ("待配車", "訂單狀態", "待配車"),
        )
        for query, label, value in cases:
            with self.subTest(query=query):
                response = self.client.get(reverse("order_list"), {"q": query})
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, order.owner_name)
                self.assertContains(response, label)
                # T-319：只有關鍵字包在 <mark> 裡，完整的值被標籤切開；拿掉標籤後畫面文字仍是完整的值。
                self.assertIn(value, response.content.decode().replace("<mark>", "").replace("</mark>", ""))
                self.assertContains(response, f"<mark>{query}</mark>")

    def test_dashboard_parent_brand_search_finds_child_brand_order(self):
        self.model.brand = "eMOVING"
        self.model.save(update_fields=["brand", "updated_at"])
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_list"), {"q": "SUZUKI"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, order.owner_name)
        self.assertContains(response, "廠牌")
        self.assertContains(response, "eMOVING")

    def test_dashboard_search_shows_full_id_number_match(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("order_list"), {"q": order.owner_id_number}
        )

        self.assertContains(response, "證件號碼／統一編號")
        # 2026-10-15 起只有店內人員使用，搜尋結果的證件號碼不再遮罩。
        self.assertContains(response, order.owner_id_number)
        self.assertNotContains(response, "＊")

    def test_dashboard_search_paginates_without_hiding_total_matches(self):
        SalesOrder.objects.bulk_create(
            [
                SalesOrder(
                    number=f"SO-SEARCH-{index:03d}",
                    owner_name=f"批次搜尋車主 {index}",
                    owner_phone=f"0900{index:06d}",
                    owner_address="測試地址",
                    owner_id_number=f"T{index:09d}",
                    vehicle_model=self.model,
                    color=self.color,
                    status=SalesOrder.Status.ALLOCATION_PENDING,
                )
                for index in range(51)
            ]
        )
        # bulk_create 不觸發 Django signals；大量匯入後必須執行正式的索引重建程序。
        call_command("rebuild_order_search_index", verbosity=0)
        self.client.force_login(self.user)

        first_page = self.client.get(
            reverse("order_list"), {"q": "批次搜尋車主", "per_page": 50}
        )
        second_page = self.client.get(
            reverse("order_list"), {"q": "批次搜尋車主", "per_page": 50, "page": 2}
        )

        self.assertEqual(first_page.context["page_obj"].paginator.count, 51)
        self.assertEqual(len(first_page.context["orders"]), 50)
        self.assertContains(first_page, "共 51 張訂單")
        self.assertContains(first_page, "第一頁")
        self.assertContains(first_page, "下一頁")
        self.assertContains(first_page, "最後一頁")
        self.assertContains(first_page, "輸入要前往的頁碼")
        self.assertEqual(len(second_page.context["orders"]), 1)
        self.assertContains(second_page, "上一頁")

    def test_forms_provide_field_specific_mobile_keyboard_hints(self):
        order_form = SalesOrderForm()
        accessory_form = AccessoryLineForm()
        fee_form = OtherFeeLineForm()

        self.assertEqual(
            order_form.fields["owner_name"].widget.attrs["lang"], "zh-Hant"
        )
        self.assertEqual(
            order_form.fields["owner_phone"].widget.attrs["inputmode"], "tel"
        )
        self.assertEqual(
            order_form.fields["owner_email"].widget.attrs["inputmode"], "email"
        )
        self.assertEqual(
            order_form.fields["owner_id_number"].widget.attrs["lang"], "en"
        )
        self.assertEqual(
            order_form.fields["vehicle_price"].widget.attrs["inputmode"],
            "decimal",
        )
        self.assertEqual(
            accessory_form.fields["quantity"].widget.attrs["inputmode"],
            "numeric",
        )
        self.assertEqual(
            accessory_form.fields["amount"].widget.attrs["readonly"], True
        )
        self.assertEqual(fee_form.fields["name"].widget.attrs["lang"], "zh-Hant")
        for field_name in ("source", "commission_recipient", "vehicle_model", "color"):
            self.assertEqual(
                order_form.fields[field_name].widget.attrs["data-searchable-select"],
                "1",
            )
        self.assertIn("form-control", accessory_form.fields["quantity"].widget.attrs["class"])
        self.assertIn("form-control", fee_form.fields["amount"].widget.attrs["class"])

    def test_base_loads_searchable_select_enhancement(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_create"))
        content = order_form_text(response)

        self.assertIn("searchable-select.js", content)
        self.assertContains(response, 'data-searchable-select="1"', count=4)
        self.assertIn("loadVehicleColors", content)
        self.assertIn("請先選擇車型", content)

    def test_cash_order_clears_installment_details_and_excludes_opening_fee(self):
        order = self.make_order()
        order.payment_type = SalesOrder.PaymentType.CASH
        order.installment_company = "和潤"
        order.installment_amount = Decimal("75000")
        order.installment_periods = 24
        order.installment_opening_fee = Decimal("2500")
        order.installment_monthly = Decimal("3125")

        order.save()
        order.refresh_from_db()

        self.assertEqual(order.installment_company, "")
        self.assertEqual(order.installment_amount, 0)
        self.assertEqual(order.installment_periods, 0)
        self.assertEqual(order.installment_opening_fee, 0)
        self.assertEqual(order.installment_monthly, 0)
        self.assertEqual(order.calculated_balance, Decimal("75200"))

    def test_installment_order_includes_opening_fee(self):
        order = self.make_order()
        order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        order.installment_company = "和潤"
        order.installment_periods = 24
        order.installment_opening_fee = Decimal("2500")
        order.installment_monthly = Decimal("3125")
        order.actual_balance = Decimal("77700")

        order.save()
        order.refresh_from_db()

        self.assertEqual(order.installment_opening_fee, Decimal("2500"))
        self.assertEqual(order.calculated_balance, Decimal("77700"))

    def test_payment_type_change_warns_before_clearing_installment_fields(self):
        template = (
            __import__("pathlib").Path("static/js/order-form.js").read_text(
                encoding="utf-8"
            )
        )

        self.assertIn("將清除分期公司、期數、開辦費與每期金額", template)
        self.assertIn('paymentType.value !== "installment"', template)
        self.assertIn('input.value = ""', template)

    def test_edit_order_records_reason_and_before_after_values(self):
        order = self.make_order()
        order.owner_type = SalesOrder.OwnerType.COMPANY
        order.id_front = uploaded_test_jpeg("old-front.jpg")
        order.save(update_fields=["owner_type", "id_front", "updated_at"])
        old_identity_path = Path(order.id_front.path)
        self.assertTrue(old_identity_path.exists())
        self.client.force_login(self.user)
        data = {
            "_order_revision": str(order.revision),
            "source_type": "store",
            "source": "",
            "owner_type": "company",
            "owner_name": "王小明有限公司",
            "owner_name_en": "",
            "owner_phone": order.owner_phone,
            "owner_email": "",
            "owner_birth_date": "",
            "owner_nationality": "",
            "owner_address": order.owner_address,
            "owner_id_number": order.owner_id_number,
            "residence_expiry": "",
            "id_verified": "on",
            "id_front-clear": "on",
            "vehicle_model": str(self.model.pk),
            "color": str(self.color.pk),
            "payment_type": "cash",
            "vehicle_price": "80000",
            "plate_insurance_fee": "0",
            "installment_opening_fee": "0",
            "deposit_amount": "4600",
            "deposit_date": str(timezone.localdate()),
            "deposit_method": "",
            "installment_company": "",
            "installment_periods": "0",
            "installment_monthly": "0",
            "is_trade_in_subsidy": "",
            "trade_in_plate": "",
            "old_owner_name": "",
            "subsidy_type": "",
            "old_vehicle_valuation": "0",
            "old_vehicle_tax": "0",
            "plate_choice": "none",
            "watched_numbers": "",
            "plate_preference_note": "",
            "delivery_method": "store_pickup",
            "delivery_destination": "",
            "note": "",
            "accessories-TOTAL_FORMS": "1",
            "accessories-INITIAL_FORMS": "0",
            "accessories-MIN_NUM_FORMS": "0",
            "accessories-MAX_NUM_FORMS": "1000",
            "accessories-0-name": "",
            "accessories-0-quantity": "",
            "accessories-0-line_type": "",
            "accessories-0-amount": "",
            "other_fees-TOTAL_FORMS": "1",
            "other_fees-INITIAL_FORMS": "0",
            "other_fees-MIN_NUM_FORMS": "0",
            "other_fees-MAX_NUM_FORMS": "1000",
            "other_fees-0-name": "",
            "other_fees-0-amount": "",
        }

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("order_edit", args=[order.pk]), data)

        self.assertRedirects(response, reverse("order_detail", args=[order.pk]))
        order.refresh_from_db()
        self.assertFalse(order.id_front)
        self.assertFalse(old_identity_path.exists())
        self.assertEqual(order.owner_name, "王小明有限公司")
        self.assertEqual(order.revision, 2)
        self.assertEqual(order.actual_balance, Decimal("75400"))
        self.assertEqual(order.balance_adjustment_reason, "系統摘要：修改訂單資料時保留人工尾款")
        change = order.changes.get()
        self.assertEqual(change.reason, "修改訂單資料")
        self.assertEqual(
            change.changes["車主姓名／公司名稱"],
            {"before": "王小明", "after": "王小明有限公司"},
        )

        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, "tester")
        self.assertContains(detail, "修改了")
        self.assertContains(detail, "修改訂單資料")
        self.assertContains(detail, "王小明有限公司")
        self.assertNotContains(
            detail,
            '<strong class="change-label">owner_name</strong>',
            html=True,
        )

    def test_change_history_translates_codes_money_and_line_items(self):
        order = self.make_order()
        OrderChange.objects.create(
            order=order,
            actor_name="王行政",
            reason="依客戶確認內容調整",
            changes={
                "主要付款方式": {"before": "installment", "after": "cash"},
                "訂金": {"before": "5000", "after": "8000"},
                "選號方式": {"before": "none", "after": "preference"},
                "配件": {
                    "before": [],
                    "after": [
                        {
                            "名稱": "手機架",
                            "數量": 1,
                            "類型": "加購",
                            "金額": "850",
                            "安裝日期": "",
                            "備註": "",
                        }
                    ],
                },
            },
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_detail", args=[order.pk]))

        self.assertContains(response, "王行政")
        self.assertContains(response, "依客戶確認內容調整")
        self.assertContains(response, "分期")
        self.assertContains(response, "現金")
        self.assertContains(response, "$5,000")
        self.assertContains(response, "$8,000")
        self.assertContains(response, "一般領牌偏好")
        self.assertContains(response, "手機架 × 1")
        change_history = response.content.decode().split(
            '<div class="change-history">', 1
        )[1].split("</section>", 1)[0]
        self.assertNotIn("installment", change_history)
        self.assertNotIn("preference", change_history)
        self.assertNotIn("&#x27;名稱&#x27;", change_history)

    def test_signed_contract_can_allocate_and_locks_vehicle(self):
        order = self.make_order(signed=True)

        order.allocate(self.vehicle)

        order.refresh_from_db()
        self.vehicle.refresh_from_db()
        self.assertEqual(self.vehicle.status, VehicleInventory.Status.RESERVED)
        self.assertEqual(order.allocated_vehicle, self.vehicle)
        self.assertEqual(order.status, SalesOrder.Status.ALLOCATED)

    def test_reallocation_atomically_releases_original_and_reserves_new_vehicle(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        replacement = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-002",
            ownership_store=self.store_a,
            location_store=self.store_a,
        )
        self.client.force_login(self.user)

        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, "更換配車")
        response = self.client.post(
            reverse("reallocate_vehicle", args=[order.pk]),
            {
                "vehicle": replacement.pk,
                "reason": "原車車況異常",
            },
        )

        self.assertRedirects(
            response,
            order_step_url(order.pk, "allocation"),
        )
        order.refresh_from_db()
        self.vehicle.refresh_from_db()
        replacement.refresh_from_db()
        self.assertEqual(order.allocated_vehicle, replacement)
        self.assertEqual(
            self.vehicle.status, VehicleInventory.Status.AVAILABLE
        )
        self.assertEqual(
            replacement.status, VehicleInventory.Status.RESERVED
        )
        change = order.changes.latest("created_at")
        self.assertEqual(change.reason, "原車車況異常")
        self.assertEqual(
            change.changes["已配車輛"]["before"], str(self.vehicle)
        )
        self.assertEqual(
            change.changes["已配車輛"]["after"], str(replacement)
        )

    def test_allocation_summary_shows_readable_vehicle_overview(self):
        self.model.model_number = "UQ125DA"
        self.model.model_year = 2026
        self.model.model_code = VehicleModel.ModelType.FRONT_DISC_REAR_DRUM
        self.model.save(
            update_fields=["model_number", "model_year", "model_code", "updated_at"]
        )
        self.vehicle.manufactured_year_month = "2026/08"
        self.vehicle.save(update_fields=["manufactured_year_month", "updated_at"])
        order = self.make_order()
        order.allocate(self.vehicle)
        self.client.force_login(self.user)

        detail = self.client.get(reverse("order_detail", args=[order.pk]))

        self.assertContains(detail, "allocation-overview")
        self.assertContains(detail, "車輛配對完成")
        self.assertContains(detail, "引擎號碼")
        self.assertContains(detail, "ENG-001")
        self.assertContains(detail, "測試廠牌 通勤 125")
        self.assertContains(detail, "2026 年式")
        self.assertContains(detail, "型號 UQ125DA")
        self.assertContains(detail, "前碟後鼓")
        self.assertContains(detail, "車色 白")
        self.assertContains(detail, "出廠 2026/08")
        self.assertContains(detail, "本店")

    def test_reallocation_is_blocked_after_registration_has_started(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        order.registration_date = timezone.localdate()
        order.final_plate_number = "ABC-1234"
        order.save(
            update_fields=[
                "registration_date",
                "final_plate_number",
                "updated_at",
            ]
        )
        replacement = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-003",
            ownership_store=self.store_a,
            location_store=self.store_a,
        )
        self.client.force_login(self.user)

        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, "目前無法改配")
        response = self.client.post(
            reverse("reallocate_vehicle", args=[order.pk]),
            {
                "vehicle": replacement.pk,
                "reason": "嘗試改配",
            },
        )

        self.assertRedirects(
            response,
            order_step_url(order.pk, "allocation"),
        )
        order.refresh_from_db()
        self.vehicle.refresh_from_db()
        replacement.refresh_from_db()
        self.assertEqual(order.allocated_vehicle, self.vehicle)
        self.assertEqual(
            self.vehicle.status, VehicleInventory.Status.RESERVED
        )
        self.assertEqual(
            replacement.status, VehicleInventory.Status.AVAILABLE
        )

    def test_registration_date_alone_does_not_block_reallocation(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        order.registration_date = timezone.localdate()
        order.save(update_fields=["registration_date", "updated_at"])
        replacement = VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number="ENG-004",
            ownership_store=self.store_a,
            location_store=self.store_a,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("reallocate_vehicle", args=[order.pk]),
            {
                "vehicle": replacement.pk,
                "reason": "僅有舊版預計領牌日期",
            },
        )

        self.assertRedirects(
            response,
            order_step_url(order.pk, "allocation"),
        )
        order.refresh_from_db()
        self.assertEqual(order.allocated_vehicle, replacement)

    def test_order_detail_uses_flexible_work_tabs(self):
        from pathlib import Path

        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_detail", args=[order.pk]))

        self.assertContains(response, "data-order-step-bar")
        for step_name in ("訂車與配件", "訂金", "列印與簽署文件", "配車", "領牌", "收入與支出", "交車與收尾款", "補助"):
            self.assertContains(response, step_name)
        self.assertContains(response, 'role="tablist"', count=1)
        self.assertContains(response, 'role="tabpanel"', count=11)
        self.assertContains(response, 'id="panel-attachments"')
        self.assertContains(response, 'id="panel-order"')
        self.assertContains(response, 'id="panel-registration"')
        self.assertContains(response, 'id="signed-documents"')
        self.assertContains(response, "簽署文件留存")
        self.assertContains(response, "data-document-upload")
        self.assertContains(response, "data-auto-upload")
        # 補助文件一律可上傳（T-128），沒有汰舊也不藏上傳鈕。
        self.assertNotIn("data-subsidy-upload-control hidden", order_form_text(response))
        self.assertContains(response, reverse("contract_upload", args=[order.pk]))
        self.assertContains(
            response, reverse("privacy_consent_upload", args=[order.pk])
        )
        self.assertContains(response, "領牌資料與文件")
        self.assertContains(response, "車輛交付")
        self.assertContains(response, "配車後開放")
        self.assertNotIn("workflow-strip", order_form_text(response))

        script = Path("static/js/order-workspace.js").read_text(encoding="utf-8")
        self.assertIn("searchParams.set('tab', key)", script)
        self.assertIn("beforeunload", script)
        self.assertIn('[role="tabpanel"][data-step-key]', script)
        self.assertIn("ArrowRight", script)

    def test_documents_tab_opens_documents_step(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.get(f"{reverse('order_detail', args=[order.pk])}?tab=documents&created=1")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'is-active" id="panel-documents" data-step-key="documents" role="tabpanel"')
        self.assertContains(response, 'id="tab-documents" role="tab" aria-controls="panel-documents" aria-selected="true"')
        self.assertContains(response, 'id="print-contract-dialog"')

    def test_subsidy_documents_are_available_before_allocation(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            is_trade_in_subsidy=True,
            trade_in_plate="ABC-1234",
            subsidy_type="汰舊換新",
        )
        order.refresh_from_db()
        self.client.force_login(self.user)

        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, "可與配車同時進行")
        self.assertContains(detail, "舊車主身分證正面")
        # 補助文件改選填（T-95）：狀態只算資料，文件另列已上傳幾份。
        self.assertContains(detail, "✓ 資料齊全")
        self.assertContains(detail, "補助文件已上傳 0／6（選填）")
        self.assertContains(detail, "舊車主存摺封面")
        # 新車主存摺封面改在補助分頁上傳（選填），不列入必備文件。
        self.assertContains(detail, "新車主存摺封面")

        response = self.client.post(
            reverse("subsidy_document_upload", args=[order.pk]),
            {
                "document_type": SubsidyDocument.DocumentType.OLD_OWNER_ID_FRONT,
                "file": uploaded_test_jpeg("old-owner-front.jpg"),
            },
        )
        self.assertRedirects(response, order_step_url(order.pk, "subsidy"))
        self.assertIsNone(order.allocated_vehicle)
        self.assertTrue(
            order.subsidy_documents.filter(
                document_type=SubsidyDocument.DocumentType.OLD_OWNER_ID_FRONT
            ).exists()
        )

    def test_subsidy_tab_updates_data_balance_and_change_history(self):
        order = self.make_order()
        self.client.force_login(self.user)

        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, 'data-subsidy-form')
        self.assertNotIn('data-subsidy-save-dock', order_form_text(detail))
        self.assertContains(detail, "修改後會自動儲存")
        self.assertNotIn("修改補助基本資料", order_form_text(detail))

        response = self.client.post(
            reverse("subsidy_data_update", args=[order.pk]),
            {
                "_order_revision": order.revision,
                "is_trade_in_subsidy": "on",
                "trade_in_plate": "abc-1234",
                "old_owner_name": "陳大華",
                "old_owner_id_number": "b123456789",
                "subsidy_type": "汰舊換新",
                "old_vehicle_valuation": "10000",
                "old_vehicle_tax": "500",
                "change_reason": "客戶提供舊車資料",
            },
        )

        self.assertRedirects(
            response,
            order_step_url(order.pk, "subsidy"),
        )
        balance_before = order.calculated_balance
        order.refresh_from_db()
        # 2026-10-22 T-81 方案 A：汰舊開關、舊車估價與未繳稅金不再由補助頁送出；送了也不採用，尾款不變。
        self.assertFalse(order.is_trade_in_subsidy)
        self.assertEqual(order.trade_in_plate, "ABC-1234")
        self.assertEqual(order.old_owner_id_number, "B123456789")
        self.assertEqual((order.old_vehicle_valuation, order.old_vehicle_tax), (0, 0))
        self.assertEqual(order.calculated_balance, balance_before)
        self.assertEqual(order.revision, 2)
        change = order.changes.latest("created_at")
        self.assertEqual(change.actor_name, "tester")
        self.assertEqual(change.reason, "修改補助資料")
        self.assertIn("舊車車牌", change.changes)
        self.assertIn("舊車主身分證字號", change.changes)
        self.assertNotIn("舊車估價", change.changes)

    def test_completed_order_can_enable_subsidy_and_upload_documents(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            status=SalesOrder.Status.COMPLETED,
            delivered_at=timezone.now(),
            delivered_by="tester",
        )
        order.refresh_from_db()
        self.assertFalse(order.is_editable)
        self.assertTrue(order.can_manage_subsidy)
        self.client.force_login(self.user)

        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, 'data-subsidy-form')
        # 2026-10-22 T-81 方案 A：不再手動勾「申請汰舊／政府補助」，加入汰舊類補助項目就啟用。
        self.assertNotIn("申請汰舊／政府補助", order_form_text(detail))
        SubsidyProgram.objects.update_or_create(name="汰舊換新", defaults={"category": "other", "requires_old_vehicle": True, "active": True})[0]

        response = self.client.post(
            reverse("subsidy_data_update", args=[order.pk]),
            {
                "_order_revision": order.revision,
                "old_owner_same_as_owner": "on",
                "trade_in_plate": "old-1234",
                "old_owner_name": "",
                "old_owner_id_number": "",
                "change_reason": "交付後開始辦理補助",
                "subsidy_items-TOTAL_FORMS": "1", "subsidy_items-INITIAL_FORMS": "0",
                "subsidy_items-MIN_NUM_FORMS": "0", "subsidy_items-MAX_NUM_FORMS": "1000",
                "subsidy_items-0-item_name": "汰舊換新", "subsidy_items-0-category": "other",
                "subsidy_items-0-status": "not_submitted",
            },
        )
        self.assertRedirects(
            response,
            order_step_url(order.pk, "subsidy"),
        )
        order.refresh_from_db()
        self.assertTrue(order.is_trade_in_subsidy)
        self.assertEqual(order.trade_in_plate, "OLD-1234")
        self.assertEqual(order.status, SalesOrder.Status.COMPLETED)

        response = self.client.post(
            reverse("subsidy_document_upload", args=[order.pk]),
            {
                "document_type": SubsidyDocument.DocumentType.RECYCLING_RECEIPT,
                "file": uploaded_test_pdf("recycling-receipt.pdf"),
            },
        )
        self.assertRedirects(response, order_step_url(order.pk, "subsidy"))
        self.assertTrue(
            order.subsidy_documents.filter(
                document_type=SubsidyDocument.DocumentType.RECYCLING_RECEIPT
            ).exists()
        )

    def test_subsidy_toggle_persists_immediately_and_updates_revision(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            status=SalesOrder.Status.COMPLETED,
            delivered_at=timezone.now(),
            delivered_by="tester",
        )
        order.refresh_from_db()
        self.client.force_login(self.user)

        inactive_detail = self.client.get(reverse("order_detail", args=[order.pk]))
        # 2026-10-22 T-81：畫面不再有開關（改由補助項目推導），端點保留。
        self.assertNotIn("data-subsidy-toggle-url", order_form_text(inactive_detail))
        self.assertNotIn("data-subsidy-upload-control hidden", order_form_text(inactive_detail))

        response = self.client.post(
            reverse("subsidy_toggle", args=[order.pk]),
            {"enabled": "1", "_order_revision": order.revision},
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["enabled"])
        order.refresh_from_db()
        self.assertTrue(order.is_trade_in_subsidy)
        self.assertEqual(payload["revision"], order.revision)
        self.assertEqual(order.status, SalesOrder.Status.COMPLETED)
        self.assertEqual(order.changes.latest("created_at").reason, "啟用補助申請")
        self.assertEqual(
            order.events.latest("created_at").event_type,
            "subsidy_enabled",
        )

        active_detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(active_detail, "data-subsidy-upload-control")
        self.assertNotIn("data-subsidy-upload-control hidden", order_form_text(active_detail))

    def test_subsidy_toggle_rejects_stale_revision_and_cancelled_order(self):
        order = self.make_order()
        self.client.force_login(self.user)

        stale = self.client.post(
            reverse("subsidy_toggle", args=[order.pk]),
            {"enabled": "1", "_order_revision": order.revision - 1},
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(stale.status_code, 409)
        self.assertTrue(stale.json()["conflict"])
        order.refresh_from_db()
        self.assertFalse(order.is_trade_in_subsidy)

        SalesOrder.objects.filter(pk=order.pk).update(
            status=SalesOrder.Status.CANCELLED,
        )
        order.refresh_from_db()
        cancelled = self.client.post(
            reverse("subsidy_toggle", args=[order.pk]),
            {"enabled": "1", "_order_revision": order.revision},
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(cancelled.status_code, 409)
        self.assertIn("已取消訂單", cancelled.json()["error"])
        order.refresh_from_db()
        self.assertFalse(order.is_trade_in_subsidy)

    def test_subsidy_toggle_script_unlocks_uploads_without_reload(self):
        script = Path("static/js/subsidy-items.js").read_text(encoding="utf-8")

        self.assertIn("data-subsidy-upload-control", script)
        self.assertIn("subsidyForm.dataset.subsidyToggleUrl", script)
        self.assertIn("revisionInput.value = String(payload.revision)", script)
        self.assertIn("setUploadControls(payload.enabled)", script)
        self.assertNotIn("window.location.reload", script)

    def test_subsidy_form_is_autosaved_without_save_dock(self):
        # 1.81.0：補助改由訂單頁統一自動儲存，浮動儲存列移除。
        script = Path("static/js/subsidy-items.js").read_text(encoding="utf-8")
        self.assertNotIn("data-subsidy-save-dock", script)
        workspace = Path("static/js/order-workspace.js").read_text(encoding="utf-8")
        self.assertIn("form.requestSubmit();", workspace)

    def test_cancelled_order_keeps_subsidy_locked(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            status=SalesOrder.Status.CANCELLED,
        )
        order.refresh_from_db()
        self.assertFalse(order.can_manage_subsidy)
        self.client.force_login(self.user)

        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertNotContains(detail, 'data-subsidy-form')

        response = self.client.post(
            reverse("subsidy_data_update", args=[order.pk]),
            {
                "_order_revision": order.revision,
                "is_trade_in_subsidy": "on",
                "trade_in_plate": "OLD-1234",
                "subsidy_type": "汰舊換新",
                "old_vehicle_valuation": "0",
                "old_vehicle_tax": "0",
                "change_reason": "已取消訂單不應修改",
            },
        )
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertFalse(order.is_trade_in_subsidy)

        response = self.client.post(
            reverse("subsidy_document_upload", args=[order.pk]),
            {
                "document_type": SubsidyDocument.DocumentType.RECYCLING_RECEIPT,
                "file": uploaded_test_pdf("blocked.pdf"),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(order.subsidy_documents.exists())

    def test_subsidy_update_preserves_manually_adjusted_balance(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            actual_balance=Decimal("76000"),
            balance_adjustment_reason="既有人工調整",
        )
        order.refresh_from_db()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("subsidy_data_update", args=[order.pk]),
            {
                "_order_revision": order.revision,
                "is_trade_in_subsidy": "on",
                "trade_in_plate": "OLD-123",
                "old_owner_name": "",
                "subsidy_type": "汰舊換新",
                "old_vehicle_valuation": "5000",
                "old_vehicle_tax": "0",
                "change_reason": "新增舊車估價",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        # 2026-10-22 T-81：舊車估價不再由補助頁輸入，試算尾款不變，人工尾款照樣保留。
        self.assertEqual(order.actual_balance, Decimal("76000"))
        self.assertEqual(order.calculated_balance, Decimal("75200"))
        self.assertEqual(order.old_vehicle_valuation, 0)
        self.assertEqual(order.balance_adjustment_reason, "系統摘要：修改補助資料時保留人工尾款")

    def test_disabling_subsidy_preserves_uploaded_documents(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            is_trade_in_subsidy=True,
            old_owner_same_as_owner=False,
            trade_in_plate="OLD-123",
            subsidy_type="汰舊換新",
        )
        order.refresh_from_db()
        # 2026-10-22 T-81 方案 A：沒有汰舊類補助項目就關閉汰舊流程（這張單只有非汰舊的補助項目）。
        item = SubsidyItem.objects.create(order=order, category="other", item_name="新購補助")
        document = SubsidyDocument.objects.create(
            order=order,
            document_type=SubsidyDocument.DocumentType.OLD_VEHICLE_REGISTRATION,
            file=SimpleUploadedFile(
                "old-license.pdf", b"license", content_type="application/pdf"
            ),
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("subsidy_data_update", args=[order.pk]),
            {
                "_order_revision": order.revision,
                "trade_in_plate": "OLD-123",
                "old_owner_name": "",
                "change_reason": "客戶暫停補助申請",
                "subsidy_items-TOTAL_FORMS": "1", "subsidy_items-INITIAL_FORMS": "1",
                "subsidy_items-MIN_NUM_FORMS": "0", "subsidy_items-MAX_NUM_FORMS": "1000",
                "subsidy_items-0-id": str(item.pk), "subsidy_items-0-order": str(order.pk),
                "subsidy_items-0-item_name": "新購補助", "subsidy_items-0-category": "other",
                "subsidy_items-0-status": "not_submitted",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertFalse(order.is_trade_in_subsidy)
        self.assertTrue(SubsidyDocument.objects.filter(pk=document.pk).exists())

    def test_subsidy_update_rejects_stale_revision(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("subsidy_data_update", args=[order.pk]),
            {
                "_order_revision": order.revision - 1,
                "is_trade_in_subsidy": "on",
                "trade_in_plate": "OLD-123",
                "old_owner_name": "",
                "subsidy_type": "汰舊換新",
                "old_vehicle_valuation": "0",
                "old_vehicle_tax": "0",
                "change_reason": "測試過期版本",
            },
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertFalse(order.is_trade_in_subsidy)

    def test_subsidy_requirements_add_declaration_for_different_owner(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            is_trade_in_subsidy=True,
            old_owner_same_as_owner=False,
            trade_in_plate="OLD-123",
            subsidy_type="汰舊換新",
            old_owner_name="陳大華",
        )
        order.refresh_from_db()

        missing = order.missing_subsidy_requirements()

        # 補助文件改選填（T-95）：缺項只算資料；聲明書仍列入送件前要備妥的文件。
        self.assertEqual(missing, ["舊車主身分證字號"])
        self.assertEqual(order.subsidy_required_count, 4)
        self.assertIn(SubsidyDocument.DocumentType.OWNER_DECLARATION, order.required_subsidy_document_types())
        self.assertEqual(order.subsidy_document_progress(), (0, 7))

        self.client.force_login(self.user)
        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, "新車主存摺封面")
        self.assertContains(detail, "舊車主存摺封面")
        self.assertContains(detail, "舊車主身分證字號")

    def test_subsidy_fixed_document_can_be_replaced_and_downloaded(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            is_trade_in_subsidy=True,
            trade_in_plate="ABC-1234",
            subsidy_type="汰舊換新",
        )
        order.refresh_from_db()
        self.client.force_login(self.user)
        upload_url = reverse("subsidy_document_upload", args=[order.pk])

        response = self.client.post(
            upload_url,
            {
                "document_type": SubsidyDocument.DocumentType.SCRAP_CERTIFICATE,
                "file": uploaded_test_pdf("first.pdf"),
            },
        )
        self.assertRedirects(response, order_step_url(order.pk, "subsidy"))
        first_document = order.subsidy_documents.get(
            document_type=SubsidyDocument.DocumentType.SCRAP_CERTIFICATE
        )
        first_path = Path(first_document.file.path)
        self.assertTrue(first_path.exists())

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                upload_url,
                {
                    "document_type": SubsidyDocument.DocumentType.SCRAP_CERTIFICATE,
                    "file": uploaded_test_pdf("replacement.pdf"),
                },
            )
        self.assertRedirects(response, order_step_url(order.pk, "subsidy"))
        self.assertFalse(first_path.exists())

        documents = order.subsidy_documents.filter(
            document_type=SubsidyDocument.DocumentType.SCRAP_CERTIFICATE
        )
        self.assertEqual(documents.count(), 1)
        document = documents.get()
        response = self.client.get(
            reverse("subsidy_document_file", args=[document.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Pragma"], "no-cache")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_order_page_editing_is_shared_and_protected_by_revision(self):
        # 1.82.0：訂單內容直接在訂單頁編輯，不再獨佔；同時開啟時靠版本號避免互相覆蓋。
        order = self.make_order()
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(reverse("order_edit", args=[order.pk])), order_step_url(order.pk, "order"))
        second_user = get_user_model().objects.create_user(
            username="second-editor", password="test-pass-123"
        )
        second_client = self.client_class()
        second_client.force_login(second_user)
        for client in (self.client, second_client):
            page = client.get(reverse("order_detail", args=[order.pk]), {"tab": "order"})
            self.assertContains(page, 'data-inline-order')
        order.refresh_from_db()
        self.assertEqual(order.editing_by, "")

    def test_multiple_other_subsidy_documents_accept_safe_file_types(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            is_trade_in_subsidy=True,
            trade_in_plate="ABC-1234",
            subsidy_type="汰舊換新",
        )
        self.client.force_login(self.user)
        upload_url = reverse("subsidy_document_upload", args=[order.pk])

        uploads = [
            (
                "補助切結書",
                "客戶補簽",
                uploaded_test_pdf("declaration.pdf"),
            ),
            (
                "補助試算表",
                "",
                uploaded_test_xlsx("calculation.xlsx"),
            ),
        ]
        for name, note, upload in uploads:
            response = self.client.post(
                upload_url,
                {
                    "document_type": SubsidyDocument.DocumentType.OTHER,
                    "name": name,
                    "note": note,
                    "file": upload,
                },
            )
            self.assertRedirects(
                response, order_step_url(order.pk, "subsidy")
            )

        documents = order.subsidy_documents.filter(
            document_type=SubsidyDocument.DocumentType.OTHER
        )
        self.assertEqual(documents.count(), 2)
        self.assertEqual(
            set(documents.values_list("name", flat=True)),
            {"補助切結書", "補助試算表"},
        )
        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, "其他補助文件")
        self.assertContains(detail, "補助切結書")
        self.assertContains(detail, "客戶補簽")

    def test_other_subsidy_document_rejects_missing_name_and_executable(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            is_trade_in_subsidy=True
        )
        self.client.force_login(self.user)
        upload_url = reverse("subsidy_document_upload", args=[order.pk])

        for name, filename in (("", "missing-name.pdf"), ("惡意檔案", "bad.exe")):
            response = self.client.post(
                upload_url,
                {
                    "document_type": SubsidyDocument.DocumentType.OTHER,
                    "name": name,
                    "file": SimpleUploadedFile(
                        filename,
                        b"unsafe",
                        content_type="application/octet-stream",
                    ),
                },
            )
            self.assertRedirects(
                response, order_step_url(order.pk, "subsidy")
            )

        self.assertFalse(
            order.subsidy_documents.filter(
                document_type=SubsidyDocument.DocumentType.OTHER
            ).exists()
        )

    @patch("sales.views.recognize_id_card")
    def test_old_owner_id_upload_automatically_fills_empty_fields(self, recognize):
        recognize.return_value = {
            "fields": {
                "name": "陳大華",
                "id_number": "B123456789",
                "id_number_valid": True,
            },
            "warnings": [],
        }
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            is_trade_in_subsidy=True,
            old_owner_same_as_owner=False,
        )
        self.client.force_login(self.user)
        upload_url = reverse("subsidy_document_upload", args=[order.pk])

        for document_type, filename in (
            (SubsidyDocument.DocumentType.OLD_OWNER_ID_FRONT, "front.jpg"),
            (SubsidyDocument.DocumentType.OLD_OWNER_ID_BACK, "back.jpg"),
        ):
            response = self.client.post(
                upload_url,
                {
                    "document_type": document_type,
                    "file": uploaded_test_jpeg(filename),
                },
            )
            self.assertRedirects(
                response, order_step_url(order.pk, "subsidy")
            )

        order.refresh_from_db()
        self.assertEqual(order.old_owner_name, "陳大華")
        self.assertEqual(order.old_owner_id_number, "B123456789")
        self.assertEqual(order.old_owner_ocr_name, "")
        self.assertEqual(order.old_owner_ocr_id_number, "")
        recognize.assert_called_once()

    @patch("sales.views.recognize_id_card")
    def test_old_owner_ocr_conflict_requires_user_decision(self, recognize):
        recognize.return_value = {
            "fields": {
                "name": "OCR 姓名",
                "id_number": "B123456789",
                "id_number_valid": True,
            },
            "warnings": [],
        }
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            is_trade_in_subsidy=True,
            old_owner_same_as_owner=False,
            old_owner_name="人工姓名",
            old_owner_id_number="A123456789",
        )
        self.client.force_login(self.user)
        upload_url = reverse("subsidy_document_upload", args=[order.pk])
        for document_type, filename in (
            (SubsidyDocument.DocumentType.OLD_OWNER_ID_FRONT, "front.jpg"),
            (SubsidyDocument.DocumentType.OLD_OWNER_ID_BACK, "back.jpg"),
        ):
            self.client.post(
                upload_url,
                {
                    "document_type": document_type,
                    "file": uploaded_test_jpeg(filename),
                },
            )

        order.refresh_from_db()
        self.assertEqual(order.old_owner_name, "人工姓名")
        self.assertEqual(order.old_owner_ocr_name, "OCR 姓名")
        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(detail, "採用辨識結果")

        response = self.client.post(
            reverse("subsidy_ocr_decision", args=[order.pk]),
            {"decision": "apply"},
        )
        self.assertRedirects(
            response,
            order_step_url(order.pk, "subsidy"),
        )
        order.refresh_from_db()
        self.assertEqual(order.old_owner_name, "OCR 姓名")
        self.assertEqual(order.old_owner_id_number, "B123456789")
        self.assertEqual(order.old_owner_ocr_name, "")

    def test_non_subsidy_order_accepts_subsidy_upload(self):
        # 沒有汰舊也能上傳補助文件（使用者 2026-11-07 T-128）；上傳不開啟汰舊流程。
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("subsidy_document_upload", args=[order.pk]),
            {
                "document_type": SubsidyDocument.DocumentType.RECYCLING_RECEIPT,
                "file": uploaded_test_pdf("receipt.pdf"),
            },
        )

        self.assertRedirects(response, order_step_url(order.pk, "subsidy"))
        self.assertTrue(order.subsidy_documents.exists())
        order.refresh_from_db()
        self.assertFalse(order.is_trade_in_subsidy)

    def test_registration_requires_date_and_plate_only(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        self.client.force_login(self.user)

        missing = order.missing_registration_requirements()
        # 2026-11-11 T-145 起領牌文件全部選填：只看領牌日與車牌（取代 10-22 T-95 的行照、登記書）。
        self.assertEqual(missing, ["領牌日期", "車牌號碼"])

        response = self.client.post(
            reverse("registration_complete", args=[order.pk])
        )

        self.assertRedirects(response, order_step_url(order.pk, "registration"))
        order.refresh_from_db()
        self.assertFalse(order.is_registration_complete)
        self.assertEqual(order.status, SalesOrder.Status.ALLOCATED)

    def test_retired_registration_documents_are_hidden_and_rejected(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        self.client.force_login(self.user)

        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertNotIn("監理站單據", order_form_text(detail))
        self.assertContains(detail, "強制險單")
        self.assertContains(detail, "data-document-upload")
        self.assertContains(detail, "data-auto-upload")
        self.assertContains(detail, "document-upload-progress.js")
        self.assertNotIn("this.form.submit()", order_form_text(detail))
        progress_script = Path("static/js/document-upload-progress.js").read_text(
            encoding="utf-8"
        )
        self.assertIn('request.upload.addEventListener("progress"', progress_script)
        self.assertIn('request.upload.addEventListener("load"', progress_script)
        self.assertIn("new FormData(form)", progress_script)
        self.assertIn('fileInput.value = ""', progress_script)

        response = self.client.post(
            reverse("registration_document_upload", args=[order.pk]),
            {
                "document_type": (
                    RegistrationDocument.DocumentType.MOTOR_VEHICLE_RECEIPT
                ),
                "name": "",
                "file": uploaded_test_pdf("retired.pdf"),
            },
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])
        self.assertIn("已取消", response.json()["message"])
        self.assertFalse(order.registration_documents.exists())

    def test_completed_registration_accepts_missing_documents_and_replacements(self):
        # 領牌完成後仍可補傳還沒有的文件；傳錯的也能替換（使用者 2026-11-06 T-121，取代 2026-10-15 的鎖定）。
        order = self.make_order()
        order.allocate(self.vehicle)
        for document_type in (
            RegistrationDocument.DocumentType.NEW_LICENSE,
            RegistrationDocument.DocumentType.REGISTRATION_APPLICATION,
            RegistrationDocument.DocumentType.COMPULSORY_INSURANCE,
        ):
            RegistrationDocument.objects.create(order=order, document_type=document_type,
                                                file=SimpleUploadedFile(f"{document_type}.pdf", b"doc", content_type="application/pdf"))
        SalesOrder.objects.filter(pk=order.pk).update(registration_date=date(2026, 7, 29), final_plate_number="ABC-1234")
        order.refresh_from_db()
        order.complete_registration("tester")
        self.client.force_login(self.user)
        detail = self.client.get(order_step_url(order.pk, "registration")).content.decode()
        self.assertIn('name="document_type" value="invoice"', detail)
        self.assertIn('name="document_type" value="new_license"', detail)
        response = self.client.post(reverse("registration_document_upload", args=[order.pk]), {
            "document_type": RegistrationDocument.DocumentType.INVOICE, "name": "", "file": uploaded_test_pdf("late.pdf"),
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(order.registration_documents.filter(document_type="invoice").exists())
        response = self.client.post(reverse("registration_document_upload", args=[order.pk]), {
            "document_type": RegistrationDocument.DocumentType.NEW_LICENSE, "name": "", "file": uploaded_test_pdf("again.pdf"),
        }, HTTP_ACCEPT="application/json", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(order.registration_documents.filter(document_type="new_license").count(), 1)
        order.refresh_from_db()
        self.assertTrue(order.is_registration_complete)

    def test_legacy_retired_document_does_not_lock_reallocation(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        RegistrationDocument.objects.create(
            order=order,
            document_type=RegistrationDocument.DocumentType.MOTOR_VEHICLE_RECEIPT,
            file=SimpleUploadedFile(
                "legacy.pdf", b"legacy", content_type="application/pdf"
            ),
        )

        self.assertFalse(order.has_registration_started)

        RegistrationDocument.objects.create(
            order=order,
            document_type=RegistrationDocument.DocumentType.INVOICE,
            file=SimpleUploadedFile(
                "invoice.pdf", b"invoice", content_type="application/pdf"
            ),
        )
        self.assertTrue(order.has_registration_started)

    def test_registration_document_async_upload_returns_progress_destination(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("registration_document_upload", args=[order.pk]),
            {
                "document_type": RegistrationDocument.DocumentType.INVOICE,
                "name": "",
                "file": uploaded_test_pdf("invoice.pdf"),
            },
            HTTP_ACCEPT="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(
            response.json()["redirect_url"],
            order_step_url(order.pk, "registration"),
        )
        self.assertTrue(
            order.registration_documents.filter(
                document_type=RegistrationDocument.DocumentType.INVOICE
            ).exists()
        )

    def test_manual_vehicle_cost_with_matching_rule_is_not_reported_missing(self):
        """1.63.0 前人工輸入成本的訂單不會連結規則；有適用規則時不得誤報「找不到成本規則」。"""
        missing = "目前找不到符合此車型與領牌日期的成本規則"
        order = self.make_order()
        order.allocate(self.vehicle)
        profile, _ = OrderOperationsProfile.objects.get_or_create(order=order)
        OrderOperationsProfile.objects.filter(pk=profile.pk).update(
            vehicle_cost=Decimal("60000"), vehicle_cost_rule=None, vehicle_cost_manual=True,
            manual_financial_fields=["vehicle_cost"],
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("registration_save", args=[order.pk]),
            {"registration_date": "2026-07-29", "final_plate_number": "abc-1234"},
            follow=True,
        )
        self.assertNotIn(missing, order_form_text(response))
        self.assertNotIn("找不到適用的車輛結算成本規則", order_form_text(response))
        # 領牌步驟的金額摘要（T-99）：車輛結算成本卡標「人工輸入」，金額靠右。
        self.assertContains(response, '<span class="ledger-tag ledger-tag--manual">人工輸入</span>')
        self.assertContains(response, "<dt>結算成本</dt><dd>$60,000</dd>")
        self.assertIsNone(OrderOperationsProfile.objects.get(pk=profile.pk).vehicle_cost_rule_id)

        self.settlement_rule.delete()
        response = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(response, missing)

    def test_registration_form_has_no_default_date_and_no_county(self):
        # 領牌縣市已不需要（使用者 2026-10-15），表單只剩領牌日期與車牌。
        # 領牌日不再預設今天，請填實際領牌日（使用者 2026-11-07 T-127 p6 選 B）。
        order = self.make_order()
        form = RegistrationStageForm(instance=order)
        self.assertIsNone(form.initial.get("registration_date"))
        self.assertNotIn("registration_county", form.fields)
        SalesOrder.objects.filter(pk=order.pk).update(registration_date=date(2026, 7, 29))
        order.refresh_from_db()
        form = RegistrationStageForm(instance=order)
        self.assertEqual(form["registration_date"].value(), date(2026, 7, 29))

    def test_registration_save_completes_when_documents_already_uploaded(self):
        # 先傳文件、後填資料：存檔不自動完成，按「確認完成」才完成（使用者 2026-11-14 T-172 A′）。
        order = self.make_order()
        order.allocate(self.vehicle)
        self.client.force_login(self.user)
        for index, document_type in enumerate((
            RegistrationDocument.DocumentType.NEW_LICENSE,
            RegistrationDocument.DocumentType.REGISTRATION_APPLICATION,
            RegistrationDocument.DocumentType.COMPULSORY_INSURANCE,
        )):
            self.client.post(reverse("registration_document_upload", args=[order.pk]), {
                "document_type": document_type, "name": "", "file": uploaded_test_pdf(f"early-{index}.pdf"),
            })
        order.refresh_from_db()
        self.assertFalse(order.is_registration_complete, "上傳文件不會完成領牌")
        response = self.client.post(reverse("registration_save", args=[order.pk]), {
            "registration_date": "2026-07-29", "final_plate_number": "abc-1234",
        })
        self.assertRedirects(response, order_step_url(order.pk, "registration"))
        order.refresh_from_db()
        self.assertFalse(order.is_registration_complete)
        page = self.client.get(order_step_url(order.pk, "registration")).content.decode()
        self.assertIn("data-lock-confirm=\"確認領牌完成\"", page)
        self.client.post(reverse("registration_complete", args=[order.pk]))
        order.refresh_from_db()
        self.assertTrue(order.is_registration_complete)
        self.assertEqual(order.status, SalesOrder.Status.DELIVERY_PENDING)
        self.assertTrue(OrderEvent.objects.filter(order=order, event_type="registration_completed").exists())
        page = self.client.get(order_step_url(order.pk, "registration")).content.decode()
        self.assertNotIn("data-lock-confirm=\"確認領牌完成\"", order_form_text(page))

    def test_registration_can_be_completed_after_required_uploads(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        incentive_rule = legacy_incentive_rule(
            vehicle_model=self.model,
            sales_bonus=Decimal("1500"),
            promotion_subsidy=Decimal("2000"),
            installment_interest_subsidy=Decimal("800"),
            effective_from=date(2026, 7, 1),
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("registration_save", args=[order.pk]),
            {
                "registration_date": "2026-07-29",
                "final_plate_number": "abc-1234",
            },
        )
        # 存檔後按「確認完成」才完成（T-172 A′）。
        self.assertRedirects(response, order_step_url(order.pk, "registration"))
        self.client.post(reverse("registration_complete", args=[order.pk]))
        order.refresh_from_db()
        self.assertTrue(order.is_registration_complete)

        # 文件全部選填，上傳一律回到領牌步驟，不影響已完成的領牌。
        required_types = [
            RegistrationDocument.DocumentType.INVOICE,
            RegistrationDocument.DocumentType.NEW_LICENSE,
            RegistrationDocument.DocumentType.COMPULSORY_INSURANCE,
            RegistrationDocument.DocumentType.REGISTRATION_APPLICATION,
        ]
        for index, document_type in enumerate(required_types):
            response = self.client.post(
                reverse("registration_document_upload", args=[order.pk]),
                {
                    "document_type": document_type,
                    "name": "",
                    "file": uploaded_test_pdf(f"document-{index}.pdf"),
                },
            )
            self.assertRedirects(response, order_step_url(order.pk, "registration"))
        order.refresh_from_db()
        self.assertTrue(order.is_registration_complete)
        self.assertEqual(order.registration_date, date(2026, 7, 29))
        self.assertEqual(order.final_plate_number, "ABC-1234")
        self.assertEqual(order.registration_completed_by, "tester")
        self.assertEqual(order.status, SalesOrder.Status.DELIVERY_PENDING)
        profile = order.operations
        self.assertEqual(profile.vehicle_cost, Decimal("60000"))
        self.assertEqual(profile.vehicle_cost_rule, self.settlement_rule)
        self.assertIsNotNone(profile.vehicle_cost_locked_at)
        self.assertEqual(profile.incentive_rule, incentive_rule)
        self.assertEqual(profile.sales_bonus, Decimal("1500"))
        self.assertEqual(profile.promotion_subsidy, Decimal("0"))  # 促銷補助金只有網路平台訂單才自動帶入
        self.assertEqual(profile.installment_interest_subsidy, Decimal("800"))
        self.assertIsNotNone(profile.incentive_locked_at)

    def test_registration_completion_requires_matching_settlement_cost(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        self.settlement_rule.delete()
        SalesOrder.objects.filter(pk=order.pk).update(
            registration_date=date(2026, 7, 29),
            registration_county="新北市",
            final_plate_number="ABC-1234",
        )
        for document_type in [
            RegistrationDocument.DocumentType.NEW_LICENSE,
            RegistrationDocument.DocumentType.REGISTRATION_APPLICATION,
            RegistrationDocument.DocumentType.INVOICE,
            RegistrationDocument.DocumentType.COMPULSORY_INSURANCE,
        ]:
            RegistrationDocument.objects.create(
                order=order,
                document_type=document_type,
                file=SimpleUploadedFile(
                    f"{document_type}.pdf",
                    b"registration document",
                    content_type="application/pdf",
                ),
            )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("registration_complete", args=[order.pk])
        )

        self.assertRedirects(response, order_step_url(order.pk, "registration"))
        order.refresh_from_db()
        self.assertFalse(order.is_registration_complete)
        messages = [str(message) for message in response.wsgi_request._messages]
        self.assertTrue(any("車輛結算成本規則" in message for message in messages))

    def test_plate_selection_document_is_optional_even_when_choosing_plate(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        SalesOrder.objects.filter(pk=order.pk).update(
            registration_date=date(2026, 7, 29),
            registration_county="新北市",
            final_plate_number="ABC-1234",
            plate_choice=SalesOrder.PlateChoice.PREFERENCE,
        )
        order.refresh_from_db()
        for document_type in [
            RegistrationDocument.DocumentType.NEW_LICENSE,
            RegistrationDocument.DocumentType.REGISTRATION_APPLICATION,
            RegistrationDocument.DocumentType.INVOICE,
            RegistrationDocument.DocumentType.COMPULSORY_INSURANCE,
        ]:
            RegistrationDocument.objects.create(
                order=order,
                document_type=document_type,
                file=SimpleUploadedFile(
                    f"{document_type}.pdf", b"document", content_type="application/pdf"
                ),
            )

        self.assertNotIn("選號單", order.missing_registration_requirements())
        self.assertEqual(order.missing_registration_requirements(), [])

    def test_other_insurance_accepts_multiple_named_documents(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        self.client.force_login(self.user)

        for name in ("第三人責任險", "車體險"):
            response = self.client.post(
                reverse("registration_document_upload", args=[order.pk]),
                {
                    "document_type": RegistrationDocument.DocumentType.OTHER_INSURANCE,
                    "name": name,
                    "file": uploaded_test_pdf(f"{name}.pdf"),
                },
            )
            self.assertRedirects(
                response, order_step_url(order.pk, "registration")
            )

        self.assertEqual(
            order.registration_documents.filter(
                document_type=RegistrationDocument.DocumentType.OTHER_INSURANCE
            ).count(),
            2,
        )

    def test_unreadable_pdf_uploads_and_is_offered_as_download_only(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("registration_document_upload", args=[order.pk]),
            {
                "document_type": RegistrationDocument.DocumentType.PLATE_SELECTION,
                "name": "",
                "file": SimpleUploadedFile(
                    "plate.pdf", b"%PDF-1.7 damaged body", content_type="application/pdf"
                ),
            },
        )
        self.assertRedirects(response, order_step_url(order.pk, "registration"))
        document = order.registration_documents.get()
        file_url = reverse("registration_document_file", args=[document.pk])

        preview = self.client.get(file_url, {"preview": "1"})
        self.assertEqual(preview["X-Document-Preview"], "unavailable")
        self.assertContains(preview, "無法在網頁預覽")
        download = self.client.get(file_url)
        self.assertTrue(download["Content-Disposition"].startswith("attachment"))
        self.assertEqual(b"".join(download.streaming_content), b"%PDF-1.7 damaged body")

    def test_fixed_registration_document_can_be_replaced_and_downloaded(self):
        order = self.make_order()
        order.allocate(self.vehicle)
        self.client.force_login(self.user)
        upload_url = reverse("registration_document_upload", args=[order.pk])

        response = self.client.post(
            upload_url,
            {
                "document_type": RegistrationDocument.DocumentType.INVOICE,
                "name": "",
                "file": uploaded_test_pdf("first.pdf"),
            },
        )
        self.assertRedirects(response, order_step_url(order.pk, "registration"))
        first_document = order.registration_documents.get(
            document_type=RegistrationDocument.DocumentType.INVOICE
        )
        first_path = Path(first_document.file.path)
        self.assertTrue(first_path.exists())

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                upload_url,
                {
                    "document_type": RegistrationDocument.DocumentType.INVOICE,
                    "name": "",
                    "file": uploaded_test_pdf("replacement.pdf"),
                },
            )
        self.assertRedirects(response, order_step_url(order.pk, "registration"))
        self.assertFalse(first_path.exists())

        documents = order.registration_documents.filter(
            document_type=RegistrationDocument.DocumentType.INVOICE
        )
        self.assertEqual(documents.count(), 1)
        document = documents.get()
        response = self.client.get(
            reverse("registration_document_file", args=[document.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Pragma"], "no-cache")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_dealer_order_cannot_deliver_before_registration(self):
        order = self.make_order()
        self.assertFalse(order.can_deliver)

        SalesOrder.objects.filter(pk=order.pk).update(
            source_type=SalesOrder.SourceType.DEALER
        )
        order.refresh_from_db()

        self.assertFalse(order.can_deliver)

    def test_same_vehicle_cannot_allocate_twice(self):
        first = self.make_order(signed=True)
        second = self.make_order(signed=True)
        first.allocate(self.vehicle)

        with self.assertRaisesMessage(ValidationError, "目前不可配車"):
            second.allocate(self.vehicle)

    def test_gas_vehicle_requires_engine_number(self):
        vehicle = VehicleInventory(
            vehicle_model=self.model,
            color=self.color,
            frame_number="FRAME-WRONG",
            ownership_store=self.store_a,
            location_store=self.store_a,
        )

        with self.assertRaises(ValidationError) as context:
            vehicle.full_clean()

        self.assertIn("engine_number", context.exception.message_dict)

    def test_dashboard_global_searches_phone_suffix(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_list"), {"q": "5678"})

        self.assertContains(response, order.owner_name)
        self.assertContains(response, order.number)

    def test_order_list_is_searchable_and_paginated_without_silent_limit(self):
        self.client.force_login(self.user)
        searchable = self.make_order()
        orders = []
        for index in range(55):
            orders.append(
                SalesOrder(
                    number=f"SO-PAGE-{index:03d}",
                    owner_name=f"分頁客戶 {index:03d}",
                    owner_phone=f"0912{index:06d}",
                    owner_address="新北市測試區",
                    owner_id_number=f"A{index:09d}",
                    vehicle_model=self.model,
                    color=self.color,
                    vehicle_price=Decimal("79800"),
                    status=SalesOrder.Status.ALLOCATION_PENDING,
                )
            )
        SalesOrder.objects.bulk_create(orders)

        first_page = self.client.get(reverse("order_list"))
        second_page = self.client.get(reverse("order_list"), {"page": 2})
        search = self.client.get(reverse("order_list"), {"q": "5678"})

        self.assertEqual(first_page.context["page_obj"].paginator.count, 56)
        self.assertEqual(len(first_page.context["orders"]), 50)
        self.assertEqual(len(second_page.context["orders"]), 6)
        self.assertContains(first_page, "第一頁")
        self.assertContains(first_page, "最後一頁")
        self.assertContains(first_page, "輸入要前往的頁碼")
        self.assertContains(search, searchable.number)

    def test_order_list_allows_supported_page_sizes_and_preserves_filters(self):
        self.client.force_login(self.user)
        self.make_order()
        orders = [
            SalesOrder(
                number=f"SO-SIZE-{index:03d}",
                owner_name=f"每頁筆數客戶 {index:03d}",
                owner_phone=f"0913{index:06d}",
                owner_address="新北市測試區",
                owner_id_number=f"B{index:09d}",
                vehicle_model=self.model,
                color=self.color,
                vehicle_price=Decimal("79800"),
                status=SalesOrder.Status.ALLOCATION_PENDING,
            )
            for index in range(80)
        ]
        SalesOrder.objects.bulk_create(orders)

        for per_page in (25, 50, 75, 100):
            with self.subTest(per_page=per_page):
                response = self.client.get(reverse("order_list"), {"per_page": per_page})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["page_obj"].paginator.per_page, per_page)
                self.assertEqual(len(response.context["orders"]), min(per_page, 81))
                self.assertEqual(response.context["per_page"], per_page)

        second_page = self.client.get(
            reverse("order_list"),
            {
                "status": SalesOrder.Status.ALLOCATION_PENDING,
                "per_page": 25,
                "page": 2,
            },
        )
        self.assertEqual(second_page.context["page_obj"].number, 2)
        self.assertEqual(len(second_page.context["orders"]), 25)
        self.assertContains(second_page, "per_page=25")
        self.assertContains(
            second_page,
            f'name="status" value="{SalesOrder.Status.ALLOCATION_PENDING}"',
        )

        searched = self.client.get(
            reverse("order_list"),
            {"q": "每頁筆數客戶", "per_page": 75},
        )
        self.assertContains(searched, 'name="q" value="每頁筆數客戶"')
        self.assertContains(searched, 'name="per_page" value="75"')

        for invalid_value in ("abc", "24", "101"):
            with self.subTest(invalid_value=invalid_value):
                response = self.client.get(
                    reverse("order_list"), {"per_page": invalid_value}
                )
                self.assertEqual(response.context["page_obj"].paginator.per_page, 50)
                self.assertEqual(response.context["per_page"], 50)

    def test_order_list_search_normalises_case_spaces_and_hyphens(self):
        self.client.force_login(self.user)
        order = self.make_order()
        order.note = "客戶指定編號 ABC-1234"
        order.save(update_fields=["note", "updated_at"])

        variants = ("ABC-1234", "abc1234", "ABC 1234")
        for query in variants:
            with self.subTest(query=query):
                response = self.client.get(reverse("order_list"), {"q": query})
                self.assertContains(response, order.number)
                self.assertContains(response, "備註")

    def test_order_list_searches_vehicle_machine_and_model_number(self):
        self.client.force_login(self.user)
        self.model.model_number = "UQ125DA"
        self.model.save(update_fields=["model_number", "updated_at"])
        secondary_code = VehicleFactoryModelCode.objects.create(
            family=self.model.family,
            code="UQ125DB",
        )
        self.model.factory_model_codes.add(secondary_code)
        order = self.make_order()

        for query, label in (
            ("通勤 125", "車型"),
            ("UQ125DA", "型號"),
            ("UQ125DB", "原廠型號"),
        ):
            with self.subTest(query=query):
                response = self.client.get(reverse("order_list"), {"q": query})
                self.assertContains(response, order.number)
                self.assertContains(response, label)

    def test_order_list_shows_requested_operational_summary_fields(self):
        self.client.force_login(self.user)
        from sales.tests.profit_helpers import unlock_profit
        unlock_profit(self, self.user)
        family = VehicleModelFamily.objects.create(
            brand=self.model.brand,
            name="通勤機種",
        )
        VehicleModel.objects.filter(pk=self.model.pk).update(family=family)
        self.model.refresh_from_db()
        order = self.make_order()
        order.source = self.dealer
        order.source_type = SalesOrder.SourceType.DEALER
        order.registration_date = date(2026, 8, 20)
        order.final_plate_number = "ABC-1234"
        order.note = "demomall員購"
        order.save(
            update_fields=[
                "source",
                "source_type",
                "registration_date",
                "final_plate_number",
                "note",
                "updated_at",
            ]
        )
        profile = OrderOperationsProfile.objects.get(order=order)
        profile.actual_disbursement = Decimal("79800")
        profile.vehicle_cost = Decimal("60000")
        profile.save(update_fields=["actual_disbursement", "vehicle_cost", "updated_at"])
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_list"))

        for label in ("機種", "顏色", "領牌日期", "車號", "淨利", "車行", "備註"):
            with self.subTest(label=label):
                self.assertContains(response, label)
        for value in (
            "通勤機種",
            "白",
            "2026/08/20",
            "ABC-1234",
            "$ 19,945",  # 含建單即帶入的強制險傭金 145（T-157）
            "測試車行",
            "demomall員購",
        ):
            with self.subTest(value=value):
                self.assertContains(response, value)

        self.assertEqual(len(response.context["orders"]), 1)
        listed_order = response.context["orders"][0]
        self.assertIn("operations", listed_order._state.fields_cache)
        self.assertIn("family", listed_order.vehicle_model._state.fields_cache)

    def test_mobile_core_lists_have_explicit_non_overflow_layout_rules(self):
        from pathlib import Path

        # T-242：撥款對帳表的樣式搬到 reconciliation.css（只搬不改內容），兩支一起讀。
        css = Path("static/css/app.css").read_text(encoding="utf-8") + Path("static/css/reconciliation.css").read_text(encoding="utf-8")
        order_list = Path("templates/sales/order_list.html").read_text(encoding="utf-8")
        reconciliation = Path("templates/sales/reconciliation_list.html").read_text(
            encoding="utf-8"
        )

        self.assertIn("order-filter-bar", order_list)
        self.assertIn("show_order_details=True", order_list)
        # T-233：篩選直接顯示，860px 以下兩欄（搜尋整列，日期起訖、能源別／收款確認、狀態／搜尋鈕各一列）。
        self.assertIn(".order-filter-bar { grid-template-columns: repeat(2, minmax(0, 1fr)); }", css)
        self.assertIn(".order-facts { grid-template-columns: repeat(2, minmax(0, 1fr))", css)
        self.assertIn(".reconciliation-table input.form-control { width: 100%; min-width: 0", css)
        self.assertIn("mobile-field-label", reconciliation)

    def test_mobile_more_menu_contains_help_and_logout(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("dashboard"))

        self.assertContains(response, "mobile-logout-form")
        self.assertContains(response, "使用說明")

    def test_dashboard_shows_clickable_in_progress_metric_and_empty_section(self):
        self.client.force_login(self.user)

        empty_response = self.client.get(reverse("operations_report"))
        self.assertContains(empty_response, "全部進行中")
        self.assertContains(empty_response, "?tab=open")

        order = self.make_order()
        order.status = SalesOrder.Status.ALLOCATED
        order.save(update_fields=["status"])

        response = self.client.get(reverse("operations_report"))
        stages = {stage["key"]: stage["count"] for stage in response.context["cockpit"]["flow"]["stages"]}
        self.assertEqual(stages["allocated"], 1)
        self.assertNotContains(response, order.number)

        filtered = self.client.get(reverse("order_list"), {"status": "in_progress"})
        self.assertContains(filtered, order.number)

    def test_dynamic_accessory_and_fee_rows_can_be_deleted(self):
        order = self.make_order()
        accessory = AccessoryLine.objects.create(
            order=order,
            name="手機架",
            quantity=1,
            line_type=AccessoryLine.LineType.PURCHASE,
            amount=Decimal("850"),
        )
        fee = OtherFeeLine.objects.create(
            order=order,
            name="代辦費",
            amount=Decimal("300"),
        )

        accessory_formset = AccessoryFormSet(
            {
                "accessories-TOTAL_FORMS": "1",
                "accessories-INITIAL_FORMS": "1",
                "accessories-MIN_NUM_FORMS": "0",
                "accessories-MAX_NUM_FORMS": "1000",
                "accessories-0-id": str(accessory.pk),
                "accessories-0-DELETE": "on",
            },
            instance=order,
        )
        fee_formset = OtherFeeFormSet(
            {
                "other_fees-TOTAL_FORMS": "1",
                "other_fees-INITIAL_FORMS": "1",
                "other_fees-MIN_NUM_FORMS": "0",
                "other_fees-MAX_NUM_FORMS": "1000",
                "other_fees-0-id": str(fee.pk),
                "other_fees-0-DELETE": "on",
            },
            instance=order,
            prefix="other_fees",
        )

        self.assertTrue(accessory_formset.is_valid(), accessory_formset.errors)
        self.assertTrue(fee_formset.is_valid(), fee_formset.errors)
        accessory_formset.save()
        fee_formset.save()
        self.assertFalse(order.accessories.exists())
        self.assertFalse(order.other_fees.exists())

    def test_server_error_page_explains_what_user_can_do(self):
        from sales.views import server_error

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        response = server_error(request)

        self.assertEqual(response.status_code, 500)
        # T-472（PM 2026-12-08 Q3）：500 是程式錯誤，標題改說系統出錯、重送也不會好。
        self.assertIn("系統出錯，這個動作沒有完成", response.content.decode())

    def test_contract_print_returns_two_page_dynamic_pdf(self):
        order = self.make_order()
        self.model.model_number = "INTERNAL-125"
        self.model.model_year = 2026
        self.model.vehicle_type = "abs_double_disc"
        self.model.save()
        self.client.force_login(self.user)

        response = self.client.get(reverse("contract_print", args=[order.pk]))
        # T-514（經 PM 同意）：未簽署的列印改回 reportlab 空白 PDF（inline、兩聯各一頁）；簽署後列印的存檔檢查在最後面。
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("inline;", response["Content-Disposition"])
        pages = print_pages(self.client, response)
        self.assertEqual(len(pages), 2)
        self.assertIn("店家留存聯", pages[0])
        self.assertIn("客戶留存聯", pages[1])
        extracted = "\n".join(pages)
        self.assertIn(order.number, extracted)
        self.assertIn(order.owner_name, extracted)
        self.assertIn("店家留存聯", extracted)
        self.assertIn("客戶留存聯", extracted)
        self.assertIn("財產登記制", extracted)
        self.assertIn("領牌後無法辦理退換貨", extracted)
        self.assertIn(
            "本人（或本公司）了解並確認本訂購單所載車型",
            extracted,
        )
        self.assertIn(
            "本人（或本公司）了解機車屬於財產登記制",
            extracted,
        )
        self.assertIn("總價", extracted)
        # T-514：尾款正數加註「（應收）」（使用者 2026-12-09）；除此之外仍不印「應收」字樣。
        self.assertIn("（應收）", extracted)
        self.assertNotIn("應收", extracted.replace("（應收）", ""))
        self.assertNotIn("分期總額", extracted)
        self.assertNotIn("收款說明", extracted)
        self.assertNotIn("領牌＋強制險，依單據收款", extracted)
        self.assertIn("測試廠牌 通勤 125／白", extracted)
        # T-467：預設是新版「價款明細」；舊版（明細表，類別欄有「稅金」）用 ?contract_version=table 印。
        self.assertIn("價款明細", extracted)
        self.assertNotIn("稅金", extracted)
        legacy = self.client.get(reverse("contract_print", args=[order.pk]), {"contract_version": "table"})
        legacy_text = "\n".join(print_pages(self.client, legacy))
        self.assertEqual(len(print_pages(self.client,
            self.client.get(reverse("contract_print", args=[order.pk]), {"contract_version": "table"}))), 2)
        self.assertIn("總價", legacy_text)
        self.assertNotIn("應收", legacy_text)
        self.assertNotIn("領牌＋強制險，依單據收款", legacy_text)
        self.assertIn("稅金", legacy_text)
        self.assertIn("測試廠牌 通勤 125／白", legacy_text)

        # 簽署後列印訂購單兩聯：印的是存檔 PDF（inline 開啟、兩頁）。
        signed_document(self.client, order)
        signed = self.client.get(reverse("order_documents_print", args=[order.pk]),
                                 {"part": ["contract_store", "contract_customer"]})
        self.assertEqual(signed.status_code, 200)
        self.assertEqual(signed["Content-Type"], "application/pdf")
        self.assertIn("inline;", signed["Content-Disposition"])
        self.assertEqual(len(PdfReader(BytesIO(b"".join(signed.streaming_content))).pages), 2)

    def test_installment_contract_keeps_installment_total(self):
        order = self.make_order()
        order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        order.installment_amount = Decimal("75000")
        order.installment_company = "和潤"
        order.installment_periods = 24
        order.installment_opening_fee = Decimal("2500")
        order.installment_monthly = Decimal("3125")
        order.plate_selection_fee = Decimal("300")
        AccessoryLine.objects.create(
            order=order,
            name="手機架",
            quantity=1,
            amount=Decimal("850"),
        )
        OtherFeeLine.objects.create(order=order, name="代辦費", amount=Decimal("500"))
        order.actual_balance = order.calculate_balance()
        order.save()
        self.client.force_login(self.user)

        response = self.client.get(reverse("contract_print", args=[order.pk]))
        # T-489（經 PM 同意）：未簽署的列印改成網頁，文字從列印網頁取。
        extracted = "\n".join(print_pages(self.client, response))

        # T-467 新版（預設）：車價分期列名「車價分期（由分期公司付）」；費用順序同交車頁「應收怎麼算」（開辦費在其他費用前）。
        self.assertIn("車價分期（由分期公司付）", extracted)
        self.assertNotIn("分期還款總額", extracted)
        self.assertIn("分期外應收", extracted)
        self.assertNotIn("收款說明", extracted)
        self.assertNotIn("領牌＋強制險，依單據收款", extracted)
        self.assertIn("選號費", extracted)
        self.assertNotIn("須以現金或匯款支付", extracted)
        self.assertLess(extracted.index("手機架"), extracted.index("分期開辦費"))
        self.assertLess(extracted.index("分期開辦費"), extracted.index("代辦費"))
        response = self.client.get(reverse("contract_print", args=[order.pk]), {"contract_version": "table"})
        extracted = "\n".join(print_pages(self.client, response))
        self.assertIn("車價分期金額", extracted)
        self.assertNotIn("分期還款總額", extracted)
        self.assertIn("分期外應收", extracted)
        self.assertNotIn("收款說明", extracted)
        self.assertNotIn("領牌＋強制險，依單據收款", extracted)
        self.assertIn("選號費", extracted)
        self.assertNotIn("須以現金或匯款支付", extracted)
        self.assertLess(extracted.index("手機架"), extracted.index("分期開辦費"))
        self.assertLess(extracted.index("代辦費"), extracted.index("分期開辦費"))

    def test_privacy_consent_uses_latest_order_name_date_and_plate(self):
        order = self.make_order()
        order.owner_name = "王小明"
        order.order_date = date(2026, 7, 29)
        order.final_plate_number = "ABC-1234"
        order.save()
        self.client.force_login(self.user)

        response = self.client.get(reverse("privacy_consent_print", args=[order.pk]))
        # T-489（經 PM 同意）：未簽署的列印改成網頁，姓名、日期、車牌從列印網頁取。
        pages = print_pages(self.client, response)
        extracted = "\n".join(pages)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(pages), 1)
        self.assertIn("王小明", extracted)
        self.assertIn("ABC-1234", extracted)
        self.assertIn("中華民國 115 年 07 月 29 日", extracted)
        self.assertIn("馭盛國際有限公司", extracted)

        order.owner_name = "陳美玲"
        order.order_date = date(2026, 8, 1)
        order.save()
        updated_response = self.client.get(
            reverse("privacy_consent_print", args=[order.pk])
        )
        updated_text = "\n".join(print_pages(self.client, updated_response))
        self.assertIn("陳美玲", updated_text)
        self.assertIn("中華民國 115 年 08 月 01 日", updated_text)
        self.assertNotIn("王小明", updated_text)

    def test_combined_signing_documents_have_three_pages(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_documents_print", args=[order.pk]))
        # T-514（經 PM 同意）：未簽署的合併列印改回一份 PDF：店家聯、客戶聯、個資同意書三頁依序。
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        pages = print_pages(self.client, response)
        self.assertEqual(len(pages), 3)
        self.assertIn("店家留存聯", pages[0])
        self.assertIn("客戶留存聯", pages[1])
        self.assertIn("個 人 資 料 使 用 同 意 書", pages[2])

        detail = self.client.get(
            reverse("order_detail", args=[order.pk]),
            {"created": "1"},
        )
        self.assertContains(detail, "在行動裝置上簽名")
        self.assertContains(detail, "印出紙本給客人簽")
        self.assertContains(detail, "列印與簽署文件")
        self.assertContains(detail, "列印空白合約")
        self.assertContains(detail, "列印空白同意書")
        self.assertContains(detail, "簽署文件留存")
        self.assertContains(detail, "個資同意書附件")
        self.assertContains(detail, reverse("privacy_consent_upload", args=[order.pk]))

    def test_identity_document_print_adds_selected_watermark_and_audit_event(self):
        order = self.make_order()
        order.id_front = uploaded_test_jpeg("front.jpg")
        order.id_back = uploaded_test_jpeg("back.jpg")
        order.save(update_fields=["id_front", "id_back", "updated_at"])
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("identity_documents_print", args=[order.pk]),
            {
                "purpose": "registration",
                "sides": ["id_front", "id_front", "id_back", "id_back"],
            },
        )
        content = b"".join(response.streaming_content)
        reader = PdfReader(BytesIO(content))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(reader.pages), 1)
        self.assertAlmostEqual(float(reader.pages[0].mediabox.width), 595.276, places=2)
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertTrue(
            OrderEvent.objects.filter(
                order=order,
                event_type="identity_document_printed",
                description__contains="限領牌使用",
                actor_name=self.user.username,
            ).exists()
        )

        # 使用者 2026-10-21：訂單頁不再顯示浮水印證件入口；列印服務本身照舊可用。
        detail = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertNotIn("列印／下載浮水印證件", order_form_text(detail))

    def test_privacy_consent_can_be_uploaded_separately(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("privacy_consent_upload", args=[order.pk]),
            {
                "privacy_consent": uploaded_test_pdf("privacy.pdf")
            },
        )

        signed_documents_url = (
            f"{reverse('order_detail', args=[order.pk])}?tab=documents#signed-documents"
        )
        self.assertRedirects(response, signed_documents_url)
        order.refresh_from_db()
        self.assertTrue(order.has_privacy_consent)
        self.assertIsNotNone(order.privacy_consent_uploaded_at)
        self.assertTrue(
            order.events.filter(description__contains="個資同意書").exists()
        )

        first_path = Path(order.privacy_consent.path)
        self.assertTrue(first_path.exists())
        with self.captureOnCommitCallbacks(execute=True):
            replacement = self.client.post(
                reverse("privacy_consent_upload", args=[order.pk]),
                {"privacy_consent": uploaded_test_pdf("privacy-replacement.pdf")},
            )
        self.assertRedirects(replacement, signed_documents_url)
        self.assertFalse(first_path.exists())

    def test_signed_contract_upload_returns_to_order_attachment_section(self):
        order = self.make_order()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("contract_upload", args=[order.pk]),
            {"signed_contract": uploaded_test_pdf("signed-contract.pdf")},
        )

        signed_documents_url = (
            f"{reverse('order_detail', args=[order.pk])}?tab=documents#signed-documents"
        )
        self.assertRedirects(response, signed_documents_url)
        order.refresh_from_db()
        self.assertTrue(order.has_signed_contract)
        self.assertIsNotNone(order.signed_contract_uploaded_at)
        self.assertTrue(
            order.events.filter(description__contains="訂購合約附件").exists()
        )

    def test_signed_document_uploads_support_progress_json_response(self):
        order = self.make_order()
        self.client.force_login(self.user)
        signed_documents_url = (
            f"{reverse('order_detail', args=[order.pk])}?tab=documents#signed-documents"
        )

        response = self.client.post(
            reverse("contract_upload", args=[order.pk]),
            {"signed_contract": uploaded_test_pdf("signed-contract.pdf")},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "ok": True,
                "message": "訂購合約附件已上傳。",
                "redirect_url": signed_documents_url,
            },
        )

        invalid = self.client.post(
            reverse("privacy_consent_upload", args=[order.pk]),
            {},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertFalse(invalid.json()["ok"])
        self.assertEqual(invalid.json()["redirect_url"], signed_documents_url)

    def test_completed_order_can_still_upload_signed_documents(self):
        order = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(
            status=SalesOrder.Status.COMPLETED,
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("privacy_consent_upload", args=[order.pk]),
            {"privacy_consent": uploaded_test_pdf("completed-privacy.pdf")},
        )

        self.assertRedirects(
            response,
            f"{reverse('order_detail', args=[order.pk])}"
            "?tab=documents#signed-documents",
        )
        order.refresh_from_db()
        self.assertTrue(order.has_privacy_consent)

    def test_mobile_order_and_inventory_pages_render(self):
        self.client.force_login(self.user)

        order_response = self.client.get(reverse("order_create"))
        inventory_response = self.client.get(reverse("inventory_create"))

        self.assertEqual(order_response.status_code, 200)
        order_text = order_form_text(order_response)
        self.assertIn("訂單精靈", order_text)
        self.assertIn("車款與車價", order_text)
        self.assertNotIn("手機下單", order_text)
        self.assertIn("editing-presence", order_text)
        self.assertIn("refreshDraftPresence", order_text)
        self.assertIn("自動辨識姓名", order_text)
        self.assertIn("移除正面照片", order_text)
        self.assertIn("移除反面照片", order_text)
        self.assertIn("ocrRequestVersion", order_text)
        self.assertIn("identity-compare", order_text)
        self.assertIn("form-validation-summary", order_text)
        self.assertIn("requestPhotoVersion", order_text)
        # 油車沒有領牌日時依訂單日預估牌險（使用者 2026-10-19）。
        self.assertIn("依訂單日預估，領牌時重算", order_text)
        self.assertIn('name="registration_date"', order_text)
        self.assertNotIn('<input type="date" name="registration_date"', order_text)
        order_form_template = (
            # 1.86.26：牌險試算欄位拆到 _registration_fee_details.html，建單與訂單頁共用。
            __import__("pathlib").Path("templates/sales/_registration_fee_details.html").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn(
            "{{ form.registration_date.as_hidden }}",
            order_form_template,
        )
        self.assertIn("showSavedPhoto", order_text)
        self.assertIn("正在辨識證件資料", order_text)
        self.assertIn("可上傳身分證正反面（選填）", order_text)
        self.assertIn("法人不使用證件自動辨識，請自行填寫公司名稱、統一編號、公司地址與聯絡資料。", order_text)
        self.assertIn('showConditional("corporate", ownerType.value === "corporate")', order_text)
        self.assertIn("沒有證件也可以直接填寫", order_text)
        self.assertIn("data-ocr-confirmation-fields", order_text)
        self.assertIn("is-floating-processing", order_text)
        self.assertNotIn("data-ocr-photo-progress", order_text)
        self.assertIn('role="status"', order_text)
        self.assertIn('setOcrState("processing")', order_text)
        self.assertIn("applyOcrResult();", order_text)
        self.assertIn('setOcrState("manual"', order_text)
        self.assertIn('aria-current="step"', order_text)
        self.assertIn("updateActiveSection", order_text)
        self.assertNotIn("data-save-draft", order_text)
        self.assertNotIn(">暫存</button>", order_text)
        content = order_text
        self.assertEqual(content.count('id="id_owner_name"'), 1)
        self.assertEqual(content.count('id="id_owner_id_number"'), 1)
        self.assertEqual(content.count('id="id_owner_birth_date"'), 1)
        self.assertEqual(content.count('id="id_owner_address"'), 1)
        self.assertGreater(
            content.index('id="add-accessory"'),
            content.index('id="accessory-forms"'),
        )
        self.assertGreater(
            content.index('id="add-other-fee"'),
            content.index('id="other-fee-forms"'),
        )
        self.assertIn('class="accessory-row dynamic-row', order_text)
        self.assertIn("或從手機相簿選擇", order_text)
        self.assertIn("＋ 新增費用", order_text)
        self.assertIn("data-remove-row", order_text)
        self.assertIn("刪除此筆配件", order_text)
        self.assertIn("刪除此筆費用", order_text)
        self.assertIn("現金", order_text)
        self.assertIn("分期", order_text)
        self.assertIn("刷卡", order_text)
        self.assertIn("分期公司", order_text)
        self.assertIn("分期期數", order_text)
        self.assertIn("分期開辦費", order_text)
        self.assertIn("每期金額", order_text)
        self.assertIn("送達地點／託運目的地", order_text)
        self.assertTrue(order_response.context["form"]["plate_choice"].field.required)
        # 開單必填只留後續流程用得到的欄位（2026-10-14）：交車方式、電話、地址與證件照片改選填。
        form = order_response.context["form"]
        for name in ("delivery_method", "owner_phone", "owner_address", "id_front", "id_back", "id_verified"):
            self.assertFalse(form[name].field.required, name)
        self.assertFalse(form["owner_id_number"].field.required)  # 證號選填（2026-11-13 T-156）
        self.assertNotIn(
            "old_vehicle_valuation", order_response.context["form"].fields
        )
        self.assertIn(
            "old_owner_different", order_response.context["form"].fields
        )
        self.assertNotIn("old_vehicle_tax", order_response.context["form"].fields)
        self.assertNotIn("分期申請金額", order_text)
        self.assertNotIn("分期申請日期", order_text)
        self.assertNotIn("核准／拒絕日期", order_text)
        self.assertLess(content.index("分期資料"), content.index("其他費用"))
        # 分期資料緊接在付款方式與車價之後，排在牌險費前（2026-10-16；1.86.26 建單只剩「牌險費」一格）。
        self.assertLess(content.index("分期資料"), content.index('id="id_plate_insurance_fee"'))
        self.assertNotIn("領牌規費與強制險", content)
        self.assertNotIn("折扣／抵扣", order_text)
        # 新單訂金日期不預填今天（T-130，使用者 2026-11-07）。
        self.assertIsNone(order_response.context["form"]["deposit_date"].value())
        for field_name in (
            "vehicle_price",
            "plate_insurance_fee",
            "deposit_amount",
            "installment_periods",
            "installment_opening_fee",
            "installment_monthly",
        ):
            self.assertIsNone(order_response.context["form"][field_name].value())
        self.assertIsNone(
            order_response.context["formset"].forms[0]["amount"].value()
        )
        self.assertEqual(
            order_response.context["formset"].forms[0]["quantity"].value(), 1
        )
        self.assertNotRegex(content, r'<input[^>]*name="deposit_date"[^>]*value="', "訂金日期不預填（T-130）")
        self.assertLess(content.index("id_id_front"), content.index("id_owner_name"))
        self.assertNotIn('capture="environment"', content)
        self.assertIn('type="date"', order_text)
        self.assertEqual(inventory_response.status_code, 200)
        self.assertContains(inventory_response, "新增進車")

    def test_delivery_destination_is_optional_when_creating_order(self):
        # 使用者 2026-10-20：客人可能還沒決定送到哪裡，送至指定地點或託運都不必先填目的地。
        direct_delivery_form = SalesOrderForm(
            data={"delivery_method": SalesOrder.DeliveryMethod.DIRECT_DELIVERY}
        )
        direct_delivery_form.is_valid()
        self.assertNotIn("delivery_destination", direct_delivery_form.errors)
        self.assertFalse(direct_delivery_form.fields["delivery_destination"].required)

        carrier_form = SalesOrderForm(
            data={"delivery_method": SalesOrder.DeliveryMethod.CARRIER}
        )
        carrier_form.is_valid()
        self.assertNotIn("delivery_destination", carrier_form.errors)

        pickup_form = SalesOrderForm(
            data={"delivery_method": SalesOrder.DeliveryMethod.STORE_PICKUP}
        )
        pickup_form.is_valid()
        self.assertNotIn("delivery_destination", pickup_form.errors)

    def test_accessory_fields_are_required_only_after_product_is_selected(self):
        empty_form = AccessoryLineForm(
            data={
                "accessory_product": "",
                "quantity": "",
                "line_type": "",
                "amount": "",
                "labor_fee": "",
            }
        )
        self.assertTrue(empty_form.is_valid())
        self.assertFalse(empty_form.fields["accessory_product"].required)
        self.assertFalse(empty_form.fields["quantity"].required)
        self.assertFalse(empty_form.fields["line_type"].required)
        self.assertFalse(empty_form.fields["amount"].required)

        product = AccessoryProduct.objects.create(
            name="後箱",
            sale_price=Decimal("1200"),
            labor_fee=Decimal("300"),
        )
        selected_form = AccessoryLineForm(
            data={
                "accessory_product": product.pk,
                "quantity": "",
                "line_type": "",
                "amount": "99999",
                "labor_fee": "99999",
            }
        )
        self.assertFalse(selected_form.is_valid())
        # 數量空白視為 1（2026-10-14），只有類型必填。
        self.assertNotIn("quantity", selected_form.errors)
        self.assertIn("line_type", selected_form.errors)
        self.assertNotIn("amount", selected_form.errors)

    def test_accessory_master_prices_are_snapshotted_and_cannot_be_overridden(self):
        product = AccessoryProduct.objects.create(
            name="行車記錄器",
            sale_price=Decimal("6500"),
            labor_fee=Decimal("800"),
        )
        form = AccessoryLineForm(
            data={
                "accessory_product": product.pk,
                "quantity": "2",
                "line_type": AccessoryLine.LineType.PURCHASE,
                "amount": "1",
                "labor_fee": "2",
                "note": "測試",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        line = form.save(commit=False)
        self.assertEqual(line.name, "行車記錄器")
        self.assertEqual(line.amount, Decimal("6500"))
        self.assertEqual(line.labor_fee, Decimal("800"))
        self.assertEqual(line.line_total, Decimal("14600"))

        product.sale_price = Decimal("7000")
        product.labor_fee = Decimal("900")
        product.save()
        self.assertEqual(line.amount, Decimal("6500"))
        self.assertEqual(line.labor_fee, Decimal("800"))

    def test_accessory_maintenance_pages_are_available(self):
        self.client.force_login(self.user)
        product = AccessoryProduct.objects.create(
            name="手機架",
            sale_price=Decimal("850"),
            labor_fee=Decimal("200"),
        )

        listing = self.client.get(reverse("accessory_product_list"))
        editing = self.client.get(reverse("accessory_product_edit", args=[product.pk]))

        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "手機架")
        self.assertContains(listing, "售價")
        self.assertContains(listing, "工資")
        self.assertEqual(editing.status_code, 200)
        self.assertContains(editing, "參考成本不會顯示在客戶訂單")

    def test_other_fee_is_optional_but_partial_row_requires_both_fields(self):
        empty_form = OtherFeeLineForm(data={"name": "", "amount": ""})
        self.assertTrue(empty_form.is_valid())

        missing_name = OtherFeeLineForm(data={"name": "", "amount": "300"})
        self.assertFalse(missing_name.is_valid())
        self.assertIn("name", missing_name.errors)

        missing_amount = OtherFeeLineForm(data={"name": "代辦費", "amount": ""})
        self.assertFalse(missing_amount.is_valid())
        self.assertIn("amount", missing_amount.errors)

    def test_cash_payment_does_not_require_hidden_installment_fields(self):
        form = SalesOrderForm()
        for field_name in (
            "installment_company",
            "installment_periods",
            "installment_opening_fee",
            "installment_monthly",
        ):
            self.assertFalse(form.fields[field_name].required)

    def test_app_version_endpoint_is_not_cached(self):
        response = self.client.get(reverse("app_version"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["version"]), 12)
        self.assertIn("no-store", response["Cache-Control"])

    def test_authenticated_page_contains_update_controls(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("dashboard"))

        self.assertContains(response, "檢查系統更新")
        self.assertContains(response, "檢查更新")
        self.assertContains(response, 'class="update-check-icon"')
        # T-405 9-2：版面稽核只在 ?ui_audit=1 時載入，一般頁面不載。
        self.assertNotContains(response, "js/layout-audit")
        self.assertContains(response, "app-update-banner")
        self.assertContains(response, 'data-state="update"')
        self.assertContains(response, 'id="app-update-icon"')
        self.assertContains(response, "js/app-update")

    def test_layout_audit_script_loads_only_with_ui_audit_query(self):
        self.client.force_login(self.user)

        audited = self.client.get(reverse("dashboard"), {"ui_audit": "1"})
        other_value = self.client.get(reverse("dashboard"), {"ui_audit": "0"})

        self.assertContains(audited, "js/layout-audit")
        self.assertNotContains(other_value, "js/layout-audit")

    def test_update_banner_has_distinct_success_update_and_error_states(self):
        css = Path("static/css/app.css").read_text(encoding="utf-8")
        script = Path("static/js/app-update.js").read_text(encoding="utf-8")

        self.assertIn('.app-update-banner[data-state="success"]', css)
        self.assertIn('.app-update-banner[data-state="error"]', css)
        self.assertIn('const icons = {success: "✓", update: "↻", error: "!"}', script)
        self.assertIn('setBannerState("update")', script)
        self.assertIn('"目前已是最新版本。", "success"', script)
        self.assertIn('"暫時無法檢查更新，請稍後再試。", "error"', script)

    def test_allocation_summary_uses_responsive_overview_spacing(self):
        # T-478 第 4 批：配車摘要樣式搬到 order-detail.css（只搬不改內容），和 app.css 一起讀。
        css = "".join(
            __import__("pathlib").Path("static/css", name).read_text(encoding="utf-8")
            for name in ("app.css", "order-detail.css")
        )

        self.assertIn(
            ".allocation-overview {",
            css,
        )
        self.assertIn(
            "grid-template-columns: minmax(250px, .9fr) minmax(360px, 1.5fr) minmax(190px, .65fr);",
            css,
        )
        self.assertIn(
            ".allocation-overview__vehicle {",
            css,
        )

    def test_document_sections_use_consistent_nested_headings(self):
        template = Path("templates/sales/order_detail.html").read_text(
            encoding="utf-8"
        )
        # T-478 第 5 批：補助與領牌區的樣式搬到 order-detail.css（只搬不改內容），和 app.css 一起讀。
        css = "".join(
            Path("static/css", name).read_text(encoding="utf-8")
            for name in ("app.css", "order-detail.css")
        )

        # 其他補助文件（2026-10-22 T-83）、其他保險單（T-100）與其他領牌相關資料（T-101）都改成上傳區直接在標題下，
        # 不再用 content-section-heading。
        self.assertEqual(template.count("content-section-heading"), 2)
        self.assertIn(".content-section-heading {", css)
        self.assertIn(
            ".content-section-heading + .registration-document-list {",
            css,
        )
        self.assertIn(
            ".content-section-heading + .other-subsidy-documents__empty {",
            css,
        )

    def test_messages_have_timed_dismiss_and_manual_close(self):
        from pathlib import Path

        order = self.make_order()
        self.client.force_login(self.user)
        self.client.post(reverse("allocate_vehicle", args=[order.pk]), {})

        response = self.client.get(reverse("order_detail", args=[order.pk]))

        self.assertContains(response, "data-message-toast")
        self.assertContains(response, "data-message-close")
        self.assertContains(response, "js/message-toasts")
        script = Path("static/js/message-toasts.js").read_text(encoding="utf-8")
        self.assertIn("success: 4000", script)
        self.assertIn("info: 5000", script)
        self.assertIn("warning: 8000", script)
        self.assertIn('toast.classList.contains("error") ? null', script)
        self.assertIn('toast.addEventListener("mouseenter", pause)', script)
        self.assertIn('toast.addEventListener("touchstart", pause', script)


class OrderOperationsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="operations-user", password="test-pass-123"
        )
        self.store = Store.objects.create(name="總店", code="HQ")
        self.model = VehicleModel.objects.create(
            brand="測試廠牌",
            name="營運 125",
            energy_type=VehicleModel.EnergyType.GAS,
        )
        self.color = VehicleColor.objects.create(
            vehicle_model=self.model,
            name="黑",
        )
        self.order = SalesOrder.objects.create(
            owner_name="營運測試",
            owner_phone="0911222333",
            owner_address="新北市測試區",
            owner_id_number="A123456789",
            vehicle_model=self.model,
            color=self.color,
            vehicle_price=Decimal("80000"),
            deposit_amount=Decimal("5000"),
            actual_balance=Decimal("75000"),
            id_verified=True,
            status=SalesOrder.Status.ALLOCATION_PENDING,
        )
        from sales.services.print_company import initialize_company
        initialize_company(self.order, self.user)
        self.order.save(update_fields=["print_company", "print_company_snapshot"])
        self.client.force_login(self.user)

    def test_financial_totals_include_all_income_and_expense_fields(self):
        profile = self.order.operations
        profile.actual_disbursement = Decimal("80000")
        profile.vehicle_cost = Decimal("60000")
        profile.registration_tax_expense = Decimal("1000")
        profile.installment_interest_subsidy = Decimal("2000")
        profile.agency_fee_income = Decimal("500")
        profile.sales_bonus = Decimal("1500")
        profile.save()
        PaymentRecord.objects.create(
            order=self.order,
            item_name="訂金",
            received_amount=Decimal("5000"),
            confirmed=True,
        )
        PaymentRecord.objects.create(
            order=self.order,
            item_name="尾款",
            received_amount=Decimal("75000"),
            confirmed=False,
        )

        self.assertEqual(profile.total_income, Decimal("500"))
        self.assertEqual(profile.total_expense, Decimal("1000"))
        # 含建單即帶入的強制險傭金 145（T-157）。
        self.assertEqual(profile.net_profit, Decimal("23145"))
        self.assertEqual(profile.total_received, Decimal("5000"))

    def test_prefetched_payment_totals_do_not_issue_per_order_queries(self):
        PaymentRecord.objects.create(
            order=self.order,
            item_name="已確認收款",
            received_amount=Decimal("12000"),
            confirmed=True,
        )
        PaymentRecord.objects.create(
            order=self.order,
            item_name="待確認收款",
            received_amount=Decimal("3000"),
            confirmed=False,
        )
        profile = OrderOperationsProfile.objects.select_related("order").prefetch_related(
            "order__payment_records"
        ).get(order=self.order)

        with self.assertNumQueries(0):
            total = profile.total_received

        self.assertEqual(total, Decimal("12000"))

    def test_internal_discount_with_decide_access_applies_immediately(self):
        # 有核定權限者送出即生效（2026-10-14），不再留下沒有畫面可核准、會擋交車的待確認申請。
        request_response = self.client.post(
            reverse("order_discount_request", args=[self.order.pk]),
            {"amount": "500"},
        )
        self.order.refresh_from_db()

        self.assertRedirects(request_response, reverse("order_operations", args=[self.order.pk]))
        self.assertEqual(self.order.discount_status, SalesOrder.DiscountStatus.APPROVED)
        self.assertEqual(self.order.approved_discount_amount, Decimal("500"))
        self.assertEqual(self.order.calculated_balance, Decimal("74500"))
        self.assertEqual(self.order.actual_balance, Decimal("74500"))
        self.assertNotIn("折扣申請尚待確認，確認或退回後才能交車。", self.order.delivery_blockers())
        self.assertTrue(OrderEvent.objects.filter(order=self.order, event_type="discount_decided").exists())
        contract = self.client.get(reverse("contract_print", args=[self.order.pk]))
        # T-489（經 PM 同意）：未簽署的列印改成網頁，訂購單內容從列印網頁取。
        text = "".join(print_pages(self.client, contract))
        # 不再填折扣原因（2026-10-21 T-39），項目欄印「已核准優惠」。
        self.assertIn("已核准優惠", text)

    def test_contract_discount_reason_wraps_and_grows_row(self):
        # 折扣原因太長時自動換行並撐高該列，不超出格子（2026-10-15）。
        from reportlab.lib.units import mm
        from sales.services.order_contract_pdf import fitted_row_height, p, wrap_style
        widths = [18 * mm, 96 * mm, 14 * mm, 29 * mm, 29 * mm]
        short = [p("其他"), p("最終成交抹零", wrap_style), p("1"), p("-500"), p("-500")]
        long = [p("其他"), p("客戶為老顧客並同時購買兩台車，經店長同意給予總價折讓，另補貼部分配件費用與領牌規費差額" * 3, wrap_style), p("1"), p("-500"), p("-500")]
        self.assertEqual(fitted_row_height(short, widths), 7 * mm)
        self.assertGreater(fitted_row_height(long, widths), 14 * mm)
        _, line_height = p("最終成交抹零", wrap_style).wrap(widths[1] - 8, 1000)
        _, wrapped_height = long[1].wrap(widths[1] - 8, 1000)
        self.assertGreater(wrapped_height, line_height * 2)

    def test_financial_totals_include_split_expenses_and_scrap_income(self):
        profile = self.order.operations
        profile.actual_disbursement = Decimal("80000")
        profile.vehicle_cost = Decimal("60000")
        profile.gift_expense = Decimal("100")
        profile.shipping_expense = Decimal("200")
        profile.card_fee_expense = Decimal("50")
        profile.scrap_agency_income = Decimal("300")
        profile.scrap_vehicle_income = Decimal("400")
        profile.sales_bonus = Decimal("1500")
        profile.installment_interest_subsidy = Decimal("2000")
        profile.save()

        self.assertEqual(profile.total_expense, Decimal("350"))
        self.assertEqual(profile.total_income, Decimal("700"))
        # 含建單即帶入的強制險傭金 145（T-157）。
        self.assertEqual(profile.net_profit, Decimal("23995"))

    def test_card_payment_details_require_card_payment_method(self):
        form = PaymentRecordForm(
            data={
                "item_name": "刷卡尾款",
                "expected_amount": "30000",
                "received_amount": "31500",
                "card_principal": "30000",
                "card_fee_charged": "1500",
                "bank_card_fee": "900",
                "payment_method": "現金",
            }
        )

        self.assertFalse(form.is_valid())
        self.assertIn("付款方式必須選擇", form.errors["payment_method"][0])

    def test_card_payment_fee_difference_is_explicit(self):
        payment = PaymentRecord(
            order=self.order,
            item_name="刷卡尾款",
            payment_method="刷卡",
            card_principal=Decimal("30000"),
            card_fee_charged=Decimal("1500"),
            bank_card_fee=Decimal("900"),
        )

        self.assertEqual(payment.card_fee_difference, Decimal("600"))

    def test_registration_financial_pairs_sync_until_manually_adjusted(self):
        self.order.registration_plate_fee = Decimal("300")
        self.order.registration_license_fee = Decimal("150")
        self.order.registration_inspection_fee = Decimal("200")
        self.order.road_maintenance_fee = Decimal("188")
        self.order.license_tax_fee = Decimal("0")
        self.order.compulsory_insurance_fee = Decimal("658")
        self.order.plate_selection_fee = Decimal("300")
        self.order.plate_insurance_fee = Decimal("1796")
        self.order.balance_adjustment_reason = "測試保留既有尾款"
        self.order.save()

        profile = self.order.operations
        profile.refresh_from_db()
        self.assertEqual(profile.registration_tax_expense, Decimal("838"))
        self.assertEqual(profile.compulsory_insurance_expense, Decimal("658"))
        # 選號支出預設監理站 1,000，選號收入＝選號費（2026-10-15）。
        self.assertEqual(profile.plate_selection_expense, Decimal("1000"))
        self.assertEqual(profile.registration_tax_income, Decimal("838"))
        self.assertEqual(profile.compulsory_insurance_income, Decimal("658"))
        self.assertEqual(profile.plate_selection_income, Decimal("300"))

        profile.registration_tax_expense = Decimal("900")
        profile.compulsory_insurance_income = Decimal("700")
        profile.manual_financial_fields = [
            "registration_tax_expense",
            "compulsory_insurance_income",
        ]
        profile.save()

        self.order.registration_plate_fee = Decimal("400")
        self.order.compulsory_insurance_fee = Decimal("700")
        self.order.plate_selection_fee = Decimal("500")
        self.order.plate_insurance_fee = Decimal("2200")
        self.order.save()

        profile.refresh_from_db()
        self.assertEqual(profile.registration_tax_expense, Decimal("900"))
        self.assertEqual(profile.compulsory_insurance_income, Decimal("700"))
        self.assertEqual(profile.plate_selection_expense, Decimal("1000"))
        # 規費收入跟著（人工改過的）規費支出。
        self.assertEqual(profile.registration_tax_income, Decimal("900"))
        self.assertEqual(profile.plate_selection_income, Decimal("500"))

    def test_registration_financial_pairs_are_editable_and_grouped(self):
        response = self.client.get(
            reverse("order_operations", args=[self.order.pk])
        )

        self.assertEqual(response.status_code, 200)
        # 領牌相關的收入與支出分列在收入／支出兩欄的「領牌相關」分組。
        self.assertContains(response, "領牌相關", count=2)
        for field_name in (
            "registration_tax_expense",
            "compulsory_insurance_expense",
            "plate_selection_expense",
            "registration_tax_income",
            "compulsory_insurance_income",
            "plate_selection_income",
        ):
            self.assertFalse(response.context["form"].fields[field_name].disabled)
            self.assertContains(
                response,
                f'name="operations-{field_name}"',
            )

    def test_order_creation_automatically_builds_operations_and_receivables(self):
        profile = self.order.operations
        payments = {
            item.system_key: item
            for item in self.order.payment_records.exclude(system_key="")
        }

        self.assertEqual(set(payments), {"deposit", "balance"})
        self.assertEqual(payments["deposit"].expected_amount, Decimal("5000"))
        self.assertEqual(payments["deposit"].received_amount, Decimal("5000"))
        self.assertEqual(payments["balance"].expected_amount, Decimal("75000"))
        self.assertFalse(profile.payment_confirmed)
        self.assertEqual(profile.actual_disbursement, Decimal("80000"))

    def test_installment_change_rebuilds_receivables_without_duplicates(self):
        self.order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        self.order.installment_company = "和潤"
        self.order.installment_amount = Decimal("70000")
        self.order.installment_periods = 24
        self.order.installment_monthly = Decimal("3200")
        self.order.actual_balance = Decimal("75000")
        self.order.save()
        self.order.save()

        payments = {
            item.system_key: item
            for item in self.order.payment_records.exclude(system_key="")
        }
        self.assertEqual(
            set(payments),
            {"deposit", "balance", "installment_disbursement"},
        )
        self.assertEqual(
            payments["installment_disbursement"].expected_amount,
            Decimal("70000"),
        )
        self.assertEqual(payments["balance"].expected_amount, Decimal("5000"))
        self.assertEqual(
            self.order.operations.installment_info,
            "和潤／24期／每期 3200 元",
        )

    def test_data_maintenance_hub_and_customer_list_reuse_existing_data(self):
        hub = self.client.get(reverse("data_maintenance"))
        customers = self.client.get(reverse("customer_list"), {"q": "營運測試"})

        self.assertEqual(hub.status_code, 200)
        self.assertContains(hub, "客戶查詢")
        self.assertContains(hub, "機種與售價")
        self.assertContains(hub, "車輛庫存")
        self.assertContains(hub, "配件與工資")
        self.assertContains(hub, "車行")
        self.assertContains(hub, "網路平台")
        self.assertContains(hub, "本店人員")
        self.assertNotContains(hub, "通路類別")
        self.assertContains(hub, reverse("sales_source_list"))
        self.assertContains(hub, reverse("sales_source_platform_list"))
        self.assertContains(hub, reverse("sales_source_staff_list"))
        # T-205：結算成本搬進機種與售價的分頁，資料維護區不再另列卡片。
        self.assertNotContains(hub, "車輛結算成本")
        self.assertContains(hub, "原廠獎勵與補助")
        self.assertEqual(customers.status_code, 200)
        self.assertContains(customers, self.order.owner_name)
        self.assertContains(customers, "1 張")
        # 1.62.3 起證件號碼不遮罩（使用者 2026-10-10）。
        self.assertContains(customers, self.order.owner_id_number)

    def test_customer_detail_shows_every_order_for_same_customer(self):
        second = SalesOrder.objects.create(
            owner_name=self.order.owner_name,
            owner_phone=self.order.owner_phone,
            owner_address=self.order.owner_address,
            owner_id_number=self.order.owner_id_number,
            vehicle_model=self.model,
            color=self.color,
            vehicle_price=Decimal("82000"),
            actual_balance=Decimal("82000"),
            id_verified=True,
        )

        response = self.client.get(
            reverse("customer_detail", args=[second.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.order.number)
        self.assertContains(response, second.number)
        self.assertContains(response, "2 張歷史訂單")

    def test_dashboard_uses_registration_date_for_monthly_performance(self):
        self.client.force_login(self.user)
        from sales.tests.profit_helpers import unlock_profit
        unlock_profit(self, self.user)
        profile = self.order.operations
        profile.actual_disbursement = Decimal("80000")
        profile.vehicle_cost = Decimal("60000")
        profile.manual_financial_fields = ["actual_disbursement"]
        profile.save()
        self.order.status = SalesOrder.Status.COMPLETED
        self.order.registration_date = timezone.localdate()
        self.order.registration_completed_at = timezone.now()  # 已確認領牌才算月份（T-172 A′）
        self.order.save(update_fields=["status", "registration_date", "registration_completed_at", "updated_at"])

        response = self.client.get(reverse("operations_report"))

        pulse = response.context["cockpit"]["pulse"]
        self.assertEqual(pulse["count"]["value"], 1)
        self.assertEqual(pulse["sales"]["value"], Decimal("80000"))
        # 淨利含建單即帶入的強制險傭金 145（T-157）。
        self.assertEqual(pulse["profit"]["value"], Decimal("20145"))
        self.assertContains(response, "營運總表")

    def test_settlement_cost_uses_registration_date_then_locks_historical_snapshot(self):
        VehicleSettlementCostRule.objects.create(
            vehicle_model=self.model,
            amount=Decimal("62000"),
            effective_from=date(2026, 7, 1),
        )
        current_rule = VehicleSettlementCostRule.objects.create(
            vehicle_model=self.model,
            amount=Decimal("61000"),
            effective_from=date(2026, 8, 1),
        )
        self.order.registration_date = date(2026, 8, 5)
        self.order.registration_county = "新北市"
        self.order.save(
            update_fields=["registration_date", "registration_county", "updated_at"]
        )

        from sales.services.settlement_cost import apply_order_settlement_cost

        profile = apply_order_settlement_cost(self.order, "tester", lock=True)
        self.assertEqual(profile.vehicle_cost, Decimal("61000"))
        self.assertEqual(profile.vehicle_cost_rule, current_rule)
        self.assertIsNotNone(profile.vehicle_cost_locked_at)

        current_rule.amount = Decimal("63000")
        current_rule.save()
        profile = apply_order_settlement_cost(self.order, "tester")
        self.assertEqual(profile.vehicle_cost, Decimal("61000"))

    def test_future_cost_does_not_apply_before_effective_date(self):
        current = VehicleSettlementCostRule.objects.create(
            vehicle_model=self.model,
            amount=Decimal("60000"),
            effective_from=date(2026, 7, 1),
        )
        VehicleSettlementCostRule.objects.create(
            vehicle_model=self.model,
            amount=Decimal("65000"),
            announced_on=date(2026, 7, 25),
            effective_from=date(2026, 8, 1),
        )
        from sales.services.settlement_cost import resolve_settlement_cost

        self.assertEqual(
            resolve_settlement_cost(self.model.pk, date(2026, 7, 31)),
            current,
        )
        self.assertEqual(
            resolve_settlement_cost(
                self.model.pk,
                date(2026, 8, 1),
            ).amount,
            Decimal("65000"),
        )

    def test_incentive_rule_uses_registration_date_and_locks_snapshot(self):
        current = legacy_incentive_rule(
            vehicle_model=self.model,
            sales_bonus=Decimal("1500"),
            promotion_subsidy=Decimal("2000"),
            installment_interest_subsidy=Decimal("800"),
            effective_from=date(2026, 7, 1),
        )
        future = legacy_incentive_rule(
            vehicle_model=self.model,
            sales_bonus=Decimal("1800"),
            promotion_subsidy=Decimal("2500"),
            installment_interest_subsidy=Decimal("900"),
            effective_from=date(2026, 8, 1),
        )
        self.order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        self.order.installment_periods = 24
        self.order.installment_plan_snapshot = {
            "periods": 24,
            "expected_disbursement_method": "rate",
            "expected_disbursement_amount": 74000,
        }
        self.order.registration_date = date(2026, 7, 31)
        self.order.registration_completed_at = timezone.now()  # 已確認領牌：獎勵依實際領牌日（T-176）
        self.order.save(
            update_fields=[
                "payment_type",
                "installment_periods",
                "installment_plan_snapshot",
                "registration_date",
                "registration_completed_at",
                "updated_at",
            ]
        )

        from sales.services.incentive_rule import apply_order_incentive_rule

        profile = apply_order_incentive_rule(self.order, "tester")
        self.assertEqual(profile.incentive_rule, current)
        self.assertEqual(profile.sales_bonus, Decimal("1500"))
        self.assertEqual(profile.promotion_subsidy, Decimal("0"))  # 促銷補助金只有網路平台訂單才自動帶入
        self.assertEqual(profile.installment_interest_subsidy, Decimal("800"))
        self.assertEqual(profile.actual_disbursement, Decimal("74000"))

        self.order.registration_date = date(2026, 8, 1)
        self.order.installment_plan_snapshot["expected_disbursement_amount"] = 76000
        self.order.save(update_fields=["registration_date", "updated_at"])
        SalesOrder.objects.filter(pk=self.order.pk).update(
            installment_plan_snapshot=self.order.installment_plan_snapshot
        )
        profile = apply_order_incentive_rule(self.order, "tester", lock=True)
        self.assertEqual(profile.incentive_rule, future)
        self.assertEqual(profile.sales_bonus, Decimal("1800"))
        self.assertEqual(profile.actual_disbursement, Decimal("76000"))
        self.assertIsNotNone(profile.incentive_locked_at)

        future.sales_bonus = Decimal("3000")
        future.save()
        profile = apply_order_incentive_rule(self.order, "tester")
        self.assertEqual(profile.sales_bonus, Decimal("1800"))

    def test_registration_step_lists_figures_as_label_amount_rows(self):
        """領牌步驟的獎勵與補助、分期撥款（T-99）：一項一列、金額靠右，0 元淡化，已固定／預估是狀態標籤，不再用中點串成一段字。"""
        legacy_incentive_rule(
            vehicle_model=self.model, sales_bonus=Decimal("2000"), promotion_subsidy=Decimal("0"),
            installment_interest_subsidy=Decimal("0"), effective_from=date(2026, 7, 1),
        )
        SalesOrder.objects.filter(pk=self.order.pk).update(
            payment_type=SalesOrder.PaymentType.INSTALLMENT, installment_periods=24, registration_date=date(2026, 7, 31),
            installment_plan_snapshot={"periods": 24, "expected_disbursement_method": "rate",
                                       "expected_disbursement_method_label": "按比例試算", "expected_disbursement_amount": 74000},
        )
        self.order.refresh_from_db()
        store = Store.objects.first() or Store.objects.create(name="T99 門市")
        self.order.allocate(VehicleInventory.objects.create(vehicle_model=self.model, color=self.color, engine_number="ENG-T99",
                                                            ownership_store=store, location_store=store))
        from sales.services.incentive_rule import apply_order_incentive_rule

        apply_order_incentive_rule(SalesOrder.objects.get(pk=self.order.pk), "tester", lock=True)
        self.client.force_login(self.user)
        html = self.client.get(reverse("order_detail", args=[self.order.pk]), {"tab": "registration"}).content.decode()
        self.assertIn('<h3 id="figure-incentive">原廠獎勵與補助</h3>', html)
        self.assertIn('<span class="ledger-tag ledger-tag--locked">已固定</span>', html)
        self.assertIn('<div class="figure-list__row"><dt>實銷獎勵</dt><dd>$2,000</dd></div>', html)
        self.assertIn('<div class="figure-list__row is-zero"><dt>促銷補助</dt><dd>$0</dd></div>', html)
        self.assertIn('<div class="figure-list__row is-zero"><dt>分期補貼息</dt><dd>$0</dd></div>', html)
        self.assertIn('<dt>預估撥款</dt><dd>$74,000</dd>', html)
        self.assertNotIn("實銷獎勵 $", order_form_text(html))
        css = Path("static/css/order-finance.css").read_text(encoding="utf-8")
        self.assertIn(".figure-list dd {", css)
        self.assertIn("font-variant-numeric: tabular-nums", css.split(".figure-list dd {", 1)[1].split("}", 1)[0])

    def test_manual_incentive_adjustment_is_not_overwritten_by_new_version(self):
        legacy_incentive_rule(
            vehicle_model=self.model,
            sales_bonus=Decimal("1000"),
            promotion_subsidy=Decimal("2000"),
            installment_interest_subsidy=Decimal("700"),
            effective_from=date(2026, 7, 1),
        )
        legacy_incentive_rule(
            vehicle_model=self.model,
            sales_bonus=Decimal("1500"),
            promotion_subsidy=Decimal("2500"),
            installment_interest_subsidy=Decimal("900"),
            effective_from=date(2026, 8, 1),
        )
        self.order.registration_date = date(2026, 7, 20)
        self.order.save(update_fields=["registration_date", "updated_at"])

        from sales.services.incentive_rule import apply_order_incentive_rule

        profile = apply_order_incentive_rule(self.order)
        profile.sales_bonus = Decimal("1200")
        profile.manual_financial_fields = ["sales_bonus"]
        profile.save()

        self.order.registration_date = date(2026, 8, 5)
        self.order.save(update_fields=["registration_date", "updated_at"])
        profile = apply_order_incentive_rule(self.order)
        self.assertEqual(profile.sales_bonus, Decimal("1200"))
        self.assertEqual(profile.promotion_subsidy, Decimal("0"))  # 促銷補助金只有網路平台訂單才自動帶入
        self.assertEqual(profile.installment_interest_subsidy, Decimal("900"))

    def test_promotion_subsidy_only_for_platform_and_manual_override_kept(self):
        from sales.services.incentive_rule import apply_order_incentive_rule

        legacy_incentive_rule(
            vehicle_model=self.model, sales_bonus=Decimal("1000"), promotion_subsidy=Decimal("2000"),
            installment_interest_subsidy=Decimal("0"), effective_from=date(2026, 7, 1),
        )
        self.order.registration_date = date(2026, 7, 20)
        self.order.save(update_fields=["registration_date", "updated_at"])
        profile = apply_order_incentive_rule(self.order)
        self.assertEqual((profile.sales_bonus, profile.promotion_subsidy), (Decimal("1000"), Decimal("0")))
        # 非平台訂單也可人工更正，重算時不覆寫。
        profile.promotion_subsidy = Decimal("800")
        profile.manual_financial_fields = ["promotion_subsidy"]
        profile.save()
        self.assertEqual(apply_order_incentive_rule(self.order).promotion_subsidy, Decimal("800"))
        # 網路平台訂單自動帶入；人工更正後同樣保留。
        profile.manual_financial_fields = []
        profile.save()
        SalesOrder.objects.filter(pk=self.order.pk).update(source_type=SalesOrder.SourceType.PLATFORM)
        self.order.refresh_from_db()
        profile = apply_order_incentive_rule(self.order)
        self.assertEqual(profile.promotion_subsidy, Decimal("2000"))
        profile.promotion_subsidy = Decimal("1500")
        profile.manual_financial_fields = ["promotion_subsidy"]
        profile.save()
        self.assertEqual(apply_order_incentive_rule(self.order).promotion_subsidy, Decimal("1500"))

    def test_compulsory_insurance_commission_follows_insurance_period(self):
        from sales.services.incentive_rule import apply_order_incentive_rule

        # 油車與電動車：一年 145、兩年 215；人工更正後重算不覆寫（使用者 2026-10-15）。
        for period, expected in ((1, Decimal("145")), (2, Decimal("215"))):
            SalesOrder.objects.filter(pk=self.order.pk).update(compulsory_insurance_period=period)
            self.order.refresh_from_db()
            self.assertEqual(apply_order_incentive_rule(self.order).insurance_commission, expected)
        profile = self.order.operations
        profile.insurance_commission = Decimal("300")
        profile.manual_financial_fields = ["insurance_commission"]
        profile.save()
        self.assertEqual(apply_order_incentive_rule(self.order).insurance_commission, Decimal("300"))
        # 微型電動二輪車強制險一律三年，傭金固定 100、不看年期（UAT p6，使用者 2026-11-06 選 A）。
        profile.manual_financial_fields = []
        profile.insurance_commission = Decimal("0")
        profile.save()
        VehicleModel.objects.filter(pk=self.model.pk).update(energy_type=VehicleModel.EnergyType.MICRO_ELECTRIC)
        self.order.refresh_from_db()
        self.assertEqual(apply_order_incentive_rule(self.order).insurance_commission, Decimal("100"))

    def test_installment_disbursement_uses_order_installment_plan_snapshot(self):
        legacy_incentive_rule(
            vehicle_model=self.model,
            effective_from=date(2026, 7, 1),
        )
        self.order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        self.order.installment_periods = 12
        self.order.installment_plan_snapshot = {
            "periods": 12,
            "expected_disbursement_method": "rate",
            "expected_disbursement_amount": 76800,
        }
        self.order.registration_date = date(2026, 7, 20)
        self.order.save(
            update_fields=[
                "payment_type",
                "installment_periods",
                "installment_plan_snapshot",
                "registration_date",
                "updated_at",
            ]
        )

        from sales.services.incentive_rule import apply_order_incentive_rule

        profile = apply_order_incentive_rule(self.order)
        self.assertEqual(profile.actual_disbursement, Decimal("76800"))

        self.order.installment_periods = 24
        self.order.installment_plan_snapshot = {
            "periods": 24,
            "expected_disbursement_method": "fixed",
            "expected_disbursement_amount": 74000,
        }
        self.order.save(
            update_fields=[
                "installment_periods",
                "installment_plan_snapshot",
                "updated_at",
            ]
        )
        profile = apply_order_incentive_rule(self.order)
        self.assertEqual(profile.actual_disbursement, Decimal("74000"))

        self.order.installment_periods = 36
        self.order.installment_plan_snapshot = {
            "periods": 36,
            "expected_disbursement_method": "manual",
            "expected_disbursement_amount": None,
        }
        self.order.save(
            update_fields=[
                "installment_periods",
                "installment_plan_snapshot",
                "updated_at",
            ]
        )
        profile = apply_order_incentive_rule(self.order)
        self.assertEqual(profile.actual_disbursement, Decimal("0"))

    def test_platform_order_keeps_manually_entered_disbursement(self):
        platform = SalesSource.objects.create(
            source_type=SalesSource.SourceType.PLATFORM,
            name="測試平台",
        )
        rule = legacy_incentive_rule(
            vehicle_model=self.model,
            effective_from=date(2026, 7, 1),
        )
        self.order.source_type = SalesOrder.SourceType.PLATFORM
        self.order.source = platform
        self.order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        self.order.registration_date = date(2026, 7, 20)
        self.order.save(
            update_fields=[
                "source_type",
                "source",
                "payment_type",
                "registration_date",
                "updated_at",
            ]
        )
        profile = self.order.operations
        profile.actual_disbursement = Decimal("73000")
        profile.save(update_fields=["actual_disbursement", "updated_at"])

        from sales.services.incentive_rule import apply_order_incentive_rule

        profile = apply_order_incentive_rule(self.order)
        self.assertEqual(profile.incentive_rule, rule)
        self.assertEqual(profile.actual_disbursement, Decimal("73000"))

    def test_incentive_rule_maintenance_pages_are_available(self):
        """原廠獎勵改為活動制（T-149）：清單沿用原網址；轉換後的活動可編輯，舊的版本編輯網址導回清單。"""
        rule = legacy_incentive_rule(
            vehicle_model=self.model,
            sales_bonus=Decimal("1500"),
            promotion_subsidy=Decimal("2000"),
            installment_interest_subsidy=Decimal("800"),
            effective_from=date(2026, 8, 1),
        )

        listing = self.client.get(reverse("incentive_rule_list"))
        editing = self.client.get(reverse("incentive_campaign_edit", args=[rule.campaign.pk]))
        legacy = self.client.get(reverse("incentive_rule_edit", args=[rule.pk]))

        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "原廠獎勵與補助")
        self.assertContains(listing, "實銷獎勵金 1,500")
        self.assertContains(listing, "持續有效")
        self.assertContains(listing, "常態")
        self.assertNotContains(listing, "分期撥款比例")
        self.assertEqual(editing.status_code, 200)
        self.assertContains(editing, "實銷獎勵金")
        self.assertContains(editing, "結束日期")
        self.assertNotContains(editing, "促銷補助給哪些通路")
        self.assertContains(editing, "＋ 新增項目")
        self.assertContains(editing, "適用車行")
        self.assertNotContains(editing, 'name="rates-TOTAL_FORMS"')
        self.assertRedirects(legacy, reverse("incentive_rule_list"))

    def test_vehicle_model_edit_links_to_incentive_maintenance_without_inline_editor(self):
        rule = legacy_incentive_rule(
            vehicle_model=self.model,
            sales_bonus=Decimal("1500"),
            effective_from=date(2026, 8, 1),
        )

        response = self.client.get(
            reverse("vehicle_model_edit", args=[self.model.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "原廠獎勵與補助")
        self.assertContains(response, "1 筆")
        self.assertContains(response, reverse("incentive_rule_list"))
        self.assertNotContains(response, 'name="incentive-sales_bonus"')

    def test_vehicle_model_price_version_page_can_create_and_update_version(self):
        self.client.force_login(self.user)
        price_url = reverse("vehicle_model_price_versions", args=[self.model.pk])
        create_response = self.client.post(
            price_url,
            {
                "action": "save",
                "suggested_price": "79800",
                "suggested_price_includes_registration": "on",
                "cash_price": "72800",
                "announced_on": "2026-07-20",
                "effective_from": "2026-08-01",
                "effective_to": "",
                "source_note": "八月營業通報",
                "active": "on",
            },
        )

        self.assertRedirects(create_response, price_url)
        version = VehiclePriceVersion.objects.get(vehicle_model=self.model)
        self.assertEqual(
            version.suggested_price, Decimal("79800")
        )
        self.assertTrue(version.suggested_price_includes_registration)
        update_response = self.client.post(
            price_url,
            {
                "action": "save",
                "version_id": version.pk,
                "suggested_price": "80800",
                "cash_price": "73800",
                "announced_on": "2026-07-20",
                "effective_from": "2026-08-01",
                "effective_to": "",
                "source_note": "人工修正",
                "active": "on",
            },
        )

        self.assertRedirects(update_response, price_url)
        version.refresh_from_db()
        self.assertEqual(
            version.suggested_price, Decimal("80800")
        )
        self.assertFalse(version.suggested_price_includes_registration)
        self.assertEqual(version.source_note, "人工修正")

    def test_price_version_page_distinguishes_current_and_superseded_versions(self):
        self.client.force_login(self.user)
        older = VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            cash_price=Decimal("59980"),
            effective_from=date(2026, 4, 14),
        )
        current = VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            cash_price=Decimal("64980"),
            effective_from=date(2026, 8, 1),
        )

        with patch("sales.vehicle_model_views.timezone.localdate", return_value=date(2026, 8, 21)):
            response = self.client.get(
                reverse("vehicle_model_price_versions", args=[self.model.pk]),
                {"edit": current.pk},
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "目前採用")
        self.assertContains(response, "已被新版取代")
        self.assertContains(response, "若停用此版本")
        self.assertContains(response, older.effective_from.strftime("%Y/%m/%d"))

    def test_vehicle_price_options_uses_payment_type_and_latest_version(self):
        self.client.force_login(self.user)
        VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            suggested_price=Decimal("69980"),
            cash_price=Decimal("59980"),
            effective_from=date(2026, 4, 14),
        )
        current = VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            suggested_price=Decimal("74980"),
            suggested_price_includes_registration=False,
            cash_price=Decimal("64980"),
            effective_from=date(2026, 8, 1),
        )
        url = reverse("vehicle_price_options")

        cash = self.client.get(
            url,
            {
                "vehicle_model": self.model.pk,
                "payment_type": SalesOrder.PaymentType.CASH,
                "order_date": "2026-08-21",
            },
        ).json()
        installment = self.client.get(
            url,
            {
                "vehicle_model": self.model.pk,
                "payment_type": SalesOrder.PaymentType.INSTALLMENT,
                "order_date": "2026-08-21",
            },
        ).json()

        self.assertEqual(cash["version"]["id"], current.pk)
        self.assertEqual(cash["recommended_price"], "64980")
        self.assertEqual(cash["recommended_label"], "現金價")
        self.assertEqual(installment["recommended_price"], "74980")
        self.assertEqual(installment["recommended_label"], "分期總價")

    def test_manual_vehicle_price_needs_no_adjustment_reason(self):
        VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            cash_price=Decimal("70000"),
            effective_from=date(2026, 1, 1),
        )
        data = {
            "source_type": SalesOrder.SourceType.STORE,
            "owner_type": SalesOrder.OwnerType.COMPANY,
            "owner_name": "測試公司",
            "owner_phone": "0226951112",
            "owner_address": "新北市",
            "owner_id_number": "83739807",
            "id_verified": True,
            "vehicle_energy_type": VehicleModel.EnergyType.GAS,
            "vehicle_model": self.model.pk,
            "color": self.color.pk,
            "payment_type": SalesOrder.PaymentType.CASH,
            "vehicle_price": "69000",
            "plate_insurance_fee": "0",
            "deposit_amount": "0",
            "plate_choice": SalesOrder.PlateChoice.NONE,
            "delivery_method": SalesOrder.DeliveryMethod.STORE_PICKUP,
        }

        accepted = SalesOrderForm(data=data)
        self.assertTrue(accepted.is_valid(), accepted.errors)
        self.assertNotIn("vehicle_price_adjustment_reason", accepted.fields)

    def test_blank_vehicle_price_is_filled_from_current_price_version(self):
        VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            suggested_price=Decimal("76000"),
            cash_price=Decimal("70000"),
            effective_from=date(2026, 1, 1),
        )
        data = {
            "source_type": SalesOrder.SourceType.STORE,
            "owner_type": SalesOrder.OwnerType.COMPANY,
            "owner_name": "測試公司",
            "owner_phone": "0226951112",
            "owner_address": "新北市",
            "owner_id_number": "83739807",
            "id_verified": True,
            "vehicle_energy_type": VehicleModel.EnergyType.GAS,
            "vehicle_model": self.model.pk,
            "color": self.color.pk,
            "payment_type": SalesOrder.PaymentType.CASH,
            "vehicle_price": "",
            "plate_insurance_fee": "0",
            "deposit_amount": "0",
            "plate_choice": SalesOrder.PlateChoice.NONE,
            "delivery_method": SalesOrder.DeliveryMethod.STORE_PICKUP,
        }

        form = SalesOrderForm(data=data)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["vehicle_price"], Decimal("70000"))

    def test_vehicle_price_options_keeps_existing_order_snapshot(self):
        self.client.force_login(self.user)
        old_version = VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            suggested_price=Decimal("70000"),
            cash_price=Decimal("60000"),
            effective_from=date(2026, 1, 1),
        )
        self.order.payment_type = SalesOrder.PaymentType.CASH
        self.order.order_date = date(2026, 1, 15)
        self.order.price_version = old_version
        self.order.price_snapshot = {
            "version_id": old_version.pk,
            "effective_from": "2026-01-01",
            "effective_to": "",
            "suggested_price": "70000",
            "suggested_price_includes_registration": True,
            "cash_price": "60000",
        }
        self.order.save(
            update_fields=[
                "payment_type",
                "order_date",
                "price_version",
                "price_snapshot",
                "updated_at",
            ]
        )
        VehiclePriceVersion.objects.create(
            vehicle_model=self.model,
            suggested_price=Decimal("80000"),
            cash_price=Decimal("72000"),
            effective_from=date(2026, 8, 1),
        )

        payload = self.client.get(
            reverse("vehicle_price_options"),
            {
                "vehicle_model": self.model.pk,
                "payment_type": SalesOrder.PaymentType.CASH,
                "order_id": self.order.pk,
            },
        ).json()

        self.assertTrue(payload["version"]["is_snapshot"])
        self.assertEqual(payload["version"]["id"], old_version.pk)
        self.assertEqual(payload["recommended_price"], "60000")

    def test_vehicle_model_commission_is_maintained_separately(self):
        self.client.force_login(self.user)
        # T-286：基礎傭金改在「車行傭金與銷售獎勵」逐列設定；機種工作區只顯示。
        url = reverse("dealer_sales_program_list")

        response = self.client.post(url, {"vehicle_model": self.model.pk, "base_dealer_commission": "1500"})

        self.assertRedirects(response, f"{url}#program-{self.model.pk}")
        self.model.refresh_from_db()
        self.assertEqual(self.model.base_dealer_commission, Decimal("1500"))

    def test_settlement_cost_maintenance_pages_are_available(self):
        rule = VehicleSettlementCostRule.objects.create(
            vehicle_model=self.model,
            amount=Decimal("61000"),
            effective_from=date(2026, 8, 1),
        )

        listing = self.client.get(reverse("settlement_cost_rule_list"))
        editing = self.client.get(
            reverse("settlement_cost_rule_edit", args=[rule.pk])
        )

        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "車輛結算成本")
        self.assertNotContains(listing, "領牌縣市")
        self.assertContains(listing, "61000")
        self.assertEqual(editing.status_code, 200)
        self.assertNotContains(editing, "套用順序")
        self.assertNotContains(editing, "領牌縣市")
        self.assertContains(editing, "機種／型號／年份")
        self.assertContains(
            editing,
            f"{self.model.name}／{self.model.model_number or '型號待補'}／"
            f"{self.model.model_year or '年份待補'}",
        )

    def test_payment_page_starts_with_deposit_list_and_preserved_receivables(self):
        response = self.client.get(
            reverse("order_operations", args=[self.order.pk])
        )
        html = response.content.decode()

        self.assertNotContains(response, "訂金、客戶收款與分期撥款")
        self.assertNotContains(response, 'class="system-payment-records" open')
        self.assertContains(response, 'aria-label="收款明細"')
        visible_rows = html.split('id="payment-records"', 1)[1].split('<template id="payment-empty-row"', 1)[0]
        # 未收的系統尾款列不列在收款明細，尾款在「交車與收尾款」登記（使用者 2026-10-21 T-60）。
        self.assertEqual(visible_rows.count('data-payment-row'), 1)
        self.assertIn('value="訂金"', visible_rows)
        self.assertNotIn('data-balance-due', visible_rows)
        # 不額外預填人工列；新增按鈕使用單一空白 template。1.86.3x（T-47）起訂金等系統列也能刪除，
        # 所以刪除按鈕＝訂金列 1 個＋空白 template 1 個。
        self.assertEqual(
            html.count(
                '<button type="button" class="button danger-outline small" '
                'data-delete-payment aria-label="刪除此筆收款">刪除</button>'
            ),
            2,
        )

    def test_installment_disbursement_can_be_confirmed_from_reconciliation_list(self):
        self.order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        self.order.installment_company = "和潤"
        self.order.installment_amount = Decimal("70000")
        self.order.installment_periods = 24
        self.order.installment_monthly = Decimal("3200")
        self.order.save()
        record = self.order.payment_records.get(
            system_key="installment_disbursement"
        )

        listing = self.client.get(reverse("reconciliation_list"))
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, "和潤")
        self.assertContains(listing, "70,000")

        response = self.client.post(
            reverse("reconciliation_update", args=[record.pk]),
            {
                "received_amount": "69800",
                "received_on": "2026-08-05",
                "note": "人工核對帳本",
            },
        )

        self.assertRedirects(response, reverse("reconciliation_list"))
        record.refresh_from_db()
        self.order.operations.refresh_from_db()
        self.assertEqual(record.received_amount, Decimal("69800"))
        self.assertTrue(record.confirmed)
        self.assertEqual(record.confirmed_by, "operations-user")
        self.assertTrue(self.order.operations.installment_transfer_confirmed)
        self.assertEqual(
            self.order.operations.actual_disbursement,
            Decimal("69800"),
        )
        self.assertIn(
            "actual_disbursement",
            self.order.operations.manual_financial_fields,
        )
        self.assertTrue(
            OrderChange.objects.filter(
                order=self.order,
                reason__startswith="統一對帳更新",
            ).exists()
        )

    def test_reconciliation_update_accepts_same_site_next_url(self):
        self.order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        self.order.installment_amount = Decimal("70000")
        self.order.save()
        record = self.order.payment_records.get(
            system_key="installment_disbursement"
        )
        target = reverse("reconciliation_list") + "?status=pending"

        response = self.client.post(
            reverse("reconciliation_update", args=[record.pk]),
            {
                "received_amount": "5000",
                "received_on": "2026-08-05",
                "receiving_account": "公司帳戶",
                "note": "同源返回測試",
                "next": target,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], target)

    def test_reconciliation_update_rejects_protocol_relative_next_url(self):
        self.order.payment_type = SalesOrder.PaymentType.INSTALLMENT
        self.order.installment_amount = Decimal("70000")
        self.order.save()
        record = self.order.payment_records.get(
            system_key="installment_disbursement"
        )

        response = self.client.post(
            reverse("reconciliation_update", args=[record.pk]),
            {
                "received_amount": "5000",
                "received_on": "2026-08-05",
                "receiving_account": "公司帳戶",
                "note": "外部返回測試",
                "next": "//evil.example/steal-session",
            },
        )

        self.assertRedirects(response, reverse("reconciliation_list"))

    def test_existing_order_without_profile_can_open_operations_page(self):
        self.order.operations.delete()
        response = self.client.get(
            reverse("order_operations", args=[self.order.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<summary><strong>收款</strong>")
        # 打開頁面不寫入（T-114 方案 B）：收支資料在第一次送出時才建立。
        self.assertFalse(
            OrderOperationsProfile.objects.filter(order=self.order).exists()
        )

    def test_secret_is_encrypted_and_reveal_is_audited(self):
        from sales.services.secret_fields import encrypt_secret

        encrypted = encrypt_secret("safe-password")
        profile = self.order.operations
        profile.vehicle_control_password_encrypted = encrypted
        profile.save()

        self.assertNotIn("safe-password", profile.vehicle_control_password_encrypted)
        self.assertEqual(decrypt_secret(encrypted), "safe-password")
        url = reverse("order_secret_reveal", args=[self.order.pk])
        self.assertEqual(self.client.post(url, {"field": "unknown"}).status_code, 400)
        self.assertFalse(OrderEvent.objects.filter(order=self.order, event_type="secret_viewed").exists())
        # 儲存仍加密；顯示不再要求本人密碼（2026-10-15），每次查看留紀錄。
        response = self.client.post(url, {"field": "vehicle_control_password"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["value"], "safe-password")
        self.assertTrue(
            OrderEvent.objects.filter(
                order=self.order,
                event_type="secret_viewed",
            ).exists()
        )

    def test_operations_report_and_excel_export(self):
        self.client.force_login(self.user)
        from sales.tests.profit_helpers import unlock_profit
        unlock_profit(self, self.user)
        self.order.registration_date = timezone.localdate()
        self.order.registration_completed_at = timezone.now()  # 已確認領牌才列入（T-172 A′）
        self.order.save(update_fields=["registration_date", "registration_completed_at", "updated_at"])
        profile = self.order.operations
        profile.vehicle_cost = Decimal("60000")
        profile.save()
        list_response = self.client.get(reverse("operations_report"))
        # T-232：營運匯出改由訂單匯出頁產生；預設欄位＝舊營運匯出那組。
        from sales.order_exchange.columns import DEFAULT_COLUMNS
        from sales.tests.export_helpers import legacy_export_sheet
        export_response = self.client.post(reverse("order_export_download"), {"cols": list(DEFAULT_COLUMNS), "tab": "all"})

        self.assertEqual(list_response.status_code, 200)
        self.assertNotContains(list_response, self.order.number)
        self.assertContains(list_response, "車款成交額")
        self.assertContains(list_response, "車型貢獻")
        self.assertNotContains(list_response, "本月車型表現")
        self.assertEqual(list_response.context["cockpit"]["pulse"]["count"]["value"], 1)
        self.assertEqual(list_response.context["cockpit"]["pulse"]["sales"]["value"], Decimal("80000"))
        self.assertEqual(export_response.status_code, 200)
        self.assertEqual(
            export_response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        sheet = legacy_export_sheet(self.client)
        headers = [cell.value for cell in sheet[1]]
        self.assertIn("單筆淨利", headers)
        self.assertIn("電池合約方案", headers)
        self.assertEqual(sheet.cell(row=2, column=1).value, self.order.number)

    def test_operations_excel_export_escapes_formula_like_user_text(self):
        self.client.force_login(self.user)
        from sales.tests.profit_helpers import unlock_profit
        unlock_profit(self, self.user)
        self.order.owner_name = "=HYPERLINK(\"https://evil.example\",\"點我\")"
        self.order.owner_address = "+CMD|' /C calc'!A0"
        self.order.delivery_destination = "-2+3"
        self.order.old_owner_name = "@SUM(1+1)"
        self.order.save(
            update_fields=[
                "owner_name",
                "owner_address",
                "delivery_destination",
                "old_owner_name",
                "updated_at",
            ]
        )

        from sales.tests.export_helpers import legacy_export_sheet  # T-232：舊匯出網址改導到新的匯出頁
        sheet = legacy_export_sheet(self.client)
        columns = {cell.value: cell.column for cell in sheet[1]}
        expected = {
            "車主名稱": "'=HYPERLINK(\"https://evil.example\",\"點我\")",
            "戶籍地址": "'+CMD|' /C calc'!A0",
            "自送托運地點": "'-2+3",
            "舊車車主": "'@SUM(1+1)",
        }
        for header, value in expected.items():
            cell = sheet.cell(row=2, column=columns[header])
            self.assertEqual(cell.value, value)
            self.assertEqual(cell.data_type, "s")
