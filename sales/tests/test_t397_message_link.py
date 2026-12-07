"""T-397 A-01：提示可帶一個選用的連結；只有交車完成傳「前往結案」，其他提示照舊只有文字。"""
from django.contrib.messages import constants
from django.contrib.messages.storage.base import Message
from django.test import TestCase
from django.urls import reverse
from django.utils.safestring import SafeData

from sales.services.order_steps import order_step_url
from sales.tests import test_order_steps as steps
from sales.views import _message_with_link
from sales.tests.order_form_page import order_form_text


class MessageWithLinkHelperTests(TestCase):
    def test_without_link_returns_the_same_plain_text(self):
        text = "已儲存。"
        self.assertIs(_message_with_link(text), text)
        self.assertIs(_message_with_link(text, None, "前往"), text)
        self.assertIs(_message_with_link(text, ""), text)
        self.assertNotIsInstance(_message_with_link(text), SafeData)

    def test_with_link_escapes_text_and_url(self):
        html = _message_with_link("A<b>", "/orders/1/?tab=closing&x=1#step-closing", "前往<結案>")
        self.assertIsInstance(html, SafeData)
        self.assertEqual(
            html,
            'A&lt;b&gt; <a class="message-link" href="/orders/1/?tab=closing&amp;x=1#step-closing">前往&lt;結案&gt;</a>',
        )
        # 走 Django 訊息儲存時，安全標記保留，頁面輸出連結而不是被跳脫的文字。
        self.assertIsInstance(str(Message(constants.SUCCESS, html)), SafeData)


class DeliveryMessageLinkTests(TestCase):
    setUp = steps.OrderStepTests.setUp
    make_order = steps.OrderStepTests.make_order
    delivery_payload = steps.OrderStepTests.delivery_payload
    registered_v2 = steps.OrderStepTests.registered_v2

    def test_delivery_complete_message_links_to_closing_step(self):
        order, _vehicle = self.registered_v2()
        self.client.force_login(self.user)
        payload = {**self.delivery_payload(), "balance-received_amount": "75000",
                   "balance-received_on": "2026-08-05", "balance-payment_method": "現金"}
        response = self.client.post(reverse("delivery_complete", args=[order.pk]), payload, follow=True)
        order.refresh_from_db()
        self.assertTrue(order.awaiting_close)
        url = order_step_url(order.pk, "closing")
        self.assertEqual(url, f"/orders/{order.pk}/?tab=closing#step-closing")
        self.assertContains(
            response,
            '<span class="message-text">車輛交付完成，訂單進入「已交車／待結案」；補助與文件處理完，'
            '再到「結案」按「確認結案」。 '  # T-401 A-09：交車後步驟名稱改「結案」
            f'<a class="message-link" href="{url}">前往結案</a></span>',
            html=False,
        )
        self.assertContains(response, 'class="message-link"', count=1)

    def test_message_without_link_renders_as_before(self):
        order, _vehicle = self.registered_v2()
        self.client.force_login(self.user)
        # 缺交付資料：走原本的錯誤提示，沒有傳連結。
        response = self.client.post(reverse("delivery_complete", args=[order.pk]), {}, follow=True)
        page = response.content.decode()
        start = page.index('<div class="message error" data-message-toast>')
        toast = page[start:page.index("</div>", start)]
        self.assertRegex(toast, r'^<div class="message error" data-message-toast>\s*<span class="message-text">交付未完成：[^<]+</span>\s*'
                                r'<button class="message-close" type="button" aria-label="關閉提示" data-message-close>×</button>\s*$')
        self.assertNotIn("message-link", order_form_text(page))
