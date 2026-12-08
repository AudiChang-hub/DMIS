from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse

from sales.models import Notification, SalesOrder
from sales.services.notifications import notify
from sales.tests import test_order_lifecycle as lifecycle


class NotificationTests(TestCase):
    setUp = lifecycle.OrderLifecycleTests.setUp
    make_order = lifecycle.OrderLifecycleTests.make_order
    confirm_deposit = lifecycle.OrderLifecycleTests.confirm_deposit

    def prepared_order(self, email=""):
        self.user.email = email
        self.user.save()
        order, _vehicle = self.make_order()
        SalesOrder.objects.filter(pk=order.pk).update(accepted_by=self.user)
        order.refresh_from_db()
        return order

    def test_cancellation_notifies_after_commit_once(self):
        order = self.prepared_order()
        self.confirm_deposit(order)
        with self.captureOnCommitCallbacks(execute=True):
            order.request_cancellation("測試", "客戶取消")
        inbox = Notification.objects.filter(recipient=self.user, channel="in_app")
        self.assertEqual(inbox.count(), 1)
        self.assertIn("待退款結算", inbox.get().title)
        with self.captureOnCommitCallbacks(execute=True):
            notify("cancellation_refund_pending", order, "重複", dedupe_suffix=inbox.get().dedupe_key.split(":")[-1])
        self.assertEqual(inbox.count(), 1)
        self.client.force_login(self.user)
        page = self.client.get(reverse("notification_list"))
        self.assertContains(page, "待退款結算")
        self.client.post(reverse("notification_list"))
        self.assertFalse(inbox.filter(read_at__isnull=True).exists())

    def test_recipient_with_email_only_gets_in_app_notification(self):
        """T-476：Email 通道已移除；收件人有 email 也只建系統內通知，不寄信，通知頁不再有 Email 區塊。"""
        order = self.prepared_order(email="staff@example.test")
        with self.captureOnCommitCallbacks(execute=True):
            notify("test_event", order, "測試通知")
        notices = Notification.objects.filter(recipient=self.user)
        self.assertEqual(list(notices.values_list("channel", "status")),
                         [(Notification.Channel.IN_APP, Notification.Status.SENT)])
        self.assertFalse(Notification.objects.filter(channel=Notification.Channel.EMAIL).exists())
        self.assertEqual(len(mail.outbox), 0)
        admin = get_user_model().objects.create_superuser("notice-admin", email="admin@example.test",
                                                          password="Test-Only-123")
        self.client.force_login(admin)
        page = self.client.get(reverse("notification_list"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Email 發送狀況")
        self.assertNotContains(page, 'value="resend"')
