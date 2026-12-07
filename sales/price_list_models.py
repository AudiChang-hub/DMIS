"""每月價格表分發清單與明細（T-405 9-10 從 sales/models.py 原樣搬出）。

sales/models.py 檔尾 re-export，既有的 from sales.models import 照用；app_label 仍是 sales，類別名稱、db_table、Meta 都沒變，不產生 migration。
基底 TimeStampedModel、外鍵對象 SalesSource 從 sales.models import，和檔尾 re-export 互相 import：Django 一定先載入 sales.models，本檔在它檔尾（這些名稱都已定義後）才被載入，所以可行；程式請照舊從 sales.models import，不要直接先 import 本檔。
"""
from django.conf import settings
from django.db import models
from django.db.models import Q

from .models import SalesSource, TimeStampedModel


class PriceListDistributionMonth(TimeStampedModel):
    month = models.DateField("分發月份", unique=True, help_text="固定儲存該月 1 日。")
    generated_by = models.CharField("建立方式", max_length=80, blank=True)
    assignment_confirmed_at = models.DateTimeField("分工確認時間", blank=True, null=True)
    assignment_confirmed_by = models.CharField("分工確認人員", max_length=150, blank=True)

    class Meta:
        ordering = ["-month"]
        verbose_name = "每月價格表分發清單"
        verbose_name_plural = "每月價格表分發清單"

    def __str__(self):
        return f"{self.month:%Y 年 %m 月}價格表分發"


class PriceListDistributionItem(TimeStampedModel):
    distribution = models.ForeignKey(
        PriceListDistributionMonth,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="分發月份",
    )
    dealer = models.ForeignKey(
        SalesSource,
        on_delete=models.SET_NULL,
        related_name="price_list_distribution_items",
        verbose_name="車行",
        blank=True,
        null=True,
    )
    dealer_name = models.CharField("車行名稱快照", max_length=120)
    city = models.CharField("縣市快照", max_length=20, blank=True)
    district = models.CharField("行政區快照", max_length=20, blank=True)
    address = models.CharField("地址快照", max_length=250, blank=True)
    contact_phone = models.CharField("聯絡電話快照", max_length=50, blank=True)
    requires_sym = models.BooleanField("提供三陽價格表", default=False)
    requires_suzuki = models.BooleanField("提供台鈴價格表", default=False)
    sym_exclusive = models.BooleanField("三陽專銷", default=False)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="assigned_price_list_distribution_items",
        verbose_name="當月負責人",
        blank=True,
        null=True,
    )
    assigned_to_name = models.CharField("負責人名稱快照", max_length=150, blank=True)
    visit_order = models.PositiveIntegerField("拜訪順序", default=0)
    completed = models.BooleanField("已完成", default=False)
    completed_at = models.DateTimeField("完成時間", blank=True, null=True)
    completed_by = models.CharField("完成人員", max_length=150, blank=True)
    note = models.TextField("當月備註", blank=True)

    class Meta:
        ordering = ["city", "district", "dealer_name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["distribution", "dealer"],
                condition=Q(dealer__isnull=False),
                name="unique_price_list_month_dealer",
            )
        ]
        indexes = [
            models.Index(
                fields=["distribution", "completed", "city", "district"],
                name="price_dist_month_status_idx",
            ),
            models.Index(
                fields=["distribution", "assigned_to", "visit_order"],
                name="price_dist_owner_order_idx",
            ),
        ]
        verbose_name = "每月價格表分發明細"
        verbose_name_plural = "每月價格表分發明細"

    def __str__(self):
        return f"{self.distribution.month:%Y/%m}／{self.dealer_name}"
