"""T-438：Host 不在 ALLOWED_HOSTS 時要回專案自己的 400 頁，不能變成 500。

CommonMiddleware 在 AuthenticationMiddleware 之前就丟出 DisallowedHost，
handler400 渲染錯誤頁時 request 還沒有 user；context processor 不能因此失敗。
"""

from django.test import TestCase, override_settings


@override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"])
class DisallowedHostErrorPageTests(TestCase):
    def setUp(self):
        self.client.raise_request_exception = False

    def test_disallowed_host_renders_project_400_page(self):
        response = self.client.get("/", HTTP_HOST="t438-not-allowed.example")

        self.assertEqual(response.status_code, 400)
        self.assertTemplateUsed(response, "errors/400.html")
        content = response.content.decode()
        self.assertIn("這次送出的資料無法讀取", content)
        self.assertNotIn("Traceback", content)
        self.assertNotIn("AttributeError", content)
