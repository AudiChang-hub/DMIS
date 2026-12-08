"""內部通知 outbox：交易提交後才建立系統內通知（Email 通道已於 T-476 移除）。"""
from django.db import IntegrityError, transaction
from django.utils import timezone


def order_recipients(order):
    """接單人與下單人（都是店內人員）。"""
    users = []
    for user in (getattr(order, "accepted_by", None), getattr(order, "submitted_by", None)):
        if user is None or not user.is_active or user in users:
            continue
        users.append(user)
    return users


def notify(event_key, order, title, body="", *, recipients=None, dedupe_suffix=""):
    """在交易提交後建立系統內通知；同一事件同一收件人只建立一次。"""
    users = list(recipients) if recipients is not None else order_recipients(order)
    if not users:
        return

    def create():
        from sales.models import Notification

        channel = Notification.Channel.IN_APP
        for user in users:
            key = f"{event_key}:{order.pk if order else 0}:{user.pk}:{channel}:{dedupe_suffix}"[:200]
            try:
                with transaction.atomic():
                    Notification.objects.create(
                        order=order, recipient=user, channel=channel, event_key=event_key, dedupe_key=key,
                        title=title[:160], body=body, status=Notification.Status.SENT, sent_at=timezone.now(),
                    )
            except IntegrityError:
                continue

    transaction.on_commit(create)
