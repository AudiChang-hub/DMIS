import hashlib
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.services.order_steps import order_step_url
from sales.models import (
    PaymentRecord,
    SalesOrder,
    SalesSource,
    Store,
    VehicleColor,
    VehicleInventory,
    VehicleModel,
)
from sales.services.order_next_actions import (
    NextAction,
    _state_key,
    build_order_next_actions,
)
from sales.tests.order_form_page import order_form_text


class OrderNextActionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="next-action-user",
            password="test-pass-123",
        )
        self.store = Store.objects.create(name="總店", code="HQ")
        self.model = VehicleModel.objects.create(
            brand="SUZUKI",
            name="SUI 125",
            energy_type=VehicleModel.EnergyType.GAS,
        )
        self.color = VehicleColor.objects.create(
            vehicle_model=self.model,
            name="灰",
        )
        self.dealer = SalesSource.objects.create(
            name="車行甲",
            source_type=SalesSource.SourceType.DEALER,
        )
        self.platform = SalesSource.objects.create(
            name="網路平台甲",
            source_type=SalesSource.SourceType.PLATFORM,
        )
        self.vehicle_sequence = 0

    def make_order(self, *, source_type=SalesOrder.SourceType.STORE, subsidy=False, payment_type=SalesOrder.PaymentType.CASH):
        source = None
        if source_type == SalesOrder.SourceType.DEALER:
            source = self.dealer
        elif source_type == SalesOrder.SourceType.PLATFORM:
            source = self.platform
        values = {
            "owner_name": "王小明",
            "owner_phone": "0912345678",
            "owner_address": "新北市測試區",
            "owner_id_number": "A123456789",
            "vehicle_model": self.model,
            "color": self.color,
            "source_type": source_type,
            "source": source,
            "payment_type": payment_type,
            "vehicle_price": Decimal("70000"),
            "actual_balance": Decimal("70000"),
            "id_verified": True,
            "is_trade_in_subsidy": subsidy,
            "old_owner_same_as_owner": True,
            "trade_in_plate": "ABC-1234" if subsidy else "",
            "subsidy_type": "汰舊換新" if subsidy else "",
        }
        if payment_type == SalesOrder.PaymentType.INSTALLMENT:
            values.update(
                {
                    "installment_company": "測試分期",
                    "installment_amount": Decimal("60000"),
                    "installment_periods": 24,
                    "installment_monthly": Decimal("3000"),
                }
            )
        return SalesOrder.objects.create(**values)

    def make_vehicle(self, *, status=VehicleInventory.Status.AVAILABLE):
        self.vehicle_sequence += 1
        return VehicleInventory.objects.create(
            vehicle_model=self.model,
            color=self.color,
            engine_number=f"NEXT-{self.vehicle_sequence:03d}",
            ownership_store=self.store,
            location_store=self.store,
            status=status,
        )

    def build(self, order, *, today=date(2026, 8, 10), registration_missing=None, subsidy_missing=None):
        order = SalesOrder.objects.select_related(
            "vehicle_model",
            "color",
            "allocated_vehicle",
        ).prefetch_related("payment_records", "subsidy_items").get(pk=order.pk)
        return build_order_next_actions(
            order,
            today=today,
            registration_missing=registration_missing,
            subsidy_missing=subsidy_missing,
        )

    def test_unallocated_order_distinguishes_available_inventory(self):
        order = self.make_order()

        no_inventory = self.build(order)
        self.assertEqual(no_inventory.primary.key, "inventory-entry")
        self.assertEqual(no_inventory.primary.url, reverse("inventory_quick_create"))

        self.make_vehicle()
        available = self.build(order)
        self.assertEqual(available.primary.key, "allocation")
        self.assertEqual(
            available.primary.url,
            order_step_url(order.pk, "allocation"),
        )

    def test_state_key_without_anchor_keeps_legacy_hash(self):
        action = NextAction(
            key="allocation",
            title="選擇實體車輛",
            description="測試說明",
            action_label="前往配車",
            url="/orders/1/?tab=allocation",
            target_tab="allocation",
        )
        legacy_values = [
            action.key,
            action.title,
            action.description,
            action.url,
            action.tone,
            action.target_tab,
        ]
        legacy_hash = hashlib.sha256(
            "\x1f".join(legacy_values).encode("utf-8")
        ).hexdigest()[:16]

        self.assertEqual(_state_key(action, ()), legacy_hash)

    def test_subsidy_is_parallel_and_actions_are_limited(self):
        order = self.make_order(subsidy=True)
        self.make_vehicle()

        actions = self.build(order)

        self.assertEqual(actions.primary.key, "allocation")
        self.assertIn("subsidy", [action.key for action in actions.secondary])
        self.assertLessEqual(len(actions.secondary), 2)
        self.assertEqual(len({action.key for action in actions.all_actions}), len(actions.all_actions))

    def test_store_order_requires_registration_before_delivery(self):
        order = self.make_order()
        order.allocate(self.make_vehicle())

        actions = self.build(order)

        self.assertEqual(actions.primary.key, "registration")
        self.assertNotIn("dealer-early-delivery", [action.key for action in actions.secondary])

    def test_dealer_order_requires_registration_before_delivery(self):
        order = self.make_order(source_type=SalesOrder.SourceType.DEALER)
        order.allocate(self.make_vehicle())

        actions = self.build(order)

        self.assertEqual(actions.primary.key, "registration")
        self.assertNotIn("dealer-early-delivery", [action.key for action in actions.secondary])

    def test_condition_issue_takes_priority(self):
        # 調車只記位置，不再有調車狀態；車況異常仍優先提示。
        for status, expected_key in (
            (VehicleInventory.Status.CONDITION_ISSUE, "vehicle-condition"),
        ):
            with self.subTest(status=status):
                order = self.make_order()
                vehicle = self.make_vehicle()
                order.allocate(vehicle)
                VehicleInventory.objects.filter(pk=vehicle.pk).update(status=status)

                actions = self.build(order)

                self.assertEqual(actions.primary.key, expected_key)

    def test_registration_without_cost_rule_points_to_cost_maintenance(self):
        order = self.make_order()
        order.allocate(self.make_vehicle())
        SalesOrder.objects.filter(pk=order.pk).update(
            registration_date=date(2026, 8, 10),
            registration_county="新北市",
            final_plate_number="ABC-1234",
        )

        actions = self.build(order, registration_missing=[])

        self.assertEqual(actions.primary.key, "settlement-cost")
        self.assertIn(reverse("settlement_cost_rule_list"), actions.primary.url)
        self.assertNotIn("registration_county", actions.primary.url)

    def test_registered_order_points_to_delivery(self):
        order = self.make_order()
        order.allocate(self.make_vehicle())
        SalesOrder.objects.filter(pk=order.pk).update(
            registration_completed_at=timezone.now(),
            status=SalesOrder.Status.DELIVERY_PENDING,
        )

        actions = self.build(order)

        self.assertEqual(actions.primary.key, "delivery")
        self.assertIn("?tab=delivery", actions.primary.url)
        self.assertEqual(actions.primary.target_tab, "delivery")
        self.assertNotIn("送達地點", actions.primary.description)

    def test_delivery_action_reminds_missing_destination(self):
        # 送達地點建單時可留空（使用者 2026-10-20），交車前在建議裡提醒補上。
        order = self.make_order()
        order.allocate(self.make_vehicle())
        SalesOrder.objects.filter(pk=order.pk).update(
            registration_completed_at=timezone.now(),
            status=SalesOrder.Status.DELIVERY_PENDING,
            delivery_method=SalesOrder.DeliveryMethod.DIRECT_DELIVERY,
            delivery_destination="",
        )

        actions = self.build(order)

        self.assertEqual(actions.primary.key, "delivery")
        self.assertIn("送達地點尚未填寫", actions.primary.description)

    def test_delivery_tab_is_current_step_without_suggestion_block(self):
        # 使用者 2026-10-20：左側步驟已一步步標出目前作業，訂單頁不再另列下一步建議區塊。
        order = self.make_order()
        order.allocate(self.make_vehicle())
        SalesOrder.objects.filter(pk=order.pk).update(
            registration_completed_at=timezone.now(),
            status=SalesOrder.Status.DELIVERY_PENDING,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            f"{reverse('order_detail', args=[order.pk])}?tab=delivery"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_tab"], "delivery")
        self.assertNotIn("next_actions", response.context)
        self.assertNotIn("data-next-actions", order_form_text(response))
        self.assertNotIn("目前作業", order_form_text(response))

    def test_signed_document_action_targets_documents_step(self):
        order = self.make_order()
        self.make_vehicle()

        actions = self.build(order)
        archive = next(action for action in actions.secondary if action.key == "documents")
        self.assertEqual(archive.target_tab, "documents")
        self.assertEqual(archive.target_anchor, "signed-documents")
        self.assertTrue(archive.url.endswith("?tab=documents#signed-documents"))

    def test_invalid_tab_falls_back_to_current_step_tab(self):
        order = self.make_order()
        order.allocate(self.make_vehicle())
        SalesOrder.objects.filter(pk=order.pk).update(
            registration_completed_at=timezone.now(),
            status=SalesOrder.Status.DELIVERY_PENDING,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            f"{reverse('order_detail', args=[order.pk])}?tab=not-a-real-tab"
        )

        # 無效分頁改開目前步驟（交車）。
        self.assertEqual(response.context["active_tab"], "delivery")
        self.assertContains(response, 'id="tab-delivery" role="tab" aria-controls="panel-delivery" aria-selected="true"')

    def test_legacy_docs_pending_order_asks_for_registration_without_deadline(self):
        order = self.make_order(source_type=SalesOrder.SourceType.DEALER)
        vehicle = self.make_vehicle()
        order.allocate(vehicle)
        delivered_at = timezone.make_aware(datetime(2026, 8, 3, 10, 0))
        SalesOrder.objects.filter(pk=order.pk).update(
            status=SalesOrder.Status.DELIVERED_DOCS_PENDING,
            delivered_at=delivered_at,
        )
        VehicleInventory.objects.filter(pk=vehicle.pk).update(
            status=VehicleInventory.Status.DELIVERED
        )

        actions = self.build(order)

        self.assertEqual(actions.primary.key, "registration")
        self.assertEqual(actions.primary.tone, "primary")
        self.assertNotIn("2026/08/06", actions.primary.description)
        # 車行尾款的七個工作天期限改由首頁車行提醒處理，車行單不進統一撥款對帳（T-96）。
        self.assertNotIn("reconciliation", [action.key for action in actions.secondary])

    def test_refund_pending_suppresses_every_other_action_and_cancelled_is_quiet(self):
        order = self.make_order(subsidy=True)
        SalesOrder.objects.filter(pk=order.pk).update(
            status=SalesOrder.Status.CANCEL_REFUND_PENDING
        )

        refund = self.build(order)
        self.assertEqual(refund.primary.key, "refund")
        self.assertEqual(refund.secondary, ())

        SalesOrder.objects.filter(pk=order.pk).update(status=SalesOrder.Status.CANCELLED)
        self.assertIsNone(self.build(order))

    def test_only_supported_channels_enter_unified_reconciliation(self):
        store_cash = self.make_order()
        dealer_cash = self.make_order(source_type=SalesOrder.SourceType.DEALER)
        store_installment = self.make_order(payment_type=SalesOrder.PaymentType.INSTALLMENT)
        for order in (store_cash, dealer_cash, store_installment):
            SalesOrder.objects.filter(pk=order.pk).update(
                status=SalesOrder.Status.COMPLETED,
                delivered_at=timezone.now(),
                registration_completed_at=timezone.now(),
            )

        # 1.80.0：已交車沒有其他待辦時，提醒人員確認結案。
        self.assertEqual(self.build(store_cash).primary.key, "close")
        # T-96：車行單不做撥款對帳；系統建立的分期單要先在統一撥款對帳入帳。
        self.assertEqual(self.build(dealer_cash).primary.key, "close")
        self.assertEqual(self.build(store_installment).primary.key, "reconciliation")

        PaymentRecord.objects.filter(
            order=store_installment,
            system_key="installment_disbursement",
        ).update(confirmed=True)
        self.assertEqual(self.build(store_installment).primary.key, "close")
        SalesOrder.objects.filter(pk=store_installment.pk).update(closed_at=timezone.now())
        self.assertIsNone(self.build(store_installment))

    def test_order_detail_has_no_suggestion_block(self):
        # 使用者 2026-10-20：「目前無可配車輛／前往快速進車」「另外可處理」這類建議區塊全部移除；左側步驟仍標目前步驟。
        order = self.make_order()
        self.make_vehicle()
        self.client.force_login(self.user)

        response = self.client.get(reverse("order_detail", args=[order.pk]))

        self.assertEqual(response.status_code, 200)
        for marker in ("data-next-actions", "next-actions", "另外可處理", "next-actions.js"):
            self.assertNotIn(marker, order_form_text(response))
        self.assertContains(response, "目前步驟")
        self.assertFalse(Path("templates/sales/_next_actions.html").exists())
        self.assertFalse(Path("static/js/next-actions.js").exists())
        self.assertNotIn(".next-actions", Path("static/css/app.css").read_text(encoding="utf-8"))

    def test_no_stock_allocation_step_links_to_quick_intake(self):
        # 原本由建議卡帶去快速進車，移除後改在配車步驟的「沒有可售庫存」提示旁。
        order = self.make_order()
        self.client.force_login(self.user)
        response = self.client.get(f"{reverse('order_detail', args=[order.pk])}?tab=allocation")
        self.assertContains(response, "目前無符合的可售庫存")
        self.assertContains(response, f'href="{reverse("inventory_quick_create")}">前往快速進車</a>', html=False)
