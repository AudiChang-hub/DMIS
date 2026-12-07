"""帳號安全設定與帳號異動紀錄（T-405 9-10 從 sales/models.py 原樣搬出）。

sales/models.py 檔尾 re-export，既有的 from sales.models import 照用；app_label 仍是 sales，類別名稱、db_table、Meta 都沒變，不產生 migration。
基底 TimeStampedModel 從 sales.models import，和檔尾 re-export 互相 import：Django 一定先載入 sales.models，本檔在它檔尾（這些名稱都已定義後）才被載入，所以可行；程式請照舊從 sales.models import，不要直接先 import 本檔。
"""
from django.conf import settings
from django.db import models

from .models import TimeStampedModel


class UserSecurityProfile(TimeStampedModel):
    """保存登入安全狀態；不保存任何明碼密碼。"""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="security_profile",
        verbose_name="使用者",
    )
    must_change_password = models.BooleanField("下次登入須變更密碼", default=False)
    password_changed_at = models.DateTimeField("密碼變更時間", blank=True, null=True)

    class Meta:
        verbose_name = "使用者安全設定"
        verbose_name_plural = "使用者安全設定"

    def __str__(self):
        return self.user.get_username()


class UserAccountAuditLog(TimeStampedModel):
    class Action(models.TextChoices):
        CREATE = "create", "建立帳號"
        UPDATE = "update", "修改帳號"
        ACTIVATE = "activate", "啟用帳號"
        DEACTIVATE = "deactivate", "停用帳號"
        RESET_PASSWORD = "reset_password", "重設密碼"
        CHANGE_PASSWORD = "change_password", "使用者變更密碼"
        GRANT_ADMIN = "grant_admin", "授予管理者"
        REVOKE_ADMIN = "revoke_admin", "移除管理者"
        DELETE_DRAFT = "delete_draft", "刪除草稿"

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="account_actions_performed",
        verbose_name="操作人",
    )
    target = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="account_actions_received",
        verbose_name="對象",
    )
    target_username = models.CharField("帳號快照", max_length=150)
    action = models.CharField("動作", max_length=30, choices=Action.choices)
    description = models.CharField("說明", max_length=500)
    metadata = models.JSONField("變更摘要", default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "帳號異動紀錄"
        verbose_name_plural = "帳號異動紀錄"
        indexes = [
            models.Index(fields=["target", "-created_at"]),
            models.Index(fields=["actor", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.get_action_display()}－{self.target_username}"
