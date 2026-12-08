"""T-472：整頁 500、共用失敗提示載入順序與使用說明，跟上 T-461 的「程式錯誤重試沒用」說法。"""
import re
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from sales.help.articles import ARTICLES


class ServerErrorPageTests(TestCase):
    def render(self, request_id="7F3A2C9D1B0E"):
        from sales.views import server_error

        request = RequestFactory().get("/")
        request.user = get_user_model().objects.create_user("t472-staff", password="test-only")
        request.request_id = request_id
        return server_error(request)

    def test_500_page_says_retry_will_not_help_and_shows_request_id_with_server_time(self):
        response = self.render()
        html = response.content.decode()
        self.assertEqual(response.status_code, 500)
        self.assertIn("<h1>系統出錯，這個動作沒有完成</h1>", html)
        self.assertIn("重新送出或等待都不會好", html)
        self.assertIn("沒存到的先記下來，再通知管理員", html)
        # 錯誤頁是獨立一塊，保留「查修編號：X」，後面帶伺服器時間（月/日 時:分）
        self.assertRegex(html, r"查修編號：<strong>7F3A2C9D1B0E</strong>（\d{2}/\d{2} \d{2}:\d{2}）")
        self.assertIn("通知管理員時，請附上這組編號和時間。", html)
        self.assertNotIn("稍後", html.split('class="card error-page"', 1)[1])
        # 建立訂單時草稿仍保留的提示不變
        self.assertIn("若你正在建立訂單，已完成的自動草稿仍會保留，不需要重新填寫。", html)

    def test_500_page_without_request_id_hides_reference_block(self):
        html = self.render(request_id="").content.decode()
        self.assertNotIn("support-reference", html)


class SharedFailureScriptTests(TestCase):
    def test_request_failure_script_loads_before_every_page_script(self):
        base = Path("templates/base.html").read_text(encoding="utf-8")
        shared = base.index("js/request-failure.js")
        self.assertLess(shared, base.index("{% block head %}"))
        self.assertLess(shared, base.index("{% block scripts %}"))

    def test_no_wait_and_retry_wording_left_for_server_errors(self):
        for path in ("static/js/inplace-regions.js", "static/js/document-upload-progress.js"):
            text = Path(path).read_text(encoding="utf-8")
            self.assertNotIn("請稍後再試", text, path)


class TroubleshootingArticleTests(TestCase):
    def test_first_step_matches_new_messages(self):
        article = next(item for item in ARTICLES if item.slug == "troubleshooting")
        first = article.steps[0].text
        self.assertIn("出現「系統出錯」或「重試或等待都不會好」", first)
        self.assertIn("出現「系統正在更新或暫時連不上」：等 1 分鐘", first)
        self.assertIn("每 15 秒自動補存", first)
        self.assertNotIn("稍後再試", first)
        manual = Path("docs/USER_MANUAL.md").read_text(encoding="utf-8")
        self.assertIn(re.sub(r"\s+", " ", first), re.sub(r"\s+", " ", manual))
