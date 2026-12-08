"""T-445 使用說明改版：任務式說明首頁（依 admin／權限過濾）、最近的新功能依受眾過濾、首頁黑卡移除、
HelpSeen 看過紀錄與首頁 3 步導覽（非 admin 沒看過才自動跑）。"""
import json
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.help import BY_SLUG
from sales.help.tasks import TASKS, visible_tasks
from sales.help.tour import SEEN_KEYS, TOUR_KEY
from sales.models import HelpSeen

DAILY = [task.title for task in TASKS if not task.admin]
ADMIN = [task.title for task in TASKS if task.admin]

# 「最近的新功能」受眾過濾用的固定假版本（不是正式版本歷程），規則格式同 audience_content.RELEASE_RULES。
FAKE_RELEASES = (
    {"version": "9.4.0", "date": "2099-01-04", "title": "假版本 9.4.0", "changes": (
        {"kind": "新增", "items": ("訂單列表的假新功能。", "所有人都看得到的假新功能。")},
        {"kind": "改善", "items": ("訂單列表的假改善。",)},
    )},
    {"version": "9.3.0", "date": "2099-01-03", "title": "假版本 9.3.0", "changes": (
        {"kind": "新增", "items": ("報表中心的月份堆疊圖：假說明。",)},
    )},
    {"version": "9.2.0", "date": "2099-01-02", "title": "假版本 9.2.0", "changes": (
        {"kind": "改善", "items": ("所有人都看得到的假改善，不是「新增」。",)},
    )},
    {"version": "9.1.0", "date": "2099-01-01", "title": "假版本 9.1.0", "changes": (
        {"kind": "新增", "items": ("配件可以一次新增很多項：假說明。",)},
    )},
    {"version": "9.0.0", "date": "2099-01-01", "title": "假版本 9.0.0", "changes": (
        {"kind": "新增", "items": ("所有人都看得到的舊的假新功能。",)},
    )},
)
FAKE_RELEASE_RULES = {
    ("9.4.0", "新增"): [("order_list", "internal"), ()],
    ("9.4.0", "改善"): [("order_list", "internal")],
    ("9.3.0", "新增"): [("report_center", "internal")],
    ("9.2.0", "改善"): [()],
    ("9.1.0", "新增"): [("accessory_product_list", "internal")],
    ("9.0.0", "新增"): [()],
}


def staff_user(username, *screens):
    user = get_user_model().objects.create_user(username, password="t445-pass")
    UserAccessState.objects.update_or_create(user=user, defaults={"configured": True})
    for key in screens:
        ScreenAccessGrant.objects.create(user=user, screen_key=key, view=True, operate=True)
    return user


class StubPolicy:
    def __init__(self, routes, root=False):
        self.routes, self.root = set(routes), root

    def route(self, name, *args, **kwargs):
        return name in self.routes


class TaskDataTests(SimpleTestCase):
    def test_seven_daily_tasks_and_three_admin_tasks_point_to_real_articles(self):
        self.assertEqual(len(DAILY), 7)
        self.assertEqual(len(ADMIN), 3)
        for task in TASKS:
            with self.subTest(task=task.key):
                self.assertTrue(task.steps)
                self.assertTrue(all(slug in BY_SLUG for slug in task.steps))
                reverse(task.open_route)

    def test_month_end_is_only_the_dealer_volume_bonus(self):
        """使用者決定：店裡月底只看車行台數獎金（給付頁手動結算），不寫成撥款對帳的月結流程。"""
        task = next(task for task in TASKS if task.key == "month-end")
        self.assertEqual(task.steps, ("dealer-payouts",))
        self.assertEqual(task.open_route, "dealer_payout_list")
        self.assertIn("台數獎金", task.title)
        self.assertNotIn("對帳", task.title + task.lead)

    def test_card_hidden_without_route_permission_or_any_visible_article(self):
        titles = {slug: slug for slug in BY_SLUG}
        everything = {task.requires or task.open_route for task in TASKS} | {task.open_route for task in TASKS}
        daily, admin = visible_tasks(StubPolicy(everything), titles)
        self.assertEqual([row["task"].title for row in daily], DAILY)
        self.assertEqual(admin, [])  # 非 admin 看不到管理者的事
        # 沒有給付頁權限：「月底」整張卡不顯示
        daily, _ = visible_tasks(StubPolicy(everything - {"dealer_payout_list"}), titles)
        self.assertNotIn("month-end", [row["task"].key for row in daily])
        # 有路由權限、但文章一篇都看不到：整張卡也不顯示
        daily, _ = visible_tasks(StubPolicy(everything), {slug: slug for slug in titles if slug != "inventory"})
        self.assertNotIn("stock", [row["task"].key for row in daily])
        # 部分文章看不到：卡片照樣顯示，只列看得到的
        daily, _ = visible_tasks(StubPolicy(everything), {slug: slug for slug in titles if slug != "subsidy"})
        paperwork = next(row for row in daily if row["task"].key == "paperwork")
        self.assertNotIn("subsidy", [link["slug"] for link in paperwork["links"]])

    def test_admin_sees_admin_tasks(self):
        titles = {slug: slug for slug in BY_SLUG}
        routes = {task.requires or task.open_route for task in TASKS} | {task.open_route for task in TASKS}
        _, admin = visible_tasks(StubPolicy(routes, root=True), titles)
        self.assertEqual([row["task"].title for row in admin], ADMIN)


class HelpHomeTests(TestCase):
    def test_admin_home_lists_daily_and_admin_tasks(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="t445-pass"))
        page = self.client.get(reverse("user_guide"))
        for title in DAILY + ADMIN:
            self.assertContains(page, title)
        self.assertContains(page, "管理者的事")
        self.assertContains(page, "只有 admin 看得到")
        self.assertContains(page, f'href="{reverse("dealer_payout_list")}"')

    def test_staff_home_hides_admin_tasks_and_cards_without_permission(self):
        self.client.force_login(staff_user("t445-orders", "orders"))
        page = self.client.get(reverse("user_guide"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "車到了：配車、領牌、交車")
        self.assertNotContains(page, "管理者的事")
        for title in ADMIN + ["月底：結算車行台數獎金", "進車、調車、盤點"]:
            self.assertNotContains(page, title)
        self.assertNotContains(page, f'href="{reverse("dealer_payout_list")}"')

    @patch("sales.services.audience_content.RELEASE_RULES", FAKE_RELEASE_RULES)
    @patch("sales.services.audience_content.RELEASES", FAKE_RELEASES)
    def test_recent_features_follow_the_release_audience(self):
        """「最近的新功能」只列看得到的「新增」：報表中心的新功能不給沒有報表權限的人看。

        用固定的假版本資料（FAKE_RELEASES）驗受眾過濾，不依賴正式版本歷程：每發一個 MINOR 版不會再壞。"""
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="t445-pass"))
        admin_news = [item["version"] for item in self.client.get(reverse("user_guide")).context["news"]]
        self.assertEqual(admin_news, ["9.4.0", "9.4.0", "9.3.0"])
        self.client.force_login(staff_user("t445-staff", "orders"))
        page = self.client.get(reverse("user_guide"))
        versions = [item["version"] for item in page.context["news"]]
        self.assertTrue(versions)
        self.assertNotIn("9.3.0", versions)  # 報表中心的新功能
        self.assertNotIn("9.1.0", versions)  # 配件的新功能
        self.assertNotContains(page, "報表中心的月份堆疊圖")
        self.assertNotContains(page, "配件可以一次新增很多項")
        # 看得到的照樣列出：跳過看不到的版本、也跳過沒有「新增」的版本，補到 3 則
        self.assertEqual(versions, ["9.4.0", "9.4.0", "9.0.0"])

    def test_dashboard_black_start_card_is_removed(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="t445-pass"))
        page = self.client.get(reverse("dashboard"))
        self.assertNotContains(page, "home-start-card")
        self.assertNotContains(page, "第一次用？")


class HelpSeenEndpointTests(TestCase):
    def setUp(self):
        self.url = reverse("help_seen")
        self.user = staff_user("t445-seen", "orders")

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.post(self.url, {"key": TOUR_KEY})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])
        self.assertFalse(HelpSeen.objects.exists())

    def test_unknown_key_is_rejected(self):
        self.client.force_login(self.user)
        for key in ("", "no-such-tour", TOUR_KEY + " ", "x" * 200):
            with self.subTest(key=key):
                self.assertEqual(self.client.post(self.url, {"key": key}).status_code, 400)
        self.assertFalse(HelpSeen.objects.exists())

    def test_get_is_not_allowed(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url, {"key": TOUR_KEY}).status_code, 405)

    def test_repeated_posts_keep_one_row(self):
        self.client.force_login(self.user)
        for _ in range(3):
            response = self.client.post(self.url, {"key": TOUR_KEY})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"ok": True, "key": TOUR_KEY})
        self.assertEqual(HelpSeen.objects.filter(user=self.user, key=TOUR_KEY).count(), 1)

    def test_only_writes_the_logged_in_users_own_record(self):
        other = staff_user("t445-other", "orders")
        self.client.force_login(self.user)
        self.client.post(self.url, {"key": TOUR_KEY, "user": other.pk, "user_id": other.pk})
        self.assertEqual(list(HelpSeen.objects.values_list("user_id", flat=True)), [self.user.pk])

    def test_csrf_is_enforced(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url, {"key": TOUR_KEY}).status_code, 403)
        self.assertFalse(HelpSeen.objects.exists())


def tour_data(page):
    body = page.content.decode()
    if 'id="help-tour-data"' not in body:
        return None
    return json.loads(body.split('id="help-tour-data" type="application/json">', 1)[1].split("</script>", 1)[0])


class DashboardTourTests(TestCase):
    def test_staff_who_has_not_seen_it_gets_the_tour(self):
        self.client.force_login(staff_user("t445-new", "orders", "order_intake"))
        page = self.client.get(reverse("dashboard"))
        data = tour_data(page)
        self.assertIsNotNone(data)
        self.assertEqual(data["key"], TOUR_KEY)
        self.assertEqual(data["seenUrl"], reverse("help_seen"))
        self.assertEqual([step["key"] for step in data["steps"]], ["order", "orders", "help"])
        self.assertContains(page, "js/help-tour.js")
        self.assertContains(page, 'aria-labelledby="help-tour-title"')
        body = page.content.decode()
        # DOM 順序：導覽在首頁開頭內容之後、常用功能之前，鍵盤到得了
        self.assertLess(body.index("home-hero"), body.index("data-help-tour"))
        self.assertLess(body.index("data-help-tour"), body.index("home-favorites"))

    def test_staff_who_has_seen_it_does_not_get_it_again(self):
        user = staff_user("t445-seen-before", "orders")
        HelpSeen.objects.create(user=user, key=TOUR_KEY)
        self.client.force_login(user)
        page = self.client.get(reverse("dashboard"))
        self.assertIsNone(tour_data(page))
        self.assertNotContains(page, "data-help-tour")
        # 說明首頁「重新開始導覽」帶 ?tour=1 仍可以再看
        self.assertIsNotNone(tour_data(self.client.get(reverse("dashboard"), {"tour": "1"})))

    def test_seen_via_endpoint_stops_the_autostart(self):
        user = staff_user("t445-flow", "orders")
        self.client.force_login(user)
        self.assertIsNotNone(tour_data(self.client.get(reverse("dashboard"))))
        self.client.post(reverse("help_seen"), {"key": TOUR_KEY})
        self.assertIsNone(tour_data(self.client.get(reverse("dashboard"))))

    def test_steps_without_permission_are_dropped(self):
        self.client.force_login(staff_user("t445-orders-only", "orders"))
        keys = [step["key"] for step in tour_data(self.client.get(reverse("dashboard")))["steps"]]
        self.assertNotIn("order", keys)
        self.assertIn("help", keys)

    def test_admin_never_gets_the_tour_automatically(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="t445-pass"))
        page = self.client.get(reverse("dashboard"))
        self.assertIsNone(tour_data(page))
        self.assertNotContains(page, "help-tour.js")
        self.assertFalse(HelpSeen.objects.exists())
        self.assertIsNotNone(tour_data(self.client.get(reverse("dashboard"), {"tour": "1"})))

    def test_tour_only_on_the_dashboard(self):
        self.client.force_login(staff_user("t445-elsewhere", "orders"))
        for route in ("order_list", "user_guide"):
            with self.subTest(route=route):
                self.assertNotContains(self.client.get(reverse(route)), "help-tour.js")

    def test_help_home_offers_restart_without_a_crawlable_link(self):
        self.client.force_login(staff_user("t445-restart", "orders"))
        page = self.client.get(reverse("user_guide"))
        self.assertContains(page, "重新開始導覽")
        self.assertContains(page, f'action="{reverse("dashboard")}"')
        self.assertContains(page, 'name="tour" value="1"')
        self.assertNotContains(page, "?tour=1")


class TourAssetTests(SimpleTestCase):
    def test_script_handles_escape_focus_and_reduced_motion(self):
        script = (Path(settings.BASE_DIR) / "static" / "js" / "help-tour.js").read_text(encoding="utf-8")
        css = (Path(settings.BASE_DIR) / "static" / "css" / "help-tour.css").read_text(encoding="utf-8")
        self.assertIn("showModal", script)
        self.assertIn('addEventListener("cancel"', script)  # Esc＝略過
        self.assertIn('event.key !== "Tab"', script)  # Tab 在框內循環
        self.assertIn("returnFocus", script)  # 關閉後焦點回原處
        self.assertNotIn("localStorage", script)  # 看過記在伺服器（A 案）
        self.assertIn("prefers-reduced-motion: reduce", css)

    def test_seen_keys_only_contain_the_tour(self):
        self.assertEqual(SEEN_KEYS, {TOUR_KEY})
