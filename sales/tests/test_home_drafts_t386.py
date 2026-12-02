"""T-386：首頁「你有 N 張訂單還沒送出」卡片（只列自己帳號的草稿，admin 另看其他人的草稿數）。"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from sales.access.models import UserAccessState
from sales.models import OrderDraft, VehicleModel


class HomeDraftCardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.admin = user_model.objects.create_superuser("admin", password="test-only")
        cls.sales = user_model.objects.create_user("t386-sales-a", password="test-only")
        cls.colleague = user_model.objects.create_user("t386-sales-b", password="test-only")
        cls.viewer = user_model.objects.create_user("t386-viewer", password="test-only")
        UserAccessState.objects.create(user=cls.viewer, configured=True)  # 已設定權限但沒有建單權限
        cls.models = [
            VehicleModel.objects.create(brand="測試", name=f"T386 車型{index}", energy_type=VehicleModel.EnergyType.GAS,
                                        displacement_cc=125)
            for index in range(5)
        ]

    def draft(self, owner, name, *, minutes_ago, model=None, **extra):
        data = {"owner_name": name, **extra}
        if model is not None:
            data["vehicle_model"] = str(model.pk)
        draft = OrderDraft.objects.create(owner_account=owner, data=data, created_by=owner.username if owner else "")
        OrderDraft.objects.filter(pk=draft.pk).update(updated_at=timezone.now() - timedelta(minutes=minutes_ago))
        return draft

    def home(self, user):
        self.client.force_login(user)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        return response

    def test_no_drafts_renders_nothing(self):
        self.draft(self.colleague, "合成車主乙", minutes_ago=1)  # 只有別人的草稿
        response = self.home(self.sales)
        self.assertIsNone(response.context["home_drafts"])
        self.assertNotContains(response, "data-home-drafts")
        self.assertNotContains(response, "home-drafts__count")

    def test_own_count_top_three_order_and_continue_links(self):
        oldest = self.draft(self.sales, "合成車主一", minutes_ago=40, model=self.models[0])
        newest = self.draft(self.sales, "合成車主二", minutes_ago=1, model=self.models[1])
        middle = self.draft(self.sales, "合成車主三", minutes_ago=20)
        response = self.home(self.sales)
        card = response.context["home_drafts"]
        self.assertEqual(card["count"], 3)
        self.assertEqual([row["name"] for row in card["rows"]], ["合成車主二", "合成車主三", "合成車主一"])
        self.assertEqual([row["vehicle"] for row in card["rows"]],
                         [str(self.models[1]), "尚未選擇車型", str(self.models[0])])
        self.assertContains(response, 'data-home-drafts')
        self.assertContains(response, '你有 <strong class="home-drafts__count">3</strong> 張訂單還沒送出', html=False)
        for draft in (oldest, newest, middle):
            self.assertContains(response, f'href="{reverse("order_create")}?draft={draft.pk}"')
        text = response.content.decode()
        self.assertLess(text.index("合成車主二"), text.index("合成車主三"))
        self.assertLess(text.index("合成車主三"), text.index("合成車主一"))
        self.assertNotContains(response, "home-drafts__all")  # 3 張以內不出現

    def test_more_than_three_shows_all_drafts_link_and_only_latest_three(self):
        for index in range(5):
            self.draft(self.sales, f"合成車主{index}", minutes_ago=index * 10, model=self.models[index])
        response = self.home(self.sales)
        card = response.context["home_drafts"]
        self.assertEqual(card["count"], 5)
        self.assertEqual([row["name"] for row in card["rows"]], ["合成車主0", "合成車主1", "合成車主2"])
        self.assertNotContains(response, "合成車主3")
        self.assertContains(response, f'<a class="home-drafts__all" href="{reverse("order_list")}?drafts=1#drafts">看全部草稿')

    def test_other_accounts_drafts_never_listed_and_non_admin_sees_no_other_count(self):
        self.draft(self.sales, "合成車主自己", minutes_ago=5)
        self.draft(self.colleague, "合成車主同事", minutes_ago=1)
        self.draft(None, "合成車主無帳號", minutes_ago=2)
        response = self.home(self.sales)
        self.assertEqual(response.context["home_drafts"]["count"], 1)
        self.assertEqual(response.context["home_drafts"]["others_count"], 0)
        self.assertContains(response, "合成車主自己")
        self.assertNotContains(response, "合成車主同事")
        self.assertNotContains(response, "合成車主無帳號")
        self.assertNotContains(response, "data-home-drafts-others")

    def test_admin_sees_other_accounts_draft_count(self):
        self.draft(self.admin, "合成車主管理", minutes_ago=3)
        self.draft(self.sales, "合成車主甲", minutes_ago=1)
        self.draft(self.colleague, "合成車主乙", minutes_ago=2)
        response = self.home(self.admin)
        card = response.context["home_drafts"]
        self.assertEqual((card["count"], card["others_count"]), (1, 2))
        self.assertEqual([row["name"] for row in card["rows"]], ["合成車主管理"])
        self.assertContains(response, "其他人還有 2 張草稿</a>")
        self.assertContains(response, f'href="{reverse("order_list")}?drafts=1#drafts" data-home-drafts-others')
        self.assertNotContains(response, "合成車主甲")
        # 位置：在「待刪除審核」卡片之前。
        text = response.content.decode()
        self.assertLess(text.index("data-home-drafts"), text.index("待刪除審核"))

    def test_admin_without_other_drafts_hides_other_count(self):
        self.draft(self.admin, "合成車主管理", minutes_ago=3)
        response = self.home(self.admin)
        self.assertEqual(response.context["home_drafts"]["others_count"], 0)
        self.assertNotContains(response, "data-home-drafts-others")

    def test_account_without_order_create_sees_no_card(self):
        self.draft(self.viewer, "合成車主檢視", minutes_ago=1)
        response = self.home(self.viewer)
        self.assertIsNone(response.context["home_drafts"])
        self.assertNotContains(response, "data-home-drafts")
        self.assertNotContains(response, "合成車主檢視")

    def test_reception_draft_continues_through_order_start(self):
        draft = self.draft(self.sales, "合成接待車主", minutes_ago=1, _reception=True)
        response = self.home(self.sales)
        self.assertContains(response, f'href="{reverse("order_start")}?draft={draft.pk}"')

    def test_missing_vehicle_model_label(self):
        gone = VehicleModel.objects.create(brand="測試", name="T386 已刪車型", energy_type=VehicleModel.EnergyType.GAS,
                                           displacement_cc=125)
        self.draft(self.sales, "合成車主舊車型", minutes_ago=1, model=gone)
        gone.delete()
        response = self.home(self.sales)
        self.assertEqual(response.context["home_drafts"]["rows"][0]["vehicle"], "原車型已不存在")

    def test_vehicle_names_fetched_in_one_query(self):
        self.draft(self.sales, "合成車主單張", minutes_ago=1, model=self.models[0])
        self.client.force_login(self.sales)
        with CaptureQueriesContext(connection) as one:
            self.client.get(reverse("dashboard"))
        for index in range(1, 5):
            self.draft(self.sales, f"合成車主多張{index}", minutes_ago=index + 1, model=self.models[index])
        with CaptureQueriesContext(connection) as many:
            response = self.client.get(reverse("dashboard"))
        self.assertEqual(len(response.context["home_drafts"]["rows"]), 3)
        self.assertEqual(len(many), len(one))
        vehicle_queries = [query["sql"] for query in many.captured_queries if '"sales_vehiclemodel"' in query["sql"]]
        self.assertEqual(len(vehicle_queries), 1, vehicle_queries)

    # 使用者 2026-12-02 追加：admin 自己沒有草稿、其他人有時，顯示只有「其他人還有 N 張草稿」的精簡卡片。
    def test_admin_without_own_drafts_sees_compact_other_count_card(self):
        self.draft(self.sales, "合成車主甲", minutes_ago=1)
        self.draft(self.colleague, "合成車主乙", minutes_ago=2)
        self.draft(None, "合成車主無帳號", minutes_ago=3)
        response = self.home(self.admin)
        card = response.context["home_drafts"]
        self.assertEqual((card["count"], card["others_count"], card["rows"]), (0, 3, []))
        self.assertContains(response, "data-home-drafts-compact")
        self.assertContains(response, '其他人還有 <strong class="home-drafts__count">3</strong> 張草稿')
        self.assertContains(response, f'href="{reverse("order_list")}?drafts=1#drafts" data-home-drafts-others')
        self.assertNotContains(response, 'class="home-drafts__list"')
        self.assertNotContains(response, "home-drafts__row")
        self.assertNotContains(response, "張訂單還沒送出</h2>")
        self.assertNotContains(response, "合成車主甲")
        text = response.content.decode()
        self.assertLess(text.index("data-home-drafts-compact"), text.index("待刪除審核"))

    def test_admin_without_any_drafts_renders_nothing(self):
        response = self.home(self.admin)
        self.assertIsNone(response.context["home_drafts"])
        self.assertNotContains(response, "data-home-drafts")

    def test_non_admin_with_only_other_drafts_still_renders_nothing(self):
        self.draft(self.colleague, "合成車主乙", minutes_ago=1)
        self.draft(self.admin, "合成車主管理", minutes_ago=2)
        response = self.home(self.sales)
        self.assertIsNone(response.context["home_drafts"])
        self.assertNotContains(response, "data-home-drafts")

    def test_admin_with_own_drafts_keeps_full_card(self):
        self.draft(self.admin, "合成車主管理", minutes_ago=1)
        self.draft(self.sales, "合成車主甲", minutes_ago=2)
        response = self.home(self.admin)
        self.assertContains(response, "data-home-drafts>")
        self.assertNotContains(response, "data-home-drafts-compact")
