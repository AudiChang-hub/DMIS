"""歷史匯入單交車狀態（1.60.0）：Excel 有車牌＝已完成、沒有車牌＝待交車；補登車牌（手動或用 Excel 更新）即完成。"""
from datetime import date
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.models import OrderChange, OrderOperationsProfile, SalesOrder, Store
from sales.services import historical_delivery
from sales.services.operations_sync import sync_order_operations
from sales.tests.imported_fixtures import NO_PLATE, create_imported_order
from sales.tests.order_form_page import order_form_text


class HistoricalDeliveryTests(TestCase):
    def setUp(self):
        Store.objects.create(name="總店", code="MAIN")
        self.admin = get_user_model().objects.create_superuser("admin", password="Test-Only-123")
        tempdir = TemporaryDirectory()
        override = override_settings(MEDIA_ROOT=tempdir.name)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(tempdir.cleanup)

    def test_rows_without_plate_import_as_delivery_pending(self):
        create_imported_order(**NO_PLATE)
        order = SalesOrder.objects.get()
        self.assertEqual(order.status, SalesOrder.Status.DELIVERY_PENDING)
        self.assertIsNone(order.delivered_at)
        self.assertIsNone(order.registration_completed_at)
        self.assertIsNotNone(order.registration_date, "保留預計領牌日期")

    def test_rows_with_plate_import_as_completed(self):
        create_imported_order()
        order = SalesOrder.objects.get()
        self.assertEqual(order.status, SalesOrder.Status.COMPLETED)
        self.assertEqual(order.delivered_by, "歷史資料匯入")

    def test_admin_completes_with_plate_and_date(self):
        create_imported_order(**NO_PLATE)
        order = SalesOrder.objects.get()
        self.client.force_login(self.admin)
        from sales.tests.profit_helpers import unlock_profit
        unlock_profit(self, self.admin)
        page = self.client.get(reverse("order_detail", args=[order.pk]))
        self.assertContains(page, "補登車牌並完成交車")
        response = self.client.post(reverse("historical_delivery_complete", args=[order.pk]),
                                    {"plate": "new-0001", "delivered_on": "2026-10-12", "reason": "已領牌交車"}, follow=True)
        self.assertContains(response, "已補登車牌 NEW-0001")
        order.refresh_from_db()
        self.assertEqual(order.status, SalesOrder.Status.COMPLETED)
        self.assertEqual(order.final_plate_number, "NEW-0001")
        self.assertEqual(order.delivered_at.date(), date(2026, 10, 12))
        self.assertTrue(OrderChange.objects.filter(order=order, reason__contains="補登車牌").exists())
        self.assertNotIn(reverse("historical_delivery_complete", args=[order.pk]), order_form_text(self.client.get(reverse("order_detail", args=[order.pk]))), "完成後不再顯示補登表單")

    def test_completion_validates_and_staff_cannot_use_it(self):
        create_imported_order(**NO_PLATE)
        order = SalesOrder.objects.get()
        with self.assertRaisesMessage(ValueError, "請填寫車牌號碼"):
            historical_delivery.complete_imported_order(order.pk, plate="", delivered_on=date(2026, 10, 1), actor="a", reason="原因")
        staff = get_user_model().objects.create_user("staff", password="Test-Only-123")
        UserAccessState.objects.create(user=staff, configured=True)
        ScreenAccessGrant.objects.create(user=staff, screen_key="orders", view=True, operate=True)
        self.client.force_login(staff)
        response = self.client.post(reverse("historical_delivery_complete", args=[order.pk]),
                                    {"plate": "X-1", "delivered_on": "2026-10-01", "reason": "試圖"})
        self.assertEqual(response.status_code, 403)
        order.refresh_from_db()
        self.assertEqual(order.status, SalesOrder.Status.DELIVERY_PENDING)

    def test_reopen_completed_order_without_plate(self):
        create_imported_order()
        order = SalesOrder.objects.get()
        with self.assertRaisesMessage(ValueError, "已有車牌"):
            historical_delivery.reopen_imported_order(order.pk, actor="a", reason="測試")
        SalesOrder.objects.filter(pk=order.pk).update(final_plate_number="")
        historical_delivery.reopen_imported_order(order.pk, actor="a", reason="沒有車牌")
        order.refresh_from_db()
        self.assertEqual((order.status, order.delivered_by, order.delivered_at), (SalesOrder.Status.DELIVERY_PENDING, "", None))

    def test_pending_historical_order_keeps_imported_financials(self):
        create_imported_order(**NO_PLATE)
        order = SalesOrder.objects.get()
        profile = OrderOperationsProfile.objects.get(order=order)
        self.assertTrue(profile.legacy_finance_reconciliation)
        OrderOperationsProfile.objects.filter(pk=profile.pk).update(vehicle_cost=54321)
        sync_order_operations(order.pk)
        profile.refresh_from_db()
        self.assertEqual(profile.vehicle_cost, 54321, "待交車的歷史匯入單也不被一般同步覆寫財務")
