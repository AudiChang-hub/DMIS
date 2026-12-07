"""T-445 使用說明改版：任務式說明首頁（依 admin／權限過濾）、最近的新功能依受眾過濾、首頁黑卡移除。"""
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from sales.access.models import ScreenAccessGrant, UserAccessState
from sales.help import BY_SLUG
from sales.help.tasks import TASKS, visible_tasks

DAILY = [task.title for task in TASKS if not task.admin]
ADMIN = [task.title for task in TASKS if task.admin]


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

    def test_recent_features_follow_the_release_audience(self):
        """「最近的新功能」只列看得到的「新增」：報表中心的新功能不給沒有報表權限的人看。"""
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="t445-pass"))
        admin_news = [item["version"] for item in self.client.get(reverse("user_guide")).context["news"]]
        self.assertEqual(admin_news, ["2.55.0", "2.54.0", "2.53.0"])
        self.client.force_login(staff_user("t445-staff", "orders"))
        page = self.client.get(reverse("user_guide"))
        versions = [item["version"] for item in page.context["news"]]
        self.assertTrue(versions)
        self.assertNotIn("2.55.0", versions)
        self.assertNotIn("2.53.0", versions)
        self.assertNotContains(page, "報表中心的月份堆疊圖")
        self.assertNotContains(page, "配件可以一次新增很多項")

    def test_dashboard_black_start_card_is_removed(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", password="t445-pass"))
        page = self.client.get(reverse("dashboard"))
        self.assertNotContains(page, "home-start-card")
        self.assertNotContains(page, "第一次用？")
