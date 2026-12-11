import contextlib
import contextvars
import uuid
import re
import unicodedata
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models, transaction
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from .themes import DEFAULT_THEME, THEME_CHOICES


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="建立時間")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新時間")

    class Meta:
        abstract = True


class SystemAnnouncement(TimeStampedModel):
    title = models.CharField("標題", max_length=160)
    body = models.TextField("內容", max_length=10000)
    published = models.BooleanField("發布", default=False)
    pinned = models.BooleanField("置頂", default=False)
    starts_at = models.DateTimeField("開始顯示時間", default=timezone.now)
    ends_at = models.DateTimeField("結束顯示時間", null=True, blank=True)
    version = models.PositiveIntegerField(default=1, editable=False)
    updated_by = models.CharField("修改人", max_length=150, blank=True)
    audience = models.CharField("顯示對象", max_length=20, default="all", choices=[("all", "所有人員"), ("internal", "店內人員"), ("selected", "指定人員")])
    recipients = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="targeted_announcements", verbose_name="指定人員")
    archived_at = models.DateTimeField("封存時間", null=True, blank=True)
    deleted_at = models.DateTimeField("刪除時間", null=True, blank=True)

    class Meta:
        ordering = ("-pinned", "-starts_at", "-pk")
        constraints = [models.CheckConstraint(
            condition=Q(ends_at__isnull=True) | Q(ends_at__gt=models.F("starts_at")),
            name="announcement_valid_window",
        )]

    def clean(self):
        if self.ends_at and self.starts_at and self.ends_at <= self.starts_at:
            raise ValidationError({"ends_at": "結束時間必須晚於開始時間。"})

    @classmethod
    def visible(cls, now=None, user=None):
        now = now or timezone.now()
        rows = cls.objects.filter(published=True, starts_at__lte=now, archived_at__isnull=True, deleted_at__isnull=True).filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now))
        if user is None:
            return rows.filter(audience="all")
        audience = Q(audience__in=["all", "internal"]) | Q(audience="selected", recipients=user)
        return rows.filter(audience).distinct()

    @property
    def display_status(self):
        now = timezone.now()
        if self.deleted_at:
            return "已刪除"
        if self.archived_at:
            return "已封存"
        if not self.published:
            return "未發布"
        if self.starts_at > now:
            return "預約發布"
        if self.ends_at and self.ends_at <= now:
            return "已結束"
        return "顯示中"


class AnnouncementImage(models.Model):
    announcement = models.ForeignKey(SystemAnnouncement, on_delete=models.PROTECT, related_name="images")
    image = models.ImageField(upload_to="announcements/%Y/%m/")
    removed = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("position", "pk")


class AnnouncementAttachment(models.Model):
    announcement = models.ForeignKey(SystemAnnouncement, on_delete=models.PROTECT, related_name="attachments")
    file = models.FileField(upload_to="announcements/attachments/%Y/%m/")
    name = models.CharField(max_length=255)
    removed = models.BooleanField(default=False)


class SystemAnnouncementRevision(models.Model):
    announcement = models.ForeignKey(SystemAnnouncement, on_delete=models.PROTECT, related_name="revisions")
    version = models.PositiveIntegerField()
    content = models.JSONField()
    actor_name = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-version",)
        constraints = [models.UniqueConstraint(fields=("announcement", "version"), name="announcement_unique_revision")]


class ReleasePublication(models.Model):
    version = models.CharField("正式版號", max_length=30, unique=True)
    published_at = models.DateTimeField("首次成功發布時間", default=timezone.now, editable=False)


class SiteTextOverride(TimeStampedModel):
    key = models.CharField(max_length=180, unique=True)
    text = models.TextField(max_length=10000)
    version = models.PositiveIntegerField(default=1)
    updated_by = models.CharField(max_length=150)


class SystemSetting(TimeStampedModel):
    """admin 可隨時調整的系統規則（例如優先配車月數）；讀取走 services/system_settings.py。"""
    key = models.CharField(max_length=80, unique=True)
    value = models.CharField(max_length=255)
    updated_by = models.CharField(max_length=150, blank=True)


class SystemSettingChange(models.Model):
    key = models.CharField(max_length=80, db_index=True)
    before = models.CharField(max_length=255, blank=True)
    after = models.CharField(max_length=255)
    actor = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]


class SiteTextRevision(models.Model):
    key = models.CharField(max_length=180, db_index=True)
    before = models.TextField(blank=True)
    after = models.TextField(blank=True)
    actor = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]


class GiftDistribution(TimeStampedModel):
    title = models.CharField("活動名稱", max_length=150)
    scheduled_on = models.DateField("預計送禮日", null=True, blank=True)
    note = models.TextField("活動說明", blank=True, max_length=2000)
    archived = models.BooleanField(default=False)
    deleted_at = models.DateTimeField(null=True, blank=True)
    created_by = models.CharField(max_length=150)

    class Meta:
        ordering = ["-created_at", "-pk"]


class GiftDistributionItem(TimeStampedModel):
    distribution = models.ForeignKey(GiftDistribution, on_delete=models.PROTECT, related_name="items")
    source = models.ForeignKey("SalesSource", on_delete=models.SET_NULL, null=True, blank=True)
    recipient = models.CharField("送禮對象", max_length=150)
    gift = models.CharField("禮品內容", max_length=150, blank=True)
    note = models.CharField("工作備註", max_length=1000, blank=True)
    completed = models.BooleanField("已完成", default=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.CharField(max_length=150, blank=True)
    removed = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["completed", "recipient", "pk"]
        constraints = [models.UniqueConstraint(fields=["distribution", "recipient"], name="gift_unique_recipient")]


class GiftDistributionEvent(models.Model):
    distribution = models.ForeignKey(GiftDistribution, on_delete=models.PROTECT, related_name="events")
    description = models.CharField(max_length=1500)
    actor = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]


def registration_confirmed_q(prefix=""):
    """領牌已確認：按過「確認完成」（使用者 2026-11-14 T-172 A′）。

    領牌日只有一個欄位；確認前填的是預計日，不算實際領牌日。凡是依領牌日統計、分月、判斷「已領牌」的地方
    都要加這個條件（例如 `SalesOrder.objects.filter(registration_confirmed_q(), registration_date__gte=...)`）。
    跨關聯查詢時傳前綴，例如 `registration_confirmed_q("order__")`。
    """
    return Q(**{f"{prefix}registration_completed_at__isnull": False, f"{prefix}registration_date__isnull": False})


def normalize_vehicle_identifier(value):
    """建立比對鍵；畫面仍保留使用者輸入的原始號碼。"""
    return re.sub(r"[\s-]+", "", value or "").upper() or None


def normalize_legacy_master_value(value):
    """歷史 Excel 主檔文字的穩定比對鍵；原始文字仍完整保留。"""
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"\s+", "", normalized)


def _is_dr_z4sm_value(value):
    """辨識已確認為同一機種／型號的 DR-Z4SM 歷史寫法。"""
    key = normalize_legacy_master_value(value).replace("（", "(").replace("）", ")")
    compact = re.sub(r"[-_]", "", key)
    return compact in {"drz4sm", "drz4sm(滑胎版)"}


def _is_dr_z4s_model_number(value):
    """辨識 DR-Z4S 越野版原廠型號的歷史連字號寫法。"""
    key = normalize_legacy_master_value(value)
    compact = re.sub(r"[-_]", "", key)
    return compact == "drz4s"


def _is_gsx250f_model_number(value):
    """辨識 GIXXER SF 250 已確認為同一型號的歷史冗長寫法。"""
    key = normalize_legacy_master_value(value)
    compact = re.sub(r"[-_]", "", key)
    return compact in {"gsx250f", "gsx250fgixxersf250"}


def canonical_vehicle_model_name(value):
    """將已確認為同一機種的歷史名稱收斂成日常使用名稱。"""
    name = str(value or "").strip()
    if _is_dr_z4sm_value(name):
        return "DR-Z4SM (滑胎版)"
    return name


def canonical_vehicle_model_number(value):
    """統一已確認為同一原廠型號的連字號寫法。"""
    number = str(value or "").strip()
    if _is_dr_z4sm_value(number):
        return "DR-Z4SM"
    if _is_dr_z4s_model_number(number):
        return "DR-Z4S"
    if _is_gsx250f_model_number(number):
        return "GSX250F"
    return number


def normalize_vehicle_model_master_value(value):
    """車型主檔與歷史匯入共用比對鍵。"""
    if _is_dr_z4sm_value(value):
        return normalize_legacy_master_value("DR-Z4SM")
    if _is_dr_z4s_model_number(value):
        return normalize_legacy_master_value("DR-Z4S")
    if _is_gsx250f_model_number(value):
        return normalize_legacy_master_value("GSX250F")
    return normalize_legacy_master_value(value)


class TaiwanCounty(models.TextChoices):
    TAIPEI = "臺北市", "臺北市"
    NEW_TAIPEI = "新北市", "新北市"
    TAOYUAN = "桃園市", "桃園市"
    TAICHUNG = "臺中市", "臺中市"
    TAINAN = "臺南市", "臺南市"
    KAOHSIUNG = "高雄市", "高雄市"
    KEELUNG = "基隆市", "基隆市"
    HSINCHU_CITY = "新竹市", "新竹市"
    CHIAYI_CITY = "嘉義市", "嘉義市"
    HSINCHU_COUNTY = "新竹縣", "新竹縣"
    MIAOLI = "苗栗縣", "苗栗縣"
    CHANGHUA = "彰化縣", "彰化縣"
    NANTOU = "南投縣", "南投縣"
    YUNLIN = "雲林縣", "雲林縣"
    CHIAYI_COUNTY = "嘉義縣", "嘉義縣"
    PINGTUNG = "屏東縣", "屏東縣"
    YILAN = "宜蘭縣", "宜蘭縣"
    HUALIEN = "花蓮縣", "花蓮縣"
    TAITUNG = "臺東縣", "臺東縣"
    PENGHU = "澎湖縣", "澎湖縣"
    KINMEN = "金門縣", "金門縣"
    LIENCHIANG = "連江縣", "連江縣"


class PrintCompany(TimeStampedModel):
    """開單公司；新訂單一律用本店（key="home"）。來源與佣金歸屬不代表文件上的銷售方。"""
    key = models.CharField(max_length=64, unique=True)
    legal_name = models.CharField("公司／商號全名", max_length=60)
    tax_id = models.CharField("統一編號", max_length=8, validators=[RegexValidator(r"^[0-9]{8}$", "統一編號須為 8 碼數字。")])
    address = models.CharField("列印地址", max_length=120)
    phone = models.CharField("列印電話", max_length=40)
    revision = models.PositiveIntegerField(default=0)

    def __str__(self):
        return self.legal_name or "尚未設定公司資料"


class PrintCompanyChange(TimeStampedModel):
    company = models.ForeignKey(PrintCompany, null=True, on_delete=models.PROTECT)
    order = models.ForeignKey("SalesOrder", null=True, blank=True, on_delete=models.SET_NULL, related_name="print_company_changes")
    order_number = models.CharField(max_length=24, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.TextField()
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)


class Store(TimeStampedModel):
    name = models.CharField("門市名稱", max_length=100, unique=True)
    code = models.CharField("門市代碼", max_length=20, unique=True)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "門市"
        verbose_name_plural = "門市"

    def __str__(self):
        return self.name


class InstallmentCompany(TimeStampedModel):
    name = models.CharField("分期公司", max_length=120, unique=True)
    customer_service_phone = models.CharField("客服電話", max_length=50, blank=True)
    active = models.BooleanField("啟用中", default=True)
    note = models.TextField("內部備註", blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "分期公司"
        verbose_name_plural = "分期公司"

    def __str__(self):
        return self.name


class SalesSourceCategory(TimeStampedModel):
    class SystemBehavior(models.TextChoices):
        STORE = "store", "本店來源"
        DEALER = "dealer", "車行"
        PLATFORM = "platform", "網路平台"

    name = models.CharField("分類名稱", max_length=80, unique=True)
    system_behavior = models.CharField(
        "系統處理方式",
        max_length=20,
        choices=SystemBehavior.choices,
        default=SystemBehavior.STORE,
        help_text="決定是否套用車行傭金、平台對帳或視為本店來源。",
    )
    active = models.BooleanField("啟用中", default=True)
    note = models.CharField("內部備註", max_length=250, blank=True)

    class Meta:
        ordering = ["system_behavior", "name", "id"]
        verbose_name = "通路分類"
        verbose_name_plural = "通路分類"

    def __str__(self):
        return self.name

    # 設定畫面已移除：類別由來源類型自動帶入，不再由使用者選擇。
    DEFAULT_NAMES = {
        SystemBehavior.STORE: "本店員工",
        SystemBehavior.DEALER: "車行",
        SystemBehavior.PLATFORM: "網路平台",
    }

    @classmethod
    def default_for(cls, source_type):
        """回傳此來源類型的預設類別；沒有就建立（不看是否啟用）。"""
        name = cls.DEFAULT_NAMES[source_type]
        category = (
            cls.objects.filter(name=name, system_behavior=source_type).first()
            or cls.objects.filter(system_behavior=source_type).order_by("id").first()
        )
        if category is None:
            category = cls.objects.create(name=name, system_behavior=source_type)
        return category


class VehicleBrand(TimeStampedModel):
    parent = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="sub_brands",
        verbose_name="所屬主品牌",
        blank=True,
        null=True,
        help_text="例如 eMOVING 所屬主品牌為 SUZUKI；交易仍保留 eMOVING 品牌名稱。",
    )
    name = models.CharField("品牌名稱", max_length=80)
    aliases = models.TextField(
        "別名／原廠寫法",
        blank=True,
        help_text="可用逗號、頓號或換行分隔，例如：台鈴、台鈴 Suzuki。",
    )
    display_order = models.PositiveSmallIntegerField("顯示順序", default=100)
    active = models.BooleanField("啟用中", default=True)
    note = models.CharField("內部備註", max_length=250, blank=True)
    logo = models.ImageField(
        "品牌 LOGO",
        upload_to="brands/logos/%Y/%m/",
        blank=True,
        help_text="品牌識別與列印文件使用；建議透明背景 PNG 或清晰橫式圖片。",
    )
    logo_original = models.ImageField(
        "品牌 LOGO 原圖",
        upload_to="brands/logo-originals/%Y/%m/",
        blank=True,
        editable=False,
    )
    logo_crop_data = models.JSONField(
        "品牌 LOGO 裁切設定",
        default=dict,
        blank=True,
        editable=False,
    )

    class Meta:
        ordering = ["display_order", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), name="unique_vehicle_brand_name_ci"
            )
        ]
        verbose_name = "車輛品牌"
        verbose_name_plural = "車輛品牌"

    def __str__(self):
        return self.name

    def clean(self):
        errors = {}
        if self.parent_id == self.pk and self.pk:
            errors["parent"] = "品牌不能隸屬於自己。"
        elif self.parent_id:
            parent = VehicleBrand.objects.filter(pk=self.parent_id).first()
            if parent and parent.parent_id:
                errors["parent"] = "所屬品牌必須是主品牌，不能建立三層品牌。"
        if self.pk and self.parent_id and self.sub_brands.exists():
            errors["parent"] = "此品牌已有子品牌，不能再改為其他品牌的子品牌。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def hierarchy_label(self):
        if self.parent_id:
            return f"{self.parent.name}｜{self.name}"
        return self.name


class SalesSource(TimeStampedModel):
    class SourceType(models.TextChoices):
        STORE = "store", "本店來源"
        DEALER = "dealer", "車行"
        PLATFORM = "platform", "網路平台"

    class StaffStore(models.TextChoices):
        YONGZHAN = "yongzhan", "永湛"
        YUSHENG = "yusheng", "馭盛"

    name = models.CharField("來源名稱", max_length=120)
    source_type = models.CharField(
        "系統處理方式", max_length=20, choices=SourceType.choices
    )
    category = models.ForeignKey(
        SalesSourceCategory,
        on_delete=models.PROTECT,
        related_name="sources",
        verbose_name="通路分類",
        blank=True,
        null=True,
    )
    responsible_person = models.CharField("負責人", max_length=80, blank=True)
    phone = models.CharField("電話一", max_length=50, blank=True)
    phone_secondary = models.CharField("電話二", max_length=50, blank=True)
    mobile = models.CharField("手機", max_length=50, blank=True)
    staff_stores = models.JSONField(
        "所在店",
        default=list,
        blank=True,
        help_text="本店人員可同時隸屬永湛與馭盛。",
    )
    staff_commission = models.DecimalField(
        "傭金",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
        help_text="每筆歸屬此銷售人員的基礎傭金；供後續人員傭金結算引用。",
    )
    other_contact = models.CharField("其他聯絡方式", max_length=250, blank=True)
    fax = models.CharField("傳真", max_length=50, blank=True)
    address = models.CharField("地址", max_length=250, blank=True)
    city = models.CharField(
        "縣市", max_length=20, choices=TaiwanCounty.choices, blank=True
    )
    district = models.CharField("行政區", max_length=20, blank=True)
    sym_vehicle_capacity = models.PositiveSmallIntegerField(
        "三陽排車容量", blank=True, null=True
    )
    suzuki_vehicle_capacity = models.PositiveSmallIntegerField(
        "台鈴油電共用排車容量", blank=True, null=True
    )
    holiday_gift = models.BooleanField(
        "列入年節送禮名單",
        default=False,
        help_text="勾選後可在車行列表一鍵篩選。",
    )
    has_line_group = models.BooleanField(
        "有 LINE 群組",
        default=False,
        help_text="只記錄是否有車行 LINE 群組；不會影響價格表提供對象。",
    )
    note = models.TextField("備註", blank=True)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["source_type", "name"]
        indexes = [
            models.Index(
                fields=["source_type", "city", "district", "active"],
                name="sales_src_region_idx",
            )
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["source_type", "name"], name="unique_sales_source_name"
            )
        ]
        verbose_name = "訂單來源"
        verbose_name_plural = "訂單來源"

    def __str__(self):
        return self.name

    @property
    def staff_store_labels(self):
        labels = dict(self.StaffStore.choices)
        return [labels[value] for value in self.staff_stores if value in labels]

    def clean(self):
        super().clean()
        from sales.services.taiwan_address import infer_taiwan_region, is_valid_district

        invalid_staff_stores = set(self.staff_stores or []) - set(self.StaffStore.values)
        if invalid_staff_stores:
            raise ValidationError({"staff_stores": "所在店包含無效選項。"})

        self._sync_category_with_source_type()
        if self.source_type != self.SourceType.DEALER:
            self.has_line_group = False
        if self.source_type == self.SourceType.DEALER:
            self.city, self.district = infer_taiwan_region(self.address)
        if self.district and not self.city:
            raise ValidationError({"city": "填寫行政區前，請先選擇縣市。"})
        if self.city and not is_valid_district(self.city, self.district):
            raise ValidationError({"district": "行政區與所選縣市不一致。"})

    def save(self, *args, **kwargs):
        from sales.services.taiwan_address import infer_taiwan_region

        category_changed = self._sync_category_with_source_type()
        # T-238（使用者 2026-11-18）：來源代碼全面取消，不再自動編碼；欄位下一版刪除。
        if self.source_type != self.SourceType.DEALER:
            self.has_line_group = False
        else:
            self.city, self.district = infer_taiwan_region(self.address)
        if kwargs.get("update_fields") is not None:
            if category_changed:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"category"}
        return super().save(*args, **kwargs)

    def _sync_category_with_source_type(self):
        """來源類型決定通路類別；只有沒填類型時才沿用類別的處理方式。"""
        if not self.source_type and self.category_id:
            self.source_type = self.category.system_behavior
        if not self.source_type:
            return False
        if self.category_id and self.category.system_behavior == self.source_type:
            return False
        self.category = SalesSourceCategory.default_for(self.source_type)
        return True


class SalesSourcePlatformContact(TimeStampedModel):
    source = models.ForeignKey(
        SalesSource,
        on_delete=models.CASCADE,
        related_name="platform_contacts",
        verbose_name="網路平台",
    )
    contact_person = models.CharField("聯絡人", max_length=250)
    phone = models.CharField("電話", max_length=100, blank=True)
    extension = models.CharField("分機", max_length=50, blank=True)
    mobile = models.CharField("手機", max_length=100, blank=True)
    email = models.CharField("信箱", max_length=500, blank=True)
    note = models.TextField("補充資料", blank=True)
    active = models.BooleanField("啟用中", default=True)
    display_order = models.PositiveIntegerField("顯示順序", default=0)

    class Meta:
        ordering = ["source", "display_order", "id"]
        verbose_name = "網路平台聯絡窗口"
        verbose_name_plural = "網路平台聯絡窗口"

    def __str__(self):
        return f"{self.source.name}／{self.contact_person}"

    def clean(self):
        super().clean()
        if self.source_id and self.source.source_type != SalesSource.SourceType.PLATFORM:
            raise ValidationError({"source": "聯絡窗口只能設定在網路平台。"})


class VehicleModelFamily(TimeStampedModel):
    """市場上辨識的一個機種；年份、規格與原廠型號另行維護。"""

    brand = models.CharField("品牌", max_length=80)
    name = models.CharField("機種", max_length=120)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["brand", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                Lower("brand"),
                Lower("name"),
                name="unique_vehicle_model_family_ci",
            )
        ]
        verbose_name = "機種主檔"
        verbose_name_plural = "機種主檔"

    def __str__(self):
        return f"{self.brand}／{self.name}"

    def save(self, *args, **kwargs):
        self.brand = self.brand.strip()
        self.name = canonical_vehicle_model_name(self.name)
        return super().save(*args, **kwargs)


class VehicleModel(TimeStampedModel):
    class EnergyType(models.TextChoices):
        GAS = "gas", "油車"
        ELECTRIC = "electric", "電動車"
        LIGHT_ELECTRIC = "light_electric", "輕型電動車"
        MICRO_ELECTRIC = "micro_electric", "微型電動二輪車"

    class ModelType(models.TextChoices):
        DRUM = "drum", "鼓"
        HUB_FRONT_DRUM = "hub_front_drum", "輪轂前鼓"
        HUB_FRONT_DISC = "hub_front_disc", "輪轂前碟"
        FRONT_DISC_REAR_DRUM = "front_disc_rear_drum", "前碟後鼓"
        CBS_DRUM = "cbs_drum", "CBS鼓"
        CBS_DISC = "cbs_disc", "CBS碟"
        ABS_DISC = "abs_disc", "ABS碟"
        CBS_DUAL_DISC = "cbs_dual_disc", "CBS雙碟"
        ABS_DUAL_DISC = "abs_dual_disc", "ABS雙碟"
        DISC = "disc", "碟"
        ABS_TRIPLE_DISC = "abs_triple_disc", "ABS三碟"

    class ElectricRegistrationClass(models.TextChoices):
        LIGHT = "light", "輕型電動機車"
        HEAVY = "heavy", "重型電動機車"

    brand = models.CharField("廠牌", max_length=80)
    name = models.CharField("車型", max_length=120)
    family = models.ForeignKey(
        VehicleModelFamily,
        on_delete=models.PROTECT,
        related_name="versions",
        verbose_name="所屬機種",
        blank=True,
        null=True,
        editable=False,
    )
    model_number = models.CharField(
        "型號",
        max_length=120,
        blank=True,
        help_text="原廠型號或版本代碼；既有資料可暫時留空。",
    )
    energy_type = models.CharField("動力類型", max_length=20, choices=EnergyType.choices)
    model_year = models.PositiveSmallIntegerField(
        "年份",
        blank=True,
        null=True,
        help_text="既有車型可暫時留空；新建車型請填西元年份。",
    )
    model_code = models.CharField(
        "型式",
        max_length=40,
        choices=ModelType.choices,
        blank=True,
    )
    displacement_cc = models.PositiveSmallIntegerField(
        "排氣量（c.c.）",
        blank=True,
        null=True,
        help_text="油車領牌試算使用；電動車、輕型電動車與微型電動二輪車可留空。",
    )
    motor_power_kw = models.DecimalField(
        "馬達功率（kW）",
        max_digits=8,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="電動車、輕型電動車或微型電動二輪車選填；不會自動換算馬力。",
    )
    horsepower_hp = models.DecimalField(
        "馬力（HP）",
        max_digits=8,
        decimal_places=2,
        blank=True,
        null=True,
        help_text="電動車、輕型電動車或微型電動二輪車選填；不會由 kW 自動換算。",
    )
    electric_registration_class = models.CharField(
        "電動車領牌級別",
        max_length=20,
        choices=ElectricRegistrationClass.choices,
        blank=True,
        help_text="電動車使用；輕型電動車會自動套用輕型級別，不會由馬達功率推算。",
    )
    base_dealer_commission = models.DecimalField(
        "基礎車行佣金",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
    )
    active = models.BooleanField("啟用中", default=True)
    factory_model_codes = models.ManyToManyField(
        "VehicleFactoryModelCode",
        related_name="versions",
        verbose_name="適用原廠型號",
        blank=True,
    )

    class Meta:
        ordering = ["brand", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "brand",
                    "name",
                    "model_number",
                    "model_year",
                    "model_code",
                ],
                name="unique_vehicle_model_variant",
            )
        ]
        verbose_name = "車型"
        verbose_name_plural = "車型"

    def __str__(self):
        details = [self.brand, self.name]
        if self.model_number:
            details.append(self.model_number)
        if self.model_year:
            details.append(str(self.model_year))
        if self.model_code:
            details.append(self.get_model_code_display())
        return "／".join(details)

    def clean(self):
        if self.energy_type == self.EnergyType.GAS and not self.displacement_cc:
            raise ValidationError(
                {"displacement_cc": "油車必須設定排氣量，才能自動試算領牌費用。"}
            )
        if self.energy_type == self.EnergyType.LIGHT_ELECTRIC:
            self.electric_registration_class = self.ElectricRegistrationClass.LIGHT
        elif self.energy_type != self.EnergyType.ELECTRIC:
            self.electric_registration_class = ""

    def save(self, *args, **kwargs):
        if self.energy_type == self.EnergyType.LIGHT_ELECTRIC:
            self.electric_registration_class = self.ElectricRegistrationClass.LIGHT
        elif self.energy_type != self.EnergyType.ELECTRIC:
            self.electric_registration_class = ""
        if self.brand and self.name:
            self.brand = self.brand.strip()
            self.name = canonical_vehicle_model_name(self.name)
            self.model_number = canonical_vehicle_model_number(self.model_number)
            family = VehicleModelFamily.objects.filter(
                brand__iexact=self.brand,
                name__iexact=self.name.strip(),
            ).first()
            if family is None:
                family = VehicleModelFamily.objects.create(
                    brand=self.brand,
                    name=self.name.strip(),
                    active=self.active,
                )
            self.family = family
        super().save(*args, **kwargs)
        sync_catalog_entry(self.pk, self.active)
        if self.family_id and self.model_number:
            normalized_code = normalize_legacy_master_value(self.model_number)
            factory_code, created = VehicleFactoryModelCode.objects.get_or_create(
                family_id=self.family_id,
                normalized_code=normalized_code,
                defaults={"code": self.model_number.strip(), "active": True},
            )
            if not created and not factory_code.active:
                factory_code.active = True
                factory_code.save(update_fields=["active", "updated_at"])
            self.factory_model_codes.add(factory_code)


class VehicleFactoryModelCode(TimeStampedModel):
    family = models.ForeignKey(
        VehicleModelFamily,
        on_delete=models.PROTECT,
        related_name="factory_model_codes",
        verbose_name="機種",
    )
    code = models.CharField("原廠型號", max_length=120)
    normalized_code = models.CharField(
        "標準化原廠型號",
        max_length=160,
        editable=False,
    )
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["family", "code", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["family", "normalized_code"],
                name="unique_factory_model_code_in_family",
            )
        ]
        verbose_name = "原廠型號"
        verbose_name_plural = "原廠型號"

    def save(self, *args, **kwargs):
        self.code = canonical_vehicle_model_number(self.code)
        self.normalized_code = normalize_vehicle_model_master_value(self.code)
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.family}／{self.code}"


class VehiclePriceVersion(TimeStampedModel):
    vehicle_model = models.ForeignKey(
        VehicleModel,
        on_delete=models.PROTECT,
        related_name="price_versions",
        verbose_name="車型",
    )
    suggested_price = models.DecimalField(
        "分期總價", max_digits=12, decimal_places=0, blank=True, null=True
    )
    suggested_price_includes_registration = models.BooleanField(
        "分期總價包含牌險",
        default=True,
        help_text="勾選表示此版本的分期總價已包含牌險；未勾選則依正式單據另收。",
    )
    cash_price = models.DecimalField(
        "現金價", max_digits=12, decimal_places=0, blank=True, null=True
    )
    announced_on = models.DateField("公告日期", default=timezone.localdate)
    effective_from = models.DateField("生效日期")
    effective_to = models.DateField("結束日期", blank=True, null=True)
    source_note = models.CharField("來源文件／說明", max_length=250, blank=True)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["vehicle_model", "-effective_from", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["vehicle_model", "effective_from"],
                name="unique_vehicle_price_version_start",
            )
        ]
        indexes = [
            models.Index(
                fields=["vehicle_model", "effective_from"],
                name="vehicle_price_lookup",
            )
        ]
        verbose_name = "車型價格版本"
        verbose_name_plural = "車型價格版本"

    def clean(self):
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValidationError({"effective_to": "結束日期不可早於生效日期。"})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.vehicle_model}／{self.effective_from:%Y/%m/%d}"


class InstallmentPlanVersion(TimeStampedModel):
    vehicle_model = models.ForeignKey(
        VehicleModel,
        on_delete=models.PROTECT,
        related_name="installment_plan_versions",
        verbose_name="車型",
    )
    announced_on = models.DateField("公告日期", default=timezone.localdate)
    effective_from = models.DateField("生效日期")
    effective_to = models.DateField(
        "結束日期",
        blank=True,
        null=True,
        help_text="可留空，代表持續有效；訂單依訂單日期選用版本。",
    )
    note = models.TextField("備註", blank=True)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["vehicle_model", "-effective_from", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["vehicle_model", "effective_from"],
                name="unique_installment_plan_version_start",
            )
        ]
        indexes = [
            models.Index(
                fields=["vehicle_model", "effective_from"],
                name="installment_plan_lookup",
            )
        ]
        verbose_name = "分期方案版本"
        verbose_name_plural = "分期方案版本"

    def clean(self):
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValidationError({"effective_to": "結束日期不可早於生效日期。"})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.vehicle_model}／{self.effective_from:%Y/%m/%d}"


class InstallmentPlanOption(TimeStampedModel):
    class ExpectedDisbursementMethod(models.TextChoices):
        RATE = "rate", "按比例試算"
        FIXED = "fixed", "固定金額"
        MANUAL = "manual", "本單另填"

    version = models.ForeignKey(
        InstallmentPlanVersion,
        on_delete=models.CASCADE,
        related_name="options",
        verbose_name="分期方案版本",
    )
    periods = models.PositiveSmallIntegerField(
        "期數", validators=[MinValueValidator(1)]
    )
    monthly_amount = models.DecimalField(
        "每期金額", max_digits=12, decimal_places=0, validators=[MinValueValidator(0)]
    )
    company = models.ForeignKey(
        InstallmentCompany,
        on_delete=models.PROTECT,
        related_name="plan_options",
        verbose_name="分期公司",
    )
    opening_fee = models.DecimalField(
        "開辦費", max_digits=12, decimal_places=0, default=0,
        validators=[MinValueValidator(0)]
    )
    expected_disbursement_rate = models.DecimalField(
        "預估撥款比例（%）",
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    expected_disbursement_method = models.CharField(
        "預估撥款方式",
        max_length=20,
        choices=ExpectedDisbursementMethod.choices,
        default=ExpectedDisbursementMethod.RATE,
        help_text="按比例以車款售價試算；固定金額直接帶入；特殊案件可選本單另填。",
    )
    expected_disbursement_fixed_amount = models.DecimalField(
        "固定預估撥款金額",
        max_digits=12,
        decimal_places=0,
        blank=True,
        null=True,
        validators=[MinValueValidator(0)],
    )
    extra_disbursement_bonus = models.DecimalField(
        "額外撥款獎金",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
        help_text="分期公司在基礎撥款外另給的獎金；會加進預估撥款總額。",
    )

    class Meta:
        ordering = ["periods", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "periods"],
                name="unique_installment_plan_periods",
            )
        ]
        verbose_name = "分期方案期數"
        verbose_name_plural = "分期方案期數"

    def __str__(self):
        return f"{self.version.vehicle_model}／{self.periods} 期／{self.company}"


class AccessoryCategory(TimeStampedModel):
    """配件類別（使用者 2026-11-09 T-138 方案 A）：訂單配件先選類別再選名稱，例如「安全帽」→「輕便安全帽」。"""

    name = models.CharField("類別名稱", max_length=60, unique=True)
    sort_order = models.PositiveSmallIntegerField("排序", default=100)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "配件類別"
        verbose_name_plural = "配件類別"

    def __str__(self):
        return self.name


class AccessoryProduct(TimeStampedModel):
    class Kind(models.TextChoices):
        ACCESSORY = "accessory", "一般配件"
        # 配件金（T-305 方案 A）：客人買配件時可折抵的金額，售價存負數（例 −1,000）、工資 0；
        # 只折配件、最多折到配件小計 0 元，規則見 services/accessory_credit.py。
        CREDIT = "credit", "配件金（折抵）"
        # 強制險（T-309）：只能在訂單用「贈送」選，售價、工資固定 0；送了之後牌險費扣掉強制險、強制險不列收入，
        # 規則見 services/compulsory_gift.py。
        COMPULSORY_INSURANCE = "compulsory_insurance", "強制險（只能贈送）"

    name = models.CharField("配件名稱", max_length=160, unique=True)
    kind = models.CharField(
        "種類", max_length=20, choices=Kind.choices, default=Kind.ACCESSORY, db_default=Kind.ACCESSORY,
    )
    # 一個配件可屬於多個類別（使用者 2026-11-14 T-179）：改名、售價、工資、停用只改一次，每個類別看到的都跟著變。
    categories = models.ManyToManyField(
        AccessoryCategory, blank=True, related_name="category_products", verbose_name="類別",
    )
    sale_price = models.DecimalField(
        "配件售價", max_digits=12, decimal_places=0, default=0
    )
    labor_fee = models.DecimalField(
        "安裝工資", max_digits=12, decimal_places=0, default=0
    )
    cost = models.DecimalField(
        "參考成本",
        max_digits=12,
        decimal_places=0,
        blank=True,
        null=True,
        help_text="無法固定維護時可留空；此欄位不會顯示在客戶訂單。",
    )
    active = models.BooleanField("啟用中", default=True)
    note = models.CharField("內部備註", max_length=250, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "配件主檔"
        verbose_name_plural = "配件主檔"
        constraints = [
            # 一般配件不能是負數；只有配件金是負的售價且沒有工資（T-305：關掉「主檔存負數繞過折扣核准」）。
            models.CheckConstraint(
                condition=(Q(kind="accessory") & Q(sale_price__gte=0) & Q(labor_fee__gte=0))
                | (Q(kind="credit") & Q(sale_price__lt=0) & Q(labor_fee=0))
                # 強制險（T-309）：只能贈送，售價與工資固定 0。
                | (Q(kind="compulsory_insurance") & Q(sale_price=0) & Q(labor_fee=0)),
                name="accessory_product_kind_amounts",
            ),
        ]

    @property
    def is_credit(self):
        return self.kind == self.Kind.CREDIT

    @property
    def is_compulsory_insurance(self):
        return self.kind == self.Kind.COMPULSORY_INSURANCE

    @property
    def credit_amount(self):
        """配件金面額（正數）；一般配件為 None。"""
        return -self.sale_price if self.is_credit else None

    def sorted_categories(self):
        """所屬類別依排序；有 prefetch 時不另查資料庫。"""
        return sorted(self.categories.all(), key=lambda item: (item.sort_order, item.name))

    def __str__(self):
        return self.name


class SalesSourceBrandPolicy(TimeStampedModel):
    class CooperationScope(models.TextChoices):
        SYM = "sym", "三陽 SYM"
        SUZUKI_GAS = "suzuki_gas", "台鈴油車"
        SUZUKI_ELECTRIC = "suzuki_electric", "台鈴電車"

    SCOPE_LEGACY_BRANDS = {
        CooperationScope.SYM: "SYM",
        CooperationScope.SUZUKI_GAS: "SUZUKI／油車",
        CooperationScope.SUZUKI_ELECTRIC: "SUZUKI／電車",
    }

    source = models.ForeignKey(
        SalesSource,
        on_delete=models.CASCADE,
        related_name="brand_policies",
        verbose_name="來源",
    )
    brand = models.CharField(
        "歷史品牌值",
        max_length=80,
        help_text="保留舊資料相容；新設定請使用合作類別。",
    )
    cooperation_scope = models.CharField(
        "合作類別",
        max_length=30,
        choices=CooperationScope.choices,
        blank=True,
        null=True,
        help_text="目前只區分三陽、台鈴油車與台鈴電車。",
    )
    cooperates = models.BooleanField("有配合", default=True)
    commission_adjustment = models.DecimalField(
        "佣金加減額",
        max_digits=12,
        decimal_places=0,
        default=0,
        help_text="加碼請填正數，減少請填負數。",
    )
    effective_from = models.DateField("生效日期", default=timezone.localdate)
    effective_to = models.DateField("結束日期", blank=True, null=True)
    note = models.CharField("品牌合作備註", max_length=250, blank=True)

    class Meta:
        ordering = ["source", "brand", "-effective_from"]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "brand", "effective_from"],
                name="unique_source_brand_policy_start",
            ),
            models.UniqueConstraint(
                fields=["source", "cooperation_scope", "effective_from"],
                condition=Q(cooperation_scope__isnull=False),
                name="unique_source_scope_policy_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["source", "brand", "effective_from"],
                name="source_brand_policy_lookup",
            ),
            models.Index(
                fields=["source", "cooperation_scope", "effective_from"],
                name="source_scope_policy_lookup",
            ),
        ]
        verbose_name = "通路品牌合作規則"
        verbose_name_plural = "通路品牌合作規則"

    def clean(self):
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValidationError({"effective_to": "結束日期不可早於生效日期。"})

    def save(self, *args, **kwargs):
        if self.cooperation_scope:
            self.brand = self.SCOPE_LEGACY_BRANDS[self.cooperation_scope]
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        label = self.get_cooperation_scope_display() if self.cooperation_scope else self.brand
        return f"{self.source}／{label}／{self.effective_from:%Y/%m/%d}"

    @property
    def price_list_label(self):
        if not self.cooperation_scope:
            return ""
        return f"{self.get_cooperation_scope_display()}價格表"


class SalesSourceCooperationProfile(TimeStampedModel):
    """車行目前的合作關係；與按日期生效的傭金版本分開保存。"""

    class RelationshipType(models.TextChoices):
        GENERAL = "general", "一般"
        EXCLUSIVE = "exclusive", "專銷"

    source = models.ForeignKey(
        SalesSource,
        on_delete=models.CASCADE,
        related_name="cooperation_profiles",
        verbose_name="車行",
    )
    cooperation_scope = models.CharField(
        "合作類別",
        max_length=30,
        choices=SalesSourceBrandPolicy.CooperationScope.choices,
    )
    cooperates = models.BooleanField("提供價格表／有合作", default=False)
    relationship_type = models.CharField(
        "關係類型",
        max_length=20,
        choices=RelationshipType.choices,
        default=RelationshipType.GENERAL,
    )
    note = models.TextField("合作備註", blank=True)

    class Meta:
        ordering = ["source", "cooperation_scope"]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "cooperation_scope"],
                name="unique_source_cooperation_profile",
            )
        ]
        verbose_name = "車行合作資料"
        verbose_name_plural = "車行合作資料"

    def __str__(self):
        return f"{self.source}／{self.get_cooperation_scope_display()}"


class DealerVolumeBonusRule(TimeStampedModel):
    class PeriodType(models.TextChoices):
        MONTH = "month", "按月"
        QUARTER = "quarter", "按季"
        CUSTOM = "custom", "自訂"

    name = models.CharField("規則名稱", max_length=120, blank=True)
    dealer = models.ForeignKey(
        SalesSource,
        on_delete=models.PROTECT,
        related_name="volume_bonus_rules",
        limit_choices_to={"source_type": SalesSource.SourceType.DEALER},
        verbose_name="車行",
        null=True, blank=True,
    )
    brand = models.CharField("品牌", max_length=80, blank=True)
    energy_type = models.CharField("能源別", max_length=20, choices=VehicleModel.EnergyType.choices, blank=True)
    vehicle_models = models.ManyToManyField(VehicleModel, blank=True, related_name="volume_bonus_rules", verbose_name="指定車型")
    starts_on = models.DateField("統計開始日")
    ends_on = models.DateField("統計結束日")
    period_type = models.CharField("統計方式", max_length=10, choices=PeriodType.choices, default=PeriodType.CUSTOM)
    note = models.TextField("備註", blank=True)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["-starts_on", "dealer", "brand"]
        verbose_name = "車行台數獎金規則"
        verbose_name_plural = "車行台數獎金規則"

    def clean(self):
        if self.ends_on and self.starts_on and self.ends_on < self.starts_on:
            raise ValidationError({"ends_on": "統計結束日不可早於開始日。"})
        if self.starts_on and self.ends_on and self.period_type in {self.PeriodType.MONTH, self.PeriodType.QUARTER}:
            from .services.bonus_periods import bonus_period_dates
            period = self.starts_on.month if self.period_type == self.PeriodType.MONTH else (self.starts_on.month - 1) // 3 + 1
            try:
                expected = bonus_period_dates(self.period_type, self.starts_on.year, period)
            except ValueError as exc:
                raise ValidationError({"starts_on": str(exc)}) from exc
            if (self.starts_on, self.ends_on) != expected:
                raise ValidationError({"ends_on": "按月／按季須涵蓋完整月份／季度；其他日期請選自訂。"})
        if self.dealer_id and self.dealer.source_type != SalesSource.SourceType.DEALER:
            raise ValidationError({"dealer": "台數獎金只能設定車行。"})
        if self.pk and DealerVolumeBonusSettlement.objects.filter(rule_id=self.pk).exists():
            fields = ("name", "dealer_id", "brand", "energy_type", "starts_on", "ends_on", "period_type")
            previous = type(self).objects.filter(pk=self.pk).values(*fields).get()
            if any(previous[name] != getattr(self, name) for name in fields):
                raise ValidationError("已結算規則的條件不可改動，請另建新規則。")

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.pk:
            type(self).objects.select_for_update().get(pk=self.pk)
        self.full_clean()
        result = super().save(*args, **kwargs)
        if not self.periods.exists():
            DealerVolumeBonusPeriod.objects.create(rule=self, starts_on=self.starts_on, ends_on=self.ends_on)
        if self.dealer_id and not self.dealer_links.exists():
            # 過渡期相容：只寫舊單選欄位（含藍綠切換時的上一版）時，補成適用車行清單。
            DealerVolumeBonusRuleDealer.objects.create(rule=self, dealer_id=self.dealer_id)
        return result

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        if self.name:
            return self.name
        parts = ["＋".join(self.brand_names) or "全品牌"]
        if self.energy_type:
            parts.append(self.get_energy_type_display())
        return " ".join([*parts, "台數獎金"])

    @property
    def brand_names(self):
        # 保留舊程式建立單一品牌規則的相容性；多品牌使用獨立名稱快照。
        names = [item.brand for item in self.brands.all()] if self.pk else []
        return names or ([self.brand] if self.brand else [])

    @property
    def dealer_list(self):
        """適用車行（T-148 可複選）；空清單＝全部車行。舊 dealer 欄位只在過渡期同步，不再讀取。"""
        if not self.pk:
            return []
        return [link.dealer for link in self.dealer_links.all()]

    @property
    def dealers_label(self):
        dealers = self.dealer_list
        if not dealers:
            return "全部車行，逐家計算"
        names = [dealer.name for dealer in dealers]
        label = "、".join(names[:3])
        return f"{label} 等 {len(names)} 家，逐家計算" if len(names) > 3 else f"{label}，逐家計算" if len(names) > 1 else label

    @property
    def period_label(self):
        if not self.starts_on:
            return "自訂期間"
        if self.period_type == self.PeriodType.MONTH:
            return f"{self.starts_on.year} 年 {self.starts_on.month} 月"
        if self.period_type == self.PeriodType.QUARTER:
            return f"{self.starts_on.year} 年第 {(self.starts_on.month - 1) // 3 + 1} 季"
        return "自訂期間"

    @property
    def conditions_label(self):
        parts = ["＋".join(self.brand_names) or "不限品牌", self.get_energy_type_display() if self.energy_type else "不限能源"]
        models = list(self.vehicle_models.all()) if self.pk else []
        parts.append("、".join(str(model) for model in models) if models else "不限車型")
        return " · ".join(parts)


class DealerVolumeBonusPeriod(models.Model):
    rule = models.ForeignKey(DealerVolumeBonusRule, on_delete=models.CASCADE, related_name="periods")
    starts_on = models.DateField("統計開始日")
    ends_on = models.DateField("統計結束日")

    class Meta:
        ordering = ["starts_on", "id"]
        constraints = [models.UniqueConstraint(fields=["rule", "starts_on", "ends_on"], name="unique_bonus_rule_period")]

    @property
    def label(self):
        if self.rule.period_type == DealerVolumeBonusRule.PeriodType.MONTH:
            return f"{self.starts_on.year} 年 {self.starts_on.month} 月"
        if self.rule.period_type == DealerVolumeBonusRule.PeriodType.QUARTER:
            return f"{self.starts_on.year} 年第 {(self.starts_on.month - 1) // 3 + 1} 季"
        return "自訂期間"

    def __str__(self):
        return f"{self.label} · {self.starts_on:%Y/%m/%d}－{self.ends_on:%Y/%m/%d}"

    def clean(self):
        if not self.rule_id or not self.starts_on or not self.ends_on:
            return
        if self.ends_on < self.starts_on:
            raise ValidationError("期間結束日不可早於開始日。")
        if self.rule.period_type != DealerVolumeBonusRule.PeriodType.CUSTOM:
            from .services.bonus_periods import bonus_period_dates
            number = self.starts_on.month if self.rule.period_type == 'month' else (self.starts_on.month - 1) // 3 + 1
            if (self.starts_on, self.ends_on) != bonus_period_dates(self.rule.period_type, self.starts_on.year, number):
                raise ValidationError("期間須涵蓋完整月份或季度。")
        if type(self).objects.filter(rule_id=self.rule_id, starts_on__lte=self.ends_on, ends_on__gte=self.starts_on).exclude(pk=self.pk).exists():
            raise ValidationError("同一規則的統計期間不可重疊。")
        if self.pk:
            previous = type(self).objects.get(pk=self.pk)
            if previous.rule_id != self.rule_id:
                raise ValidationError("期間不可移至其他規則。")
            if previous.settlements.exists() and (previous.starts_on, previous.ends_on) != (self.starts_on, self.ends_on):
                raise ValidationError("已結算期間不可修改。")

    @transaction.atomic
    def save(self, *args, **kwargs):
        DealerVolumeBonusRule.objects.select_for_update().get(pk=self.rule_id)
        self.full_clean()
        return super().save(*args, **kwargs)


class DealerVolumeBonusBrand(models.Model):
    rule = models.ForeignKey(DealerVolumeBonusRule, on_delete=models.CASCADE, related_name="brands")
    brand = models.CharField("品牌名稱快照", max_length=80)

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["rule", "brand"], name="unique_bonus_rule_brand")]

    def save(self, *args, **kwargs):
        with transaction.atomic():
            DealerVolumeBonusRule.objects.select_for_update().get(pk=self.rule_id)
            if DealerVolumeBonusSettlement.objects.filter(rule_id=self.rule_id).exists():
                raise ValidationError("已結算規則不可修改品牌，請另建新規則。")
            self.full_clean()
            return super().save(*args, **kwargs)


class DealerVolumeBonusRuleDealer(models.Model):
    """台數獎金規則的適用車行（T-148，2026-11-11 使用者選 Y：每家各自計算台數與門檻）。"""
    rule = models.ForeignKey(DealerVolumeBonusRule, on_delete=models.CASCADE, related_name="dealer_links")
    dealer = models.ForeignKey(
        SalesSource, on_delete=models.PROTECT, related_name="volume_bonus_rule_links",
        limit_choices_to={"source_type": SalesSource.SourceType.DEALER}, verbose_name="適用車行",
    )

    class Meta:
        ordering = ["dealer__name", "id"]
        constraints = [models.UniqueConstraint(fields=["rule", "dealer"], name="unique_bonus_rule_dealer")]
        verbose_name = "台數獎金適用車行"
        verbose_name_plural = "台數獎金適用車行"


class OrderVolumeBonus(TimeStampedModel):
    """依規則自動計算的逐單台數獎金（T-148 方案 B；T-203 改為手動結算）。

    未結算（posted_at 空白）一律是試算，不進傭金支出；使用者在給付頁按「結算」後填上 posted_at（＝結算時間），
    金額固定、加進傭金支出（T-203，使用者 2026-11-17 選 C）。結算紀錄見 `VolumeBonusSettlement`。
    """
    order = models.ForeignKey("SalesOrder", on_delete=models.CASCADE, related_name="volume_bonuses", verbose_name="訂單")
    rule = models.ForeignKey(DealerVolumeBonusRule, on_delete=models.CASCADE, related_name="order_bonuses", verbose_name="台數獎金規則")
    period = models.ForeignKey(DealerVolumeBonusPeriod, on_delete=models.CASCADE, related_name="order_bonuses", verbose_name="統計期間")
    dealer = models.ForeignKey(SalesSource, on_delete=models.PROTECT, related_name="order_volume_bonuses", verbose_name="收款車行")
    quantity = models.PositiveIntegerField("本期符合台數")
    minimum_quantity = models.PositiveSmallIntegerField("達到門檻")
    amount = models.DecimalField("台數獎金", max_digits=12, decimal_places=0)
    posted_at = models.DateTimeField("入帳時間", null=True, blank=True)

    class Meta:
        ordering = ["period__starts_on", "rule_id", "order_id"]
        constraints = [models.UniqueConstraint(fields=["rule", "period", "order"], name="unique_order_volume_bonus")]
        indexes = [models.Index(fields=["rule", "period", "dealer"], name="order_bonus_scope_idx")]
        verbose_name = "訂單台數獎金"
        verbose_name_plural = "訂單台數獎金"


class VolumeBonusSettlement(TimeStampedModel):
    """台數獎金結算紀錄（T-203，使用者 2026-11-17 選 C）：規則 × 期間 × 收款車行一組。

    月底在車行傭金與獎勵〈給付〉頁籤按「結算」建立；結算後各單獎金固定、加進傭金支出，另外發放給車行，
    不扣應收或掛帳。取消結算只填 cancelled_at（保留紀錄），可再重新結算；同一組同時只有一筆有效結算。
    """
    rule = models.ForeignKey(DealerVolumeBonusRule, on_delete=models.CASCADE, related_name="group_settlements", verbose_name="台數獎金規則")
    period = models.ForeignKey(DealerVolumeBonusPeriod, on_delete=models.CASCADE, related_name="group_settlements", verbose_name="統計期間")
    dealer = models.ForeignKey(SalesSource, on_delete=models.PROTECT, related_name="volume_bonus_group_settlements", verbose_name="收款車行")
    quantity = models.PositiveIntegerField("結算台數")
    minimum_quantity = models.PositiveSmallIntegerField("達到門檻")
    bonus_per_vehicle = models.DecimalField("每台獎金", max_digits=12, decimal_places=0)
    total_amount = models.DecimalField("結算金額", max_digits=14, decimal_places=0)
    settled_at = models.DateTimeField("結算時間")
    settled_by = models.CharField("結算人員", max_length=150)
    cancelled_at = models.DateTimeField("取消時間", null=True, blank=True)
    cancelled_by = models.CharField("取消人員", max_length=150, blank=True, default="")

    class Meta:
        ordering = ["-settled_at", "-pk"]
        constraints = [models.UniqueConstraint(
            fields=["rule", "period", "dealer"], condition=models.Q(cancelled_at__isnull=True),
            name="unique_active_volume_bonus_settlement",
        )]
        verbose_name = "台數獎金結算"
        verbose_name_plural = "台數獎金結算"

    @property
    def source_key(self):
        """與給付頁台數獎金列同一個鍵（`reporting.payouts.volume_bonus_items`）。"""
        return f"volume_bonus:rule:{self.rule_id}:period:{self.period_id}:dealer:{self.dealer_id}"


class DealerVolumeBonusTier(TimeStampedModel):
    rule = models.ForeignKey(
        DealerVolumeBonusRule,
        on_delete=models.CASCADE,
        related_name="tiers",
        verbose_name="台數獎金規則",
    )
    minimum_quantity = models.PositiveSmallIntegerField(
        "最低台數", validators=[MinValueValidator(1)]
    )
    bonus_per_vehicle = models.DecimalField(
        "每台獎金",
        max_digits=12,
        decimal_places=0,
        validators=[MinValueValidator(0)],
    )

    class Meta:
        ordering = ["minimum_quantity"]
        constraints = [
            models.UniqueConstraint(
                fields=["rule", "minimum_quantity"],
                name="unique_volume_bonus_tier_quantity",
            )
        ]
        verbose_name = "台數獎金門檻"
        verbose_name_plural = "台數獎金門檻"

    def __str__(self):
        return f"{self.minimum_quantity} 台／每台 {self.bonus_per_vehicle:.0f} 元"

    def clean(self):
        if self.rule_id and DealerVolumeBonusSettlement.objects.filter(rule_id=self.rule_id).exists():
            raise ValidationError("已結算規則不可修改門檻，請另建新規則。")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class DealerVolumeBonusDeletion(models.Model):
    original_rule_id = models.PositiveBigIntegerField("原規則編號", unique=True)
    rule_name = models.TextField("刪除時名稱")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="bonus_rule_deletions")
    actor_name = models.CharField("操作人員快照", max_length=150)
    deleted_at = models.DateTimeField("刪除時間", auto_now_add=True)
    snapshot = models.JSONField("原規則完整設定")

    class Meta:
        ordering = ["-deleted_at", "-pk"]
        verbose_name = "台數獎金規則刪除紀錄"
        verbose_name_plural = "台數獎金規則刪除紀錄"


class DealerVolumeBonusSettlement(TimeStampedModel):
    period = models.ForeignKey(DealerVolumeBonusPeriod, on_delete=models.PROTECT, related_name="settlements", verbose_name="統計期間")
    rule = models.ForeignKey(
        DealerVolumeBonusRule,
        on_delete=models.PROTECT,
        related_name="settlements",
        verbose_name="台數獎金規則",
    )
    dealer = models.ForeignKey(SalesSource, on_delete=models.PROTECT, related_name="volume_bonus_settlements", verbose_name="收款車行")
    qualified_quantity = models.PositiveSmallIntegerField("符合台數", default=0)
    bonus_per_vehicle = models.DecimalField(
        "採用每台獎金", max_digits=12, decimal_places=0, default=0
    )
    expected_amount = models.DecimalField(
        "預計金額", max_digits=12, decimal_places=0, default=0
    )
    actual_amount = models.DecimalField(
        "實際金額", max_digits=12, decimal_places=0, default=0
    )
    adjustment_reason = models.TextField("金額調整原因", blank=True)
    settled_on = models.DateField("結算日期", default=timezone.localdate)
    settled_by = models.CharField("結算人員", max_length=150, blank=True)

    class Meta:
        ordering = ["-settled_on", "-id"]
        constraints = [models.UniqueConstraint(fields=["rule", "period", "dealer"], name="unique_bonus_rule_period_dealer_settlement")]
        verbose_name = "車行台數獎金結算"
        verbose_name_plural = "車行台數獎金結算"

    def clean(self):
        if self.period_id and self.period.rule_id != self.rule_id:
            raise ValidationError({"period": "統計期間不屬於此規則。"})
        if self.pk:
            previous = type(self).objects.get(pk=self.pk)
            if (self.rule_id, self.period_id, self.dealer_id) != (previous.rule_id, previous.period_id, previous.dealer_id):
                raise ValidationError("已結算的規則、期間與收款車行不可變更。")

    def save(self, *args, **kwargs):
        if not self.period_id and self.rule_id:
            periods = list(self.rule.periods.all()[:2])
            if len(periods) != 1:
                raise ValidationError("請明確指定本次結算期間。")
            self.period = periods[0]
        self.full_clean()
        return super().save(*args, **kwargs)


class ActiveBonusAllocationManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(voided_at__isnull=True)


class DealerVolumeBonusAllocation(TimeStampedModel):
    objects = ActiveBonusAllocationManager()
    all_objects = models.Manager()
    voided_at = models.DateTimeField("訂單刪除作廢時間", null=True, blank=True, editable=False)
    settlement = models.ForeignKey(
        DealerVolumeBonusSettlement,
        on_delete=models.CASCADE,
        related_name="allocations",
        verbose_name="台數獎金結算",
    )
    order = models.ForeignKey(
        "SalesOrder",
        on_delete=models.PROTECT,
        related_name="dealer_volume_bonus_allocations",
        verbose_name="訂單",
    )
    amount = models.DecimalField(
        "分配金額", max_digits=12, decimal_places=0, default=0
    )
    original_commission_amount = models.DecimalField(
        "原傭金快照（含車行加減額）", max_digits=12, decimal_places=0,
        null=True, blank=True,
    )

    class Meta:
        ordering = ["order__registration_date", "order_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["settlement", "order"],
                name="unique_volume_bonus_settlement_order",
            )
        ]
        verbose_name = "台數獎金逐單明細"
        verbose_name_plural = "台數獎金逐單明細"


class DealerVolumeBonusAdjustment(TimeStampedModel):
    settlement = models.ForeignKey(
        DealerVolumeBonusSettlement,
        on_delete=models.PROTECT,
        related_name="adjustments",
        verbose_name="台數獎金結算",
    )
    previous_amount = models.DecimalField(
        "調整前金額", max_digits=12, decimal_places=0
    )
    revised_amount = models.DecimalField(
        "調整後金額", max_digits=12, decimal_places=0
    )
    reason = models.TextField("調整原因")
    adjusted_by = models.CharField("調整人員", max_length=150)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "車行台數獎金調整紀錄"
        verbose_name_plural = "車行台數獎金調整紀錄"


class LegacyImportBatch(TimeStampedModel):
    class ImportType(models.TextChoices):
        OPERATIONS = "operations", "車輛進銷貨庫存表"
        CHANNELS = "channels", "車行／網路平台名冊"

    class Status(models.TextChoices):
        PREVIEW = "preview", "待確認"
        PROCESSING = "processing", "匯入中"
        COMPLETED = "completed", "已匯入"
        FAILED = "failed", "處理失敗"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    import_type = models.CharField("匯入類型", max_length=30, choices=ImportType.choices)
    status = models.CharField(
        "批次狀態", max_length=20, choices=Status.choices, default=Status.PREVIEW
    )
    source_file = models.FileField("來源檔案", upload_to="imports/%Y/%m/")
    original_filename = models.CharField("原始檔名", max_length=255)
    file_sha256 = models.CharField("SHA-256", max_length=64, db_index=True)
    file_size = models.PositiveBigIntegerField("檔案大小")
    source_sheets = models.JSONField("來源工作表", default=list)
    preview_summary = models.JSONField("預覽摘要", default=dict)
    result_summary = models.JSONField("匯入結果", default=dict)
    uploaded_by = models.CharField("上傳人員", max_length=150)
    confirmed_by = models.CharField("確認人員", max_length=150, blank=True)
    confirmed_at = models.DateTimeField("確認時間", blank=True, null=True)
    processing_job_id = models.CharField("背景工作編號", max_length=80, blank=True)
    processing_total = models.PositiveIntegerField("預計處理筆數", default=0)
    processing_completed = models.PositiveIntegerField("已處理筆數", default=0)
    processing_started_at = models.DateTimeField("開始匯入時間", blank=True, null=True)
    processing_finished_at = models.DateTimeField("結束匯入時間", blank=True, null=True)
    processing_heartbeat_at = models.DateTimeField("最後進度時間", blank=True, null=True)
    processing_error = models.TextField("背景匯入錯誤", blank=True)
    archived_by = models.CharField("封存人員", max_length=150, blank=True)
    archived_at = models.DateTimeField("封存時間", blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "歷史資料匯入批次"
        verbose_name_plural = "歷史資料匯入批次"


class LegacyImportRow(TimeStampedModel):
    class Action(models.TextChoices):
        CREATE = "create", "新增"
        UPDATE = "update", "更新"
        SKIP = "skip", "略過"
        EXCLUDE = "exclude", "不匯入"
        CONFLICT = "conflict", "衝突"
        ERROR = "error", "錯誤"

    batch = models.ForeignKey(
        LegacyImportBatch,
        on_delete=models.CASCADE,
        related_name="rows",
        verbose_name="匯入批次",
    )
    sheet_name = models.CharField("工作表", max_length=120)
    source_row = models.PositiveIntegerField("來源列號")
    fingerprint = models.CharField("內容指紋", max_length=64, db_index=True)
    natural_key = models.CharField("比對鍵", max_length=255, blank=True, db_index=True)
    action = models.CharField("預計動作", max_length=20, choices=Action.choices)
    raw_data = models.JSONField("來源原始資料", default=dict)
    mapped_data = models.JSONField("欄位映射結果", default=dict)
    messages = models.JSONField("檢核訊息", default=list)
    excluded = models.BooleanField("人工排除", default=False)
    manually_corrected = models.BooleanField("已人工修正", default=False)
    corrected_by = models.CharField("最後修正人員", max_length=150, blank=True)
    corrected_at = models.DateTimeField("最後修正時間", blank=True, null=True)
    committed_model = models.CharField("建立資料類型", max_length=80, blank=True)
    committed_pk = models.CharField("建立資料編號", max_length=80, blank=True)

    class Meta:
        ordering = ["sheet_name", "source_row"]
        indexes = [
            models.Index(fields=["batch", "action"], name="legacy_row_batch_action_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["batch", "sheet_name", "source_row"],
                name="unique_legacy_import_source_row",
            )
        ]
        verbose_name = "歷史資料匯入列"
        verbose_name_plural = "歷史資料匯入列"


class LegacyImportCorrection(TimeStampedModel):
    class Decision(models.TextChoices):
        CORRECT = "correct", "修正後匯入"
        EXCLUDE = "exclude", "排除此列"
        RESTORE = "restore", "恢復匯入"

    row = models.ForeignKey(
        LegacyImportRow,
        on_delete=models.CASCADE,
        related_name="corrections",
        verbose_name="匯入資料列",
    )
    decision = models.CharField("處理方式", max_length=20, choices=Decision.choices)
    before_data = models.JSONField("處理前資料", default=dict)
    after_data = models.JSONField("處理後資料", default=dict)
    reason = models.TextField("處理原因")
    corrected_by = models.CharField("處理人員", max_length=150)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "歷史匯入人工修正紀錄"
        verbose_name_plural = "歷史匯入人工修正紀錄"


class LegacyImportMasterMapping(TimeStampedModel):
    class MappingType(models.TextChoices):
        VEHICLE_MODEL = "vehicle_model", "車型"
        SALES_SOURCE = "sales_source", "通路"

    source_value = models.CharField("Excel 原始名稱", max_length=200)
    normalized_source_value = models.CharField(
        "標準化名稱", max_length=200, editable=False
    )
    mapping_type = models.CharField(
        "主檔類型", max_length=30, choices=MappingType.choices
    )
    vehicle_model = models.ForeignKey(
        VehicleModel,
        on_delete=models.PROTECT,
        related_name="legacy_import_mappings",
        verbose_name="對應車型",
        blank=True,
        null=True,
    )
    sales_source = models.ForeignKey(
        SalesSource,
        on_delete=models.PROTECT,
        related_name="legacy_import_mappings",
        verbose_name="對應通路",
        blank=True,
        null=True,
    )
    ignored = models.BooleanField(
        "保留歷史文字",
        default=False,
        help_text="不建立或對應主檔；匯入時仍保留 Excel 原始文字。",
    )
    note = models.CharField("處理說明", max_length=250, blank=True)
    updated_by = models.CharField("最後處理人員", max_length=150)

    class Meta:
        ordering = ["mapping_type", "source_value"]
        constraints = [
            models.UniqueConstraint(
                fields=["mapping_type", "normalized_source_value"],
                name="unique_legacy_master_mapping",
            )
        ]
        indexes = [
            models.Index(
                fields=["mapping_type", "normalized_source_value"],
                name="legacy_master_mapping_lookup",
            )
        ]
        verbose_name = "歷史匯入主檔對應"
        verbose_name_plural = "歷史匯入主檔對應"

    def clean(self):
        errors = {}
        if self.ignored:
            if self.vehicle_model_id or self.sales_source_id:
                errors["ignored"] = "保留歷史文字時不可同時指定主檔。"
        elif self.mapping_type == self.MappingType.VEHICLE_MODEL:
            if not self.vehicle_model_id:
                errors["vehicle_model"] = "請選擇要對應的車型。"
            if self.sales_source_id:
                errors["sales_source"] = "車型對應不可指定通路。"
        elif self.mapping_type == self.MappingType.SALES_SOURCE:
            if not self.sales_source_id:
                errors["sales_source"] = "請選擇要對應的通路。"
            if self.vehicle_model_id:
                errors["vehicle_model"] = "通路對應不可指定車型。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.source_value = self.source_value.strip()
        if self.mapping_type == self.MappingType.VEHICLE_MODEL:
            self.normalized_source_value = normalize_vehicle_model_master_value(
                self.source_value
            )
        else:
            self.normalized_source_value = normalize_legacy_master_value(
                self.source_value
            )
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        if self.ignored:
            target = "保留歷史文字"
        else:
            target = self.vehicle_model or self.sales_source
        return f"{self.get_mapping_type_display()}：{self.source_value} → {target}"


class LegacySalesSnapshot(TimeStampedModel):
    order = models.OneToOneField(
        "SalesOrder",
        on_delete=models.CASCADE,
        related_name="legacy_snapshot",
        verbose_name="歷史訂單",
    )
    import_row = models.OneToOneField(
        LegacyImportRow,
        on_delete=models.PROTECT,
        related_name="sales_snapshot",
        verbose_name="匯入來源列",
    )
    historical_received_price = models.DecimalField(
        "歷史收款價", max_digits=12, decimal_places=0, default=0
    )
    cash_received = models.DecimalField("歷史現金收款", max_digits=12, decimal_places=0, default=0)
    card_received = models.DecimalField("歷史刷卡收款", max_digits=12, decimal_places=0, default=0)
    vehicle_identifier = models.CharField(
        "歷史引擎／車身號碼",
        max_length=80,
        blank=True,
        db_index=True,
    )
    sales_category = models.CharField("銷售方案分類", max_length=160, blank=True)
    raw_financials = models.JSONField("歷史收支原值", default=dict)

    class Meta:
        verbose_name = "歷史銷貨快照"
        verbose_name_plural = "歷史銷貨快照"


class SubsidyItem(TimeStampedModel):
    class Category(models.TextChoices):
        INDUSTRY = "industry", "工業局"
        ENVIRONMENT = "environment", "環境部"
        LOCAL = "local", "地方政府"
        OTHER = "other", "其他"

    class Status(models.TextChoices):
        NOT_SUBMITTED = "not_submitted", "未申請"
        # 只分未申請／已申請（使用者 2026-10-15）；補助是否跑完由人員在訂單「確認結案」判斷。
        SUBMITTED = "submitted", "已申請"

    order = models.ForeignKey(
        "SalesOrder", on_delete=models.CASCADE, related_name="subsidy_items", verbose_name="訂單"
    )
    program = models.ForeignKey(
        "SubsidyProgram", on_delete=models.SET_NULL, related_name="items", verbose_name="補助方案",
        blank=True, null=True,
    )
    category = models.CharField("類別", max_length=20, choices=Category.choices)
    item_name = models.CharField("補助項目", max_length=160)
    expected_amount = models.DecimalField("預計金額", max_digits=12, decimal_places=0, default=0)
    applied_on = models.DateField("申請日期", blank=True, null=True)
    status = models.CharField("狀態", max_length=20, choices=Status.choices, default=Status.NOT_SUBMITTED)
    note = models.CharField("備註", max_length=250, blank=True)

    class Meta:
        ordering = ["category", "id"]
        verbose_name = "補助項目"
        verbose_name_plural = "補助項目"


class SubsidyProgram(TimeStampedModel):
    """可申請的補助方案主檔（油車：新購貨物稅補助、汰舊換新；電動車：環保局、環境部、產業發展署…）；訂車時多選帶入訂單的補助項目。"""

    name = models.CharField("方案名稱", max_length=160, unique=True)
    category = models.CharField(
        "單位", max_length=20, choices=SubsidyItem.Category.choices, default=SubsidyItem.Category.OTHER
    )
    default_amount = models.DecimalField(
        "預設金額", max_digits=12, decimal_places=0, blank=True, null=True,
        help_text="可留空；帶入訂單後仍可逐筆修改金額。",
    )
    requires_old_vehicle = models.BooleanField(
        "汰舊類（需要舊車與舊車主資料）", default=False,
        help_text="勾選後，訂車選了此方案會開啟汰舊補助流程（舊車牌、舊車主與文件）。",
    )
    class VehicleKind(models.TextChoices):
        ALL = "", "油車與電動車"
        GAS = "gas", "油車"
        ELECTRIC = "electric", "電動車"

    # 訂車時只列出符合車種的方案（使用者 2026-10-13：油車與電動車的補助不同）。
    vehicle_kind = models.CharField("適用車種", max_length=10, choices=VehicleKind.choices, default="", blank=True)
    # 同一群組只能選一個，例如「各縣市環保局 新購／汰舊」。
    exclusive_group = models.CharField(
        "互斥群組", max_length=40, blank=True,
        help_text="填相同名稱的方案只能擇一，例如環保局的新購與汰舊都填「各縣市環保局」。",
    )
    active = models.BooleanField("啟用中", default=True)
    sort_order = models.PositiveSmallIntegerField("排序", default=0)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "補助方案"
        verbose_name_plural = "補助方案"

    def __str__(self):
        return self.name


class BusinessHoliday(TimeStampedModel):
    class Source(models.TextChoices):
        MANUAL = "manual", "人工設定"
        DGPA = "dgpa", "人事行政總處同步"

    date = models.DateField("日期", unique=True, db_index=True)
    name = models.CharField("假日名稱", max_length=120)
    active = models.BooleanField("排除工作日計算", default=True)
    source = models.CharField(
        "資料來源",
        max_length=20,
        choices=Source.choices,
        default=Source.MANUAL,
        db_index=True,
    )

    class Meta:
        ordering = ["date"]
        verbose_name = "國定假日"
        verbose_name_plural = "國定假日"

    def __str__(self):
        return f"{self.date}／{self.name}"


class BrandRegistrationFeeRule(TimeStampedModel):
    class CalculationType(models.TextChoices):
        FORMULA = "formula", "公式計算"
        FIXED_BUNDLE = "fixed_bundle", "固定整包金額"
        FIXED_COMPONENTS = "fixed_components", "固定分項金額"
        MANUAL = "manual", "人工輸入"

    brand = models.CharField("品牌", max_length=80)
    energy_type = models.CharField(
        "能源別",
        max_length=20,
        choices=VehicleModel.EnergyType.choices,
        default=VehicleModel.EnergyType.GAS,
    )
    electric_registration_class = models.CharField(
        "電動車領牌級別",
        max_length=20,
        choices=VehicleModel.ElectricRegistrationClass.choices,
        blank=True,
    )
    calculation_type = models.CharField("計算方式", max_length=20, choices=CalculationType.choices)
    min_cc = models.PositiveSmallIntegerField("最低排氣量", blank=True, null=True)
    max_cc = models.PositiveSmallIntegerField("最高排氣量", blank=True, null=True)
    fixed_total = models.DecimalField("固定牌險總額", max_digits=12, decimal_places=0, default=0)
    fixed_registration_fee = models.DecimalField(
        "固定領牌規費", max_digits=12, decimal_places=0, default=0
    )
    fixed_compulsory_insurance_fee = models.DecimalField(
        "固定強制險", max_digits=12, decimal_places=0, default=0
    )
    insurance_period_years = models.PositiveSmallIntegerField("強制險年期", default=1)
    effective_from = models.DateField("生效日期")
    effective_to = models.DateField("結束日期", blank=True, null=True)
    active = models.BooleanField("啟用中", default=True)
    note = models.TextField("備註", blank=True)

    class Meta:
        ordering = ["brand", "min_cc", "-effective_from"]
        constraints = [models.UniqueConstraint(fields=["brand", "energy_type", "electric_registration_class", "min_cc", "max_cc", "effective_from"], name="unique_brand_registration_fee_version")]
        indexes = [models.Index(fields=["brand", "energy_type", "effective_from"], name="brand_reg_fee_lookup")]
        verbose_name = "品牌牌險規則"
        verbose_name_plural = "品牌牌險規則"

    def clean(self):
        errors = {}
        if self.effective_to and self.effective_to < self.effective_from:
            errors["effective_to"] = "結束日期不可早於生效日期。"
        if self.min_cc and self.max_cc and self.max_cc < self.min_cc:
            errors["max_cc"] = "最高排氣量不可低於最低排氣量。"
        if self.energy_type == VehicleModel.EnergyType.ELECTRIC:
            if not self.electric_registration_class:
                errors["electric_registration_class"] = "電動車規則必須選擇輕型或重型。"
            if self.calculation_type == self.CalculationType.FORMULA:
                errors["calculation_type"] = "公式計算僅適用油車；電動車請使用固定金額或人工輸入。"
        elif self.energy_type == VehicleModel.EnergyType.LIGHT_ELECTRIC:
            self.electric_registration_class = (
                VehicleModel.ElectricRegistrationClass.LIGHT
            )
            if self.calculation_type == self.CalculationType.FORMULA:
                errors["calculation_type"] = "公式計算僅適用油車；輕型電動車請使用固定金額或人工輸入。"
        elif self.energy_type == VehicleModel.EnergyType.GAS:
            self.electric_registration_class = ""
        else:
            self.electric_registration_class = ""
            if self.calculation_type == self.CalculationType.FORMULA:
                errors["calculation_type"] = "公式計算僅適用油車；微型電動二輪車請使用固定金額或人工輸入。"
        if (
            self.calculation_type == self.CalculationType.FIXED_BUNDLE
            and not self.fixed_total
        ):
            errors["fixed_total"] = "固定整包金額必須填寫固定牌險總額。"
        if self.calculation_type == self.CalculationType.FIXED_COMPONENTS:
            if not self.fixed_registration_fee:
                errors["fixed_registration_fee"] = "固定分項金額必須填寫領牌規費。"
            if not self.fixed_compulsory_insurance_fee:
                errors["fixed_compulsory_insurance_fee"] = "固定分項金額必須填寫強制險。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.calculation_type == self.CalculationType.FIXED_COMPONENTS:
            self.fixed_total = (
                self.fixed_registration_fee
                + self.fixed_compulsory_insurance_fee
            )
        elif self.calculation_type == self.CalculationType.FIXED_BUNDLE:
            self.fixed_registration_fee = 0
            self.fixed_compulsory_insurance_fee = 0
        else:
            self.fixed_total = 0
            self.fixed_registration_fee = 0
            self.fixed_compulsory_insurance_fee = 0
        self.full_clean()
        return super().save(*args, **kwargs)


class PositionedPrintTemplate(TimeStampedModel):
    class DocumentType(models.TextChoices):
        ENVELOPE = "envelope", "信封"
        SUBMISSION = "submission", "報件單"
        TAX_DECLARATION = "tax_declaration", "減徵貨物稅聲明書"
        TAX_CONSENT = "tax_consent", "退稅同意書"
        EREADY_CHECKLIST = "eready_checklist", "eReady 交車點檢表"

    class PaperSize(models.TextChoices):
        A4 = "a4", "A4"
        A5 = "a5", "A5"
        CUSTOM = "custom", "自訂尺寸"

    class Orientation(models.TextChoices):
        PORTRAIT = "portrait", "直式"
        LANDSCAPE = "landscape", "橫式"

    name = models.CharField("範本名稱", max_length=160)
    document_type = models.CharField("文件類型", max_length=30, choices=DocumentType.choices)
    version = models.PositiveSmallIntegerField("版本", default=1)
    paper_size = models.CharField("紙張", max_length=20, choices=PaperSize.choices, default=PaperSize.A4)
    orientation = models.CharField("方向", max_length=20, choices=Orientation.choices, default=Orientation.PORTRAIT)
    width_mm = models.DecimalField("自訂寬度 mm", max_digits=7, decimal_places=2, blank=True, null=True)
    height_mm = models.DecimalField("自訂高度 mm", max_digits=7, decimal_places=2, blank=True, null=True)
    background_file = models.FileField("背景檔案", upload_to="print_templates/%Y/%m/", blank=True)
    printer_offset_x_mm = models.DecimalField("印表機水平偏移 mm", max_digits=6, decimal_places=2, default=0)
    printer_offset_y_mm = models.DecimalField("印表機垂直偏移 mm", max_digits=6, decimal_places=2, default=0)
    active = models.BooleanField("啟用中", default=True)
    note = models.TextField("備註", blank=True)

    class Meta:
        ordering = ["document_type", "-version", "name"]
        constraints = [
            models.UniqueConstraint(fields=["document_type", "version"], name="unique_positioned_template_version")
        ]
        verbose_name = "定位列印範本"
        verbose_name_plural = "定位列印範本"

    def __str__(self):
        return f"{self.get_document_type_display()}／{self.name}（v{self.version}）"

    def clean(self):
        errors = {}
        if self.paper_size == self.PaperSize.CUSTOM and (not self.width_mm or not self.height_mm):
            errors["width_mm"] = "自訂紙張必須填寫寬度與高度。"
        if errors:
            raise ValidationError(errors)


class PositionedPrintField(TimeStampedModel):
    class Alignment(models.TextChoices):
        LEFT = "left", "靠左"
        CENTER = "center", "置中"
        RIGHT = "right", "靠右"

    template = models.ForeignKey(
        PositionedPrintTemplate,
        on_delete=models.CASCADE,
        related_name="fields",
        verbose_name="範本",
    )
    field_key = models.CharField("資料欄位", max_length=80)
    label = models.CharField("內部標籤", max_length=120, blank=True)
    x_mm = models.DecimalField("左側位置 mm", max_digits=7, decimal_places=2, default=10)
    y_mm = models.DecimalField("頂端位置 mm", max_digits=7, decimal_places=2, default=10)
    width_mm = models.DecimalField("欄位寬度 mm", max_digits=7, decimal_places=2, default=60)
    font_size = models.DecimalField("字級", max_digits=5, decimal_places=1, default=10)
    alignment = models.CharField("對齊", max_length=10, choices=Alignment.choices, default=Alignment.LEFT)
    prefix = models.CharField("前置文字", max_length=100, blank=True)
    suffix = models.CharField("後置文字", max_length=100, blank=True)
    sort_order = models.PositiveSmallIntegerField("排序", default=0)
    active = models.BooleanField("顯示", default=True)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "定位列印欄位"
        verbose_name_plural = "定位列印欄位"


class VehicleSettlementCostRule(TimeStampedModel):
    vehicle_model = models.ForeignKey(
        VehicleModel,
        on_delete=models.PROTECT,
        related_name="settlement_cost_rules",
        verbose_name="車型",
    )
    amount = models.DecimalField(
        "代銷結算成本",
        max_digits=12,
        decimal_places=0,
        validators=[MinValueValidator(0)],
    )
    announced_on = models.DateField("公告日期", default=timezone.localdate)
    effective_from = models.DateField("生效日期")
    effective_to = models.DateField(
        "結束日期",
        blank=True,
        null=True,
        help_text="可留空；建立下一版本時，系統會依生效日選用最新規則。",
    )
    note = models.TextField("備註", blank=True)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = [
            "vehicle_model",
            "-effective_from",
            "-id",
        ]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "vehicle_model",
                    "effective_from",
                ],
                name="unique_settlement_cost_rule_start",
            )
        ]
        indexes = [
            models.Index(
                fields=[
                    "vehicle_model",
                    "effective_from",
                ],
                name="settlement_cost_lookup",
            )
        ]
        verbose_name = "代銷結算成本規則"
        verbose_name_plural = "代銷結算成本規則"

    @property
    def lifecycle_status(self):
        today = timezone.localdate()
        if not self.active:
            return "inactive", "已停用"
        if self.effective_from > today:
            return "scheduled", "預定生效"
        if self.effective_to and self.effective_to < today:
            return "expired", "已失效"
        return "active", "生效中"

    def clean(self):
        errors = {}
        if self.effective_to and self.effective_to < self.effective_from:
            errors["effective_to"] = "結束日期不可早於生效日期。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.vehicle_model}／{self.effective_from:%Y/%m/%d}／"
            f"{self.amount:.0f} 元"
        )


class VehicleIncentiveRule(TimeStampedModel):
    vehicle_model = models.ForeignKey(
        VehicleModel,
        on_delete=models.PROTECT,
        related_name="incentive_rules",
        verbose_name="車型",
    )
    sales_bonus = models.DecimalField(
        "實銷獎勵金",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
    )
    promotion_subsidy = models.DecimalField(
        "促銷補助金",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
    )
    installment_interest_subsidy = models.DecimalField(
        "分期補貼息",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
    )
    announced_on = models.DateField("公告日期", default=timezone.localdate)
    effective_from = models.DateField("生效日期")
    effective_to = models.DateField(
        "結束日期",
        blank=True,
        null=True,
        help_text="可留空，代表持續有效；有較新版本時會優先採用新版本。",
    )
    note = models.TextField("備註", blank=True)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        ordering = ["vehicle_model", "-effective_from", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["vehicle_model", "effective_from"],
                name="unique_incentive_rule_start",
            )
        ]
        indexes = [
            models.Index(
                fields=["vehicle_model", "effective_from"],
                name="incentive_rule_lookup",
            )
        ]
        verbose_name = "車型獎勵補助規則"
        verbose_name_plural = "車型獎勵補助規則"

    @property
    def lifecycle_status(self):
        today = timezone.localdate()
        if not self.active:
            return "inactive", "已停用"
        if self.effective_from > today:
            return "scheduled", "預定生效"
        if self.effective_to and self.effective_to < today:
            return "expired", "已失效"
        return "active", "生效中"

    def clean(self):
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValidationError({"effective_to": "結束日期不可早於生效日期。"})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.vehicle_model}／{self.effective_from:%Y/%m/%d}"


class DealerVehicleRewardPlan(TimeStampedModel):
    vehicle_model = models.ForeignKey(
        VehicleModel,
        on_delete=models.PROTECT,
        related_name="dealer_reward_plans",
        verbose_name="車型",
    )
    effective_from = models.DateField("生效日期", default=timezone.localdate)
    effective_to = models.DateField("結束日期", blank=True, null=True)
    active = models.BooleanField("啟用中", default=True)
    note = models.TextField("備註", blank=True)

    class Meta:
        ordering = ["-effective_from", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["vehicle_model", "effective_from"],
                name="unique_dealer_reward_plan_start",
            )
        ]
        verbose_name = "車行附加獎勵方案"
        verbose_name_plural = "車行附加獎勵方案"

    def clean(self):
        errors = {}
        if self.effective_to and self.effective_to < self.effective_from:
            errors["effective_to"] = "結束日期不可早於生效日期。"
        if self.active and self.vehicle_model_id and self.effective_from:
            overlap = type(self).objects.filter(
                vehicle_model_id=self.vehicle_model_id,
                active=True,
            ).exclude(pk=self.pk)
            if self.effective_to:
                overlap = overlap.filter(effective_from__lte=self.effective_to)
            overlap = overlap.filter(
                Q(effective_to__isnull=True) | Q(effective_to__gte=self.effective_from)
            )
            if overlap.exists():
                errors["effective_from"] = "此期間已有啟用中的車行附加獎勵，請先調整原方案結束日。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def lifecycle_status(self):
        today = timezone.localdate()
        if not self.active:
            return "inactive", "已停用"
        if self.effective_from > today:
            return "future", "尚未生效"
        if self.effective_to and self.effective_to < today:
            return "expired", "已到期"
        return "current", "目前採用"

    @property
    def reward_summary(self):
        return "、".join(item.display_label for item in self.items.all())

    def __str__(self):
        return f"{self.vehicle_model}／車行附加獎勵／{self.effective_from:%Y/%m/%d}"


class RewardItemFields(TimeStampedModel):
    """車行獎勵項目的共用欄位：附加獎勵方案項目、獎勵活動項目與訂單車行獎勵明細（T-149）共用。"""

    class RewardType(models.TextChoices):
        PHYSICAL = "physical", "實物"
        CASH_GIFT = "cash_gift", "紅包／現金"
        VOUCHER = "voucher", "禮券／兌換券"
        TRAVEL_POINTS = "travel_points", "旅遊點數"

    reward_type = models.CharField("類型", max_length=24, choices=RewardType.choices)
    name = models.CharField("獎勵名稱", max_length=120)
    quantity = models.DecimalField(
        "數量／金額／點數",
        max_digits=12,
        decimal_places=0,
        validators=[MinValueValidator(Decimal("1"))],
    )
    unit = models.CharField("單位", max_length=20, blank=True)
    unit_cost_snapshot = models.DecimalField(
        "單位成本快照",
        max_digits=12,
        decimal_places=0,
        validators=[MinValueValidator(Decimal("0"))],
        blank=True,
        null=True,
    )
    cost_effective_on_snapshot = models.DateField(
        "成本快照基準日",
        blank=True,
        null=True,
    )
    note = models.CharField("說明", max_length=250, blank=True)

    class Meta:
        abstract = True

    def clean(self):
        if self.catalog_item_id:
            self.reward_type = self.catalog_item.reward_type
            self.name = self.catalog_item.name
            self.unit = self.catalog_item.unit
        self.name = (self.name or "").strip()
        self.unit = (self.unit or "").strip()
        if not self.unit:
            self.unit = {
                self.RewardType.CASH_GIFT: "元",
                self.RewardType.VOUCHER: "元",
                self.RewardType.TRAVEL_POINTS: "點",
            }.get(self.reward_type, "件")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def display_quantity(self):
        return format(self.quantity.normalize(), "f")

    @property
    def display_label(self):
        return f"{self.name} {self.display_quantity} {self.unit}"

    @property
    def total_cost_snapshot(self):
        if self.unit_cost_snapshot is None:
            return None
        return self.quantity * self.unit_cost_snapshot

    def __str__(self):
        return self.display_label


class DealerVehicleRewardItem(RewardItemFields):
    plan = models.ForeignKey(
        DealerVehicleRewardPlan,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="獎勵方案",
    )
    catalog_item = models.ForeignKey(
        "DealerRewardCatalogItem",
        on_delete=models.PROTECT,
        related_name="plan_items",
        verbose_name="獎勵品項",
        blank=True,
        null=True,
    )

    class Meta:
        ordering = ["id"]
        verbose_name = "車行附加獎勵項目"
        verbose_name_plural = "車行附加獎勵項目"


class DealerRewardCatalogItem(TimeStampedModel):
    reward_type = models.CharField(
        "類型",
        max_length=24,
        choices=DealerVehicleRewardItem.RewardType.choices,
    )
    name = models.CharField("品項名稱", max_length=120)
    unit = models.CharField("預設單位", max_length=20)
    active = models.BooleanField("啟用中", default=True)
    note = models.CharField("內部備註", max_length=250, blank=True)

    class Meta:
        ordering = ["reward_type", "name", "unit"]
        constraints = [
            models.UniqueConstraint(
                fields=["reward_type", "name", "unit"],
                name="unique_dealer_reward_catalog_item",
            )
        ]
        verbose_name = "車行獎勵品項"
        verbose_name_plural = "車行獎勵品項"

    def clean(self):
        self.name = (self.name or "").strip()
        self.unit = (self.unit or "").strip()
        errors = {}
        if not self.name:
            errors["name"] = "請填寫品項名稱。"
        if not self.unit:
            errors["unit"] = "請選擇或填寫單位。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def cost_version_on(self, effective_on=None):
        effective_on = effective_on or timezone.localdate()
        versions = getattr(self, "prefetched_cost_versions", None)
        if versions is not None:
            return next(
                (
                    version
                    for version in versions
                    if version.active
                    and version.effective_from <= effective_on
                    and (
                        version.effective_to is None
                        or version.effective_to >= effective_on
                    )
                ),
                None,
            )
        return (
            self.cost_versions.filter(active=True, effective_from__lte=effective_on)
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=effective_on))
            .order_by("-effective_from", "-id")
            .first()
        )

    def __str__(self):
        return self.name


class DealerRewardCostVersion(TimeStampedModel):
    catalog_item = models.ForeignKey(
        DealerRewardCatalogItem,
        on_delete=models.CASCADE,
        related_name="cost_versions",
        verbose_name="獎勵品項",
    )
    unit_cost = models.DecimalField(
        "單位成本",
        max_digits=12,
        decimal_places=0,
        validators=[MinValueValidator(Decimal("0"))],
    )
    effective_from = models.DateField("生效日期", default=timezone.localdate)
    effective_to = models.DateField("結束日期", blank=True, null=True)
    active = models.BooleanField("啟用中", default=True)
    note = models.CharField("成本備註", max_length=250, blank=True)

    class Meta:
        ordering = ["-effective_from", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["catalog_item", "effective_from"],
                name="unique_dealer_reward_cost_start",
            )
        ]
        indexes = [
            models.Index(
                fields=["catalog_item", "effective_from"],
                name="dealer_reward_cost_lookup",
            )
        ]
        verbose_name = "車行獎勵成本版本"
        verbose_name_plural = "車行獎勵成本版本"

    def clean(self):
        errors = {}
        if self.effective_to and self.effective_to < self.effective_from:
            errors["effective_to"] = "結束日期不可早於生效日期。"
        if (
            self.active
            and self.catalog_item_id
            and self.effective_from
            and not getattr(self, "_skip_overlap_validation", False)
        ):
            overlap = type(self).objects.filter(
                catalog_item_id=self.catalog_item_id,
                active=True,
            ).exclude(pk=self.pk)
            if self.effective_to:
                overlap = overlap.filter(effective_from__lte=self.effective_to)
            overlap = overlap.filter(
                Q(effective_to__isnull=True) | Q(effective_to__gte=self.effective_from)
            )
            if overlap.exists():
                errors["effective_from"] = "此期間已有啟用中的成本版本。"
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def lifecycle_status(self):
        today = timezone.localdate()
        if not self.active:
            return "inactive", "已停用"
        if self.effective_from > today:
            return "future", "尚未生效"
        if self.effective_to and self.effective_to < today:
            return "expired", "已到期"
        return "current", "目前採用"

    def __str__(self):
        return f"{self.catalog_item}／${self.unit_cost}／{self.effective_from:%Y/%m/%d}"


CAMPAIGN_SOURCE_TYPES = (
    ("store", "本店"),
    ("dealer", "車行"),
    ("platform", "網路平台"),
)


def default_promotion_source_types():
    # 促銷補助金預設只給網路平台訂單（沿用 T-149 前的規則）；活動可另勾其他通路。
    return ["platform"]


class CampaignConditions(TimeStampedModel):
    """獎勵活動共用條件（T-149）：品牌、能源別、指定年式與期間。

    同一條件內任一符合即可、不同條件須同時符合；空白代表不限。原廠獎勵活動與車行獎勵活動共用。
    """

    name = models.CharField("活動名稱", max_length=120)
    brands = models.JSONField("品牌", default=list, blank=True)
    energy_types = models.JSONField("能源別", default=list, blank=True)
    vehicle_models = models.ManyToManyField(
        VehicleModel,
        blank=True,
        related_name="%(class)s_set",
        verbose_name="指定年式",
    )
    effective_from = models.DateField("開始日期", default=timezone.localdate)
    effective_to = models.DateField("結束日期", blank=True, null=True)
    note = models.TextField("備註", blank=True)
    active = models.BooleanField("啟用中", default=True)

    class Meta:
        abstract = True

    def clean(self):
        errors = {}
        if self.effective_to and self.effective_from and self.effective_to < self.effective_from:
            errors["effective_to"] = "結束日期不可早於開始日期。"
        brands = []
        for brand in self.brands or []:
            text = str(brand or "").strip()
            if text and text.casefold() not in {item.casefold() for item in brands}:
                brands.append(text)
        self.brands = brands
        valid_energy = {value for value, _label in VehicleModel.EnergyType.choices}
        energy_types = [value for value in dict.fromkeys(self.energy_types or []) if value]
        if any(value not in valid_energy for value in energy_types):
            errors["energy_types"] = "能源別不正確。"
        self.energy_types = energy_types
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def lifecycle_status(self):
        today = timezone.localdate()
        if not self.active:
            return "inactive", "已停用"
        if self.effective_from > today:
            return "future", "尚未開始"
        if self.effective_to and self.effective_to < today:
            return "expired", "已結束"
        return "current", "進行中"

    @property
    def energy_type_labels(self):
        labels = dict(VehicleModel.EnergyType.choices)
        return [labels.get(value, value) for value in self.energy_types or []]

    def __str__(self):
        return self.name


INCENTIVE_ITEM_CHOICES = (
    ("sales_bonus", "實銷獎勵金"),
    ("promotion_subsidy", "促銷補助金"),
    ("installment_interest_subsidy", "分期補貼息"),
)
ALL_CAMPAIGN_SOURCE_TYPES = [value for value, _label in CAMPAIGN_SOURCE_TYPES]


def default_campaign_source_types():
    # 新增活動預設三個通路全勾（T-161）；全勾＝全部通路，都不勾＝暫停。
    return list(ALL_CAMPAIGN_SOURCE_TYPES)


class IncentiveCampaign(CampaignConditions):
    """原廠獎勵與補助活動（T-149；T-161 改為項目列）：依實際領牌日套用。

    活動由多列項目（實銷獎勵金／促銷補助金／分期補貼息＋金額）組成；常態逐項取開始日最新的一筆，
    加碼全部累加。通路以整個活動為單位，都不勾＝暫停；可指定車行（比對收款車行）。
    `sales_bonus`／`promotion_subsidy`／`installment_interest_subsidy`／`promotion_source_types`
    是 2.1.0 的舊欄位，2.5.0 起不再讀寫，下一版收斂刪除。
    """

    class Kind(models.TextChoices):
        REGULAR = "regular", "常態"
        BONUS = "bonus", "加碼"

    kind = models.CharField("類型", max_length=10, choices=Kind.choices, default=Kind.REGULAR)
    sales_bonus = models.DecimalField(
        "實銷獎勵金", max_digits=12, decimal_places=0, default=0, validators=[MinValueValidator(0)],
    )
    promotion_subsidy = models.DecimalField(
        "促銷補助金", max_digits=12, decimal_places=0, default=0, validators=[MinValueValidator(0)],
    )
    installment_interest_subsidy = models.DecimalField(
        "分期補貼息", max_digits=12, decimal_places=0, default=0, validators=[MinValueValidator(0)],
    )
    source_types = models.JSONField(
        "適用通路", default=default_campaign_source_types, blank=True,
        help_text="勾選的通路才套用；三個全勾＝全部通路，都不勾＝暫停這個活動。",
    )
    dealers = models.ManyToManyField(
        SalesSource,
        blank=True,
        related_name="incentive_campaigns",
        limit_choices_to={"source_type": SalesSource.SourceType.DEALER},
        verbose_name="適用車行",
        help_text="空白代表全部車行。",
    )
    promotion_source_types = models.JSONField(
        "促銷補助適用通路",
        default=default_promotion_source_types,
        blank=True,
        help_text="促銷補助金只帶給勾選的通路；空白代表全部通路。",
    )
    announced_on = models.DateField("公告日期", default=timezone.localdate)
    conversion_batch = models.CharField(
        "資料轉換批次", max_length=40, blank=True, default="", db_default="", editable=False,
        help_text="由資料轉換建立或整理的活動（例如 T-161 整理），反向 migration 依此還原。",
    )
    legacy_rule = models.OneToOneField(
        VehicleIncentiveRule,
        on_delete=models.SET_NULL,
        related_name="campaign",
        verbose_name="轉換自車型版本",
        blank=True,
        null=True,
    )

    class Meta:
        ordering = ["-effective_from", "-id"]
        indexes = [models.Index(fields=["active", "effective_from"], name="incentive_campaign_lookup")]
        verbose_name = "原廠獎勵活動"
        verbose_name_plural = "原廠獎勵活動"

    def clean(self):
        super().clean()
        errors = {}
        valid_sources = {value for value, _label in CAMPAIGN_SOURCE_TYPES}
        values = [value for value in dict.fromkeys(self.source_types or []) if value]
        if any(value not in valid_sources for value in values):
            errors["source_types"] = "通路不正確。"
        # 依固定順序儲存（本店、車行、網路平台），比對與顯示一致。
        self.source_types = [value for value in ALL_CAMPAIGN_SOURCE_TYPES if value in values]
        if self.kind == self.Kind.BONUS and not self.effective_to:
            errors["effective_to"] = "加碼活動請填結束日期。"
        if errors:
            raise ValidationError(errors)

    def applies_to_source(self, source_type):
        return source_type in (self.source_types or [])

    @property
    def is_paused(self):
        """都不勾通路＝暫停（T-161）：不套用到任何訂單。"""
        return not self.source_types

    def applies_to_dealer(self, dealer_id):
        """指定車行時比對收款車行；沒有收款車行的單（網路平台、未指定車行的本店單）不看這個條件。"""
        dealer_ids = {dealer.pk for dealer in self.dealers.all()}
        return not dealer_ids or dealer_id is None or dealer_id in dealer_ids

    def item_amounts(self):
        """{項目: 金額}，只含有填的項目。"""
        return {item.item: item.amount for item in self.items.all()}

    @property
    def item_labels(self):
        labels = dict(INCENTIVE_ITEM_CHOICES)
        order = [value for value, _label in INCENTIVE_ITEM_CHOICES]
        rows = sorted(self.items.all(), key=lambda item: order.index(item.item))
        return [f"{labels[item.item]} {item.amount:,.0f}" for item in rows]

    @property
    def source_type_labels(self):
        labels = dict(CAMPAIGN_SOURCE_TYPES)
        return [labels[value] for value in self.source_types or [] if value in labels]


class IncentiveCampaignItem(TimeStampedModel):
    """原廠獎勵活動的項目列（T-161）：每列一個項目與金額，同一活動同一項目只能一列。"""

    campaign = models.ForeignKey(
        IncentiveCampaign, on_delete=models.CASCADE, related_name="items", verbose_name="原廠獎勵活動",
    )
    item = models.CharField("項目", max_length=40, choices=INCENTIVE_ITEM_CHOICES)
    amount = models.DecimalField("金額", max_digits=12, decimal_places=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["campaign", "item"], name="unique_incentive_campaign_item"),
        ]
        verbose_name = "原廠獎勵活動項目"
        verbose_name_plural = "原廠獎勵活動項目"

    def __str__(self):
        return f"{self.get_item_display()} {self.amount}"


class DealerRewardCampaign(CampaignConditions):
    """車行獎勵活動（T-149）：依實際領牌日套用到收款車行；符合的活動項目全部累加。"""

    dealers = models.ManyToManyField(
        SalesSource,
        blank=True,
        related_name="reward_campaigns",
        limit_choices_to={"source_type": SalesSource.SourceType.DEALER},
        verbose_name="適用車行",
        help_text="空白代表全部車行。",
    )
    legacy_plan = models.OneToOneField(
        DealerVehicleRewardPlan,
        on_delete=models.SET_NULL,
        related_name="campaign",
        verbose_name="轉換自附加獎勵方案",
        blank=True,
        null=True,
    )

    class Meta:
        ordering = ["-effective_from", "-id"]
        indexes = [models.Index(fields=["active", "effective_from"], name="dealer_reward_campaign_lookup")]
        verbose_name = "車行獎勵活動"
        verbose_name_plural = "車行獎勵活動"

    @property
    def reward_summary(self):
        return "、".join(item.display_label for item in self.items.all())


class DealerRewardCampaignItem(RewardItemFields):
    campaign = models.ForeignKey(
        DealerRewardCampaign,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="獎勵活動",
    )
    catalog_item = models.ForeignKey(
        DealerRewardCatalogItem,
        on_delete=models.PROTECT,
        related_name="campaign_items",
        verbose_name="獎勵品項",
        blank=True,
        null=True,
    )

    class Meta:
        ordering = ["id"]
        verbose_name = "車行獎勵活動項目"
        verbose_name_plural = "車行獎勵活動項目"


class VehicleColor(TimeStampedModel):
    vehicle_model = models.ForeignKey(
        VehicleModel,
        on_delete=models.PROTECT,
        related_name="colors",
        verbose_name="車型",
    )
    name = models.CharField("車色", max_length=80)
    # 原廠色碼（T-223），例如台鈴「帕瑪森白」的 W17；畫面以 label 顯示「名稱 色碼」。資料庫預設空字串，部署期間舊版照常寫入。
    code = models.CharField("色碼", max_length=20, blank=True, default="", db_default="")
    catalog_image = models.ImageField("車色展示圖片", upload_to="catalog/colors/%Y/%m/", blank=True)
    active = models.BooleanField("啟用中", default=True)

    @property
    def label(self):
        """顯示用：有色碼時「帕瑪森白 W17」，沒有就只顯示名稱。"""
        code = (self.code or "").strip()
        return f"{self.name} {code}" if code else self.name

    class Meta:
        ordering = ["vehicle_model", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["vehicle_model", "name"], name="unique_model_color"
            )
        ]
        verbose_name = "車色"
        verbose_name_plural = "車色"

    def __str__(self):
        return f"{self.vehicle_model}／{self.name}"


# 出廠年月距今超過此月數的車輛自動列為優先配車且不能關閉；未滿者可人工開啟（標示「人工」，到期後仍為人工）。
# 預設 3 個月；admin 可在「管理者工具 › 配車規則」隨時調整（services/system_settings.py）。
ALLOCATION_PRIORITY_AGE_MONTHS = 3


def allocation_priority_age_months():
    from sales.services.system_settings import allocation_priority_age_months as current
    return current()


def allocation_priority_cutoff(today=None, months=None):
    """回傳自動優先配車的出廠年月上限（YYYY/MM，含）；月份精度下確保已超過門檻月數。"""
    today = today or timezone.localdate()
    months = allocation_priority_age_months() if months is None else months
    index = today.year * 12 + today.month - 1 - (months + 1)
    return f"{index // 12:04d}/{index % 12 + 1:02d}"


def annotate_allocation_priority(queryset, today=None):
    cutoff = allocation_priority_cutoff(today)
    return queryset.annotate(
        effective_allocation_priority=models.Case(
            models.When(allocation_priority_override=True, then=models.Value(True)),
            models.When(
                manufactured_year_month__gt="",
                manufactured_year_month__lte=cutoff,
                then=models.Value(True),
            ),
            default=models.Value(False),
            output_field=models.BooleanField(),
        )
    )


class VehicleInventory(TimeStampedModel):
    class Status(models.TextChoices):
        # 放到車行仍是本店庫存，只改實際位置（current_dealer）；
        # 調給其他車行（調出）不算庫存也不算售出，記為「已調出」並保留進車紀錄（使用者 2026-10-10 確認）。
        AVAILABLE = "available", "可銷售"
        RESERVED = "reserved", "已預留"
        DELIVERED = "delivered", "已交車"
        CONDITION_ISSUE = "condition_issue", "車況異常（暫停配車）"
        SOLD = "sold", "已售出"
        TRANSFERRED_OUT = "transferred_out", "已調出"
        INACTIVE = "inactive", "停用"

    class AcquisitionType(models.TextChoices):
        # 車輛取得來源；與 current_dealer（目前放在哪個車行）無關。
        COMPANY = "company", "公司進車"
        DEALER_TRANSFER = "dealer_transfer", "車行調車"

    class Disposition(models.TextChoices):
        # 車輛離開本店的去向；Excel 進貨 M 欄「XX調走／XX調」「XX領」匯入，也可人工登錄。
        TRANSFER_OUT = "transfer_out", "調出"
        DEALER_PICKUP = "dealer_pickup", "車行領車"
        SOLD = "sold", "一般售出"

    vehicle_model = models.ForeignKey(
        VehicleModel, on_delete=models.PROTECT, verbose_name="車型"
    )
    color = models.ForeignKey(
        VehicleColor, on_delete=models.PROTECT, verbose_name="車色"
    )
    engine_number = models.CharField(
        "引擎號碼", max_length=80, blank=True, null=True, unique=True
    )
    frame_number = models.CharField(
        "車身號碼", max_length=80, blank=True, null=True, unique=True
    )
    normalized_engine_number = models.CharField(
        "標準化引擎號碼",
        max_length=80,
        blank=True,
        null=True,
        unique=True,
        editable=False,
    )
    normalized_frame_number = models.CharField(
        "標準化車身號碼",
        max_length=80,
        blank=True,
        null=True,
        unique=True,
        editable=False,
    )
    ownership_store = models.ForeignKey(
        Store,
        on_delete=models.PROTECT,
        related_name="owned_vehicles",
        verbose_name="庫存歸屬門市",
    )
    location_store = models.ForeignKey(
        Store,
        on_delete=models.PROTECT,
        related_name="located_vehicles",
        verbose_name="實際存放門市",
    )
    current_dealer = models.ForeignKey(
        SalesSource,
        on_delete=models.PROTECT,
        related_name="located_vehicles",
        verbose_name="實際位置",
        blank=True,
        null=True,
        limit_choices_to={"source_type": SalesSource.SourceType.DEALER},
        help_text="未選擇代表車輛位於本店；放在車行時請選擇車行名稱。",
    )
    received_on = models.DateField("進車日期", default=timezone.localdate)
    manufactured_year_month = models.CharField(
        "出廠年月",
        max_length=7,
        blank=True,
        validators=[
            RegexValidator(
                regex=r"^\d{4}/(0[1-9]|1[0-2])$",
                message="請使用 YYYY/MM，例如 2026/08。",
            )
        ],
        help_text="供車輛年份顯示與庫存先進先出判斷。",
    )
    status = models.CharField(
        "庫存狀態", max_length=30, choices=Status.choices, default=Status.AVAILABLE
    )
    condition_note = models.TextField("車況說明", blank=True)
    condition_photo = models.ImageField(
        "車況照片", upload_to="inventory/condition/%Y/%m/", blank=True
    )
    condition_resolution = models.TextField("處理結果", blank=True)
    registered_plate_number = models.CharField(
        "已領牌車牌", max_length=20, blank=True, editable=False,
        help_text="領牌後棄單釋回的車輛；不是新車，只能以領牌車交易再售。",
    )
    registered_on = models.DateField("原領牌日期", null=True, blank=True, editable=False)
    resale_price = models.DecimalField(
        "領牌車再售價", max_digits=12, decimal_places=0, null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    allocation_priority_override = models.BooleanField(
        "優先配車人工設定", null=True, blank=True, editable=False,
        # 1.35.2 起只寫入 True（人工開啟）或 None；help_text 保留原文以免產生空 migration。
        help_text="未設定時依出廠年月自動判斷；有值代表人員手動開啟或關閉。",
    )
    acquisition_type = models.CharField(
        "車輛來源", max_length=20, choices=AcquisitionType.choices,
        default=AcquisitionType.COMPANY,
    )
    transfer_source_name = models.CharField(
        "調車來源", max_length=120, blank=True,
        help_text="車行調車時填寫跟哪一家車行調車。",
    )
    disposition = models.CharField("去向", max_length=20, choices=Disposition.choices, blank=True)
    disposition_dealer = models.ForeignKey(
        SalesSource, on_delete=models.PROTECT, related_name="disposed_vehicles", verbose_name="去向車行",
        blank=True, null=True, limit_choices_to={"source_type": SalesSource.SourceType.DEALER},
    )
    disposition_dealer_name = models.CharField(
        "去向對象（原文）", max_length=120, blank=True,
        help_text="對不到車行主檔時保留原文，例如「工廠」或尚未建檔的車行。",
    )
    disposition_on = models.DateField("去向日期", blank=True, null=True)
    note = models.TextField("備註", blank=True)

    class Meta:
        ordering = ["-received_on", "-id"]
        verbose_name = "庫存車輛"
        verbose_name_plural = "庫存車輛"

    @property
    def identifier(self):
        return self.engine_number or self.frame_number or "尚未填寫"

    @property
    def actual_location_label(self):
        if self.current_dealer_id:
            return self.current_dealer.name
        # T-230：放在永湛等其他本店時顯示「本店：永湛」；主店馭盛仍顯示「本店」。
        from sales.services.home_stores import store_location_label

        return store_location_label(self.location_store if self.location_store_id else None)

    LEFT_STORE_STATUSES = (Status.DELIVERED, Status.SOLD, Status.TRANSFERRED_OUT)

    @property
    def has_left_store(self):
        """已交車、已售出或已調出：車已不在本店或車行，存放位置只是離開前的最後紀錄。"""
        return self.status in self.LEFT_STORE_STATUSES

    @property
    def whereabouts_label(self):
        """畫面顯示用的車輛去向（使用者 2026-10-22 T-98）：還在的車顯示存放位置，離開的車顯示去向。
        交車不改存放欄位（只改狀態），所以已離開的車不能再顯示「本店」。歷史紀錄的位置快照照舊用 actual_location_label。"""
        if self.status == self.Status.DELIVERED:
            return "已交車給客戶"
        if self.status == self.Status.TRANSFERRED_OUT:
            return f"已調出：{self.disposition_target_label}" if self.disposition_target_label else "已調出"
        if self.status == self.Status.SOLD:
            if self.disposition == self.Disposition.DEALER_PICKUP and self.disposition_target_label:
                return f"{self.disposition_target_label}已領車"
            return "已售出"
        return self.actual_location_label

    @property
    def disposition_target_label(self):
        """去向對象：對到車行主檔顯示車行名稱，否則顯示匯入原文（例如「工廠」）。"""
        if self.disposition_dealer_id:
            return self.disposition_dealer.name
        return self.disposition_dealer_name

    @property
    def is_registered_vehicle(self):
        return bool(self.registered_plate_number)

    @property
    def allocation_priority_auto(self):
        made = self.manufactured_year_month
        return bool(made) and made <= allocation_priority_cutoff()

    @property
    def allocation_priority(self):
        # 只有「人工開啟」有效；超過門檻月數一律優先、不能關閉（舊的人工關閉值不再生效）。
        return self.allocation_priority_override is True or self.allocation_priority_auto

    @property
    def allocation_priority_source_label(self):
        return "人工" if self.allocation_priority_override is True else "自動"

    def clean(self):
        errors = {}
        if self.color_id and self.vehicle_model_id:
            if self.color.vehicle_model_id != self.vehicle_model_id:
                errors["color"] = "此車色不屬於選定車型。"
        if self.vehicle_model_id:
            if self.vehicle_model.energy_type == VehicleModel.EnergyType.GAS:
                if not self.engine_number:
                    errors["engine_number"] = "油車必須填寫引擎號碼。"
                if self.frame_number:
                    errors["frame_number"] = "油車第一階段不使用車身號碼。"
            else:
                if not self.frame_number:
                    errors["frame_number"] = "電動車必須填寫車身號碼。"
                if self.engine_number:
                    errors["engine_number"] = "電動車第一階段不使用引擎號碼。"
        if (
            self.current_dealer_id
            and self.current_dealer.source_type != SalesSource.SourceType.DEALER
        ):
            errors["current_dealer"] = "實際位置只能選擇車行。"
        self.transfer_source_name = (self.transfer_source_name or "").strip()
        if self.acquisition_type == self.AcquisitionType.DEALER_TRANSFER:
            if not self.transfer_source_name:
                errors["transfer_source_name"] = "車行調車請填寫跟哪一家車行調車。"
        else:
            self.transfer_source_name = ""
        if errors:
            raise ValidationError(errors)

    @property
    def acquisition_label(self):
        if self.acquisition_type == self.AcquisitionType.DEALER_TRANSFER:
            return f"調車｜{self.transfer_source_name}"
        return "公司進車"

    def save(self, *args, **kwargs):
        self.engine_number = self.engine_number.strip().upper() if self.engine_number else None
        self.frame_number = self.frame_number.strip().upper() if self.frame_number else None
        self.normalized_engine_number = normalize_vehicle_identifier(self.engine_number)
        self.normalized_frame_number = normalize_vehicle_identifier(self.frame_number)
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.vehicle_model} {self.color.label}／{self.identifier}"


class VehicleInventoryHistory(TimeStampedModel):
    class EventType(models.TextChoices):
        CREATED = "created", "建立庫存"
        UPDATED = "updated", "更新資料"
        TRANSFERRED = "transferred", "調度車輛"

    vehicle = models.ForeignKey(
        VehicleInventory,
        on_delete=models.CASCADE,
        related_name="history_entries",
        verbose_name="庫存車輛",
    )
    event_type = models.CharField(
        "異動類型", max_length=20, choices=EventType.choices
    )
    actor_name = models.CharField("異動人員", max_length=150, blank=True)
    reason = models.TextField("異動原因", blank=True)
    changes = models.JSONField("異動內容", default=dict, blank=True)
    status_snapshot = models.CharField(
        "當下狀態", max_length=30, choices=VehicleInventory.Status.choices
    )
    location_store_snapshot = models.ForeignKey(
        Store,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="當下位置",
    )
    location_label_snapshot = models.CharField("當下實際位置", max_length=120, blank=True)
    condition_note_snapshot = models.TextField("當下車況", blank=True)
    condition_resolution_snapshot = models.TextField("當下處理結果", blank=True)
    condition_photo_snapshot = models.ImageField(
        "當下車況照片",
        upload_to="inventory/history/%Y/%m/",
        blank=True,
    )
    from_location = models.ForeignKey(
        Store,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="調出位置",
    )
    from_location_label = models.CharField("調出實際位置", max_length=120, blank=True)
    to_location = models.ForeignKey(
        Store,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="調入位置",
    )
    to_location_label = models.CharField("調入實際位置", max_length=120, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "庫存異動紀錄"
        verbose_name_plural = "庫存異動紀錄"

    def __str__(self):
        return f"{self.vehicle.identifier}／{self.get_event_type_display()}"


def record_vehicle_history(vehicle, *, actor_name, reason, before_status, order_number=""):
    """庫存狀態異動一律留痕，含配車、改配、交車、取消與結案。"""
    changes = {"庫存狀態": {"before": before_status, "after": vehicle.status}}
    if order_number:
        changes["訂單"] = order_number
    return VehicleInventoryHistory.objects.create(
        vehicle=vehicle, event_type=VehicleInventoryHistory.EventType.UPDATED, actor_name=actor_name or "系統",
        reason=reason, changes=changes, status_snapshot=vehicle.status,
        location_store_snapshot=vehicle.location_store, location_label_snapshot=vehicle.actual_location_label,
        condition_note_snapshot=vehicle.condition_note, condition_resolution_snapshot=vehicle.condition_resolution,
    )


class VehicleTransferSignoff(TimeStampedModel):
    """調車簽收：同一車行一次調走多台時，領車人在店內裝置簽名一次。

    只能在登入後的店內平板／手機簽署，不產生對外簽署連結（使用者 2026-10-10 決定）。
    可先「預備調車」存成待簽收，等人來再簽；不記錄領車人姓名電話，直接簽名。
    簽署後車輛改為已調出；作廢只保留紀錄並把仍為已調出的車改回可銷售。
    """

    class Status(models.TextChoices):
        PENDING = "pending", "待簽收"
        SIGNED = "signed", "已簽收"

    status = models.CharField("狀態", max_length=10, choices=Status.choices, default=Status.SIGNED, db_index=True)

    dealer = models.ForeignKey(
        SalesSource,
        on_delete=models.PROTECT,
        related_name="transfer_signoffs",
        verbose_name="調往車行",
        blank=True,
        null=True,
        limit_choices_to={"source_type": SalesSource.SourceType.DEALER},
    )
    dealer_name = models.CharField("調往對象", max_length=120)
    vehicles = models.ManyToManyField(
        VehicleInventory, related_name="transfer_signoffs", verbose_name="調出車輛"
    )
    vehicles_snapshot = models.JSONField("簽署當下車輛", default=list, editable=False)
    company_snapshot = models.JSONField("簽收單公司抬頭", default=dict, editable=False)
    signer_name = models.CharField("領車人", max_length=60, blank=True)
    signer_phone = models.CharField("領車人電話", max_length=30, blank=True)
    note = models.CharField("備註", max_length=200, blank=True)
    signature_image = models.FileField(
        "簽名", upload_to="inventory/transfer-signoffs/%Y/%m/", blank=True, editable=False
    )
    signed_pdf = models.FileField(
        "簽收單", upload_to="inventory/transfer-signoffs/%Y/%m/", blank=True, editable=False
    )
    fingerprint = models.CharField("內容指紋", max_length=64, blank=True, editable=False)
    pdf_sha256 = models.CharField("簽收單 SHA-256", max_length=64, blank=True, editable=False)
    signed_at = models.DateTimeField("簽署時間", blank=True, null=True, editable=False)
    prepared_by = models.CharField("預備人員", max_length=150, blank=True, editable=False)
    staff = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="經手帳號",
        null=True,
        editable=False,
    )
    staff_name = models.CharField("經手人", max_length=60, editable=False)
    client_ip = models.CharField("簽署 IP", max_length=64, blank=True, editable=False)
    user_agent = models.CharField("簽署裝置", max_length=300, blank=True, editable=False)
    voided_at = models.DateTimeField("作廢時間", blank=True, null=True, editable=False)
    voided_by = models.CharField("作廢人員", max_length=150, blank=True, editable=False)
    void_reason = models.CharField("作廢原因", max_length=300, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "調車簽收"
        verbose_name_plural = "調車簽收"

    def __str__(self):
        return f"{self.number}／{self.dealer_name}"

    @property
    def number(self):
        if not self.pk:
            return "TS（未建立）"
        return f"TS{timezone.localtime(self.signed_at or self.created_at):%Y%m%d}-{self.pk:04d}"

    @property
    def is_pending(self):
        return self.status == self.Status.PENDING

    @property
    def is_voided(self):
        return self.voided_at is not None


class ActiveSalesOrderManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class SignatureMethod(models.TextChoices):
    PAPER = "paper", "紙本上傳"
    ELECTRONIC = "electronic", "電子簽署"


class SalesOrder(TimeStampedModel):
    objects = ActiveSalesOrderManager()
    all_objects = models.Manager()
    deleted_at = models.DateTimeField("刪除時間", null=True, blank=True, db_index=True, editable=False)
    deleted_by = models.CharField("刪除人員", max_length=150, blank=True, editable=False)
    deletion_reason = models.CharField("刪除原因", max_length=500, blank=True, editable=False)
    deletion_requested_at = models.DateTimeField("刪除申請時間", null=True, blank=True, db_index=True, editable=False)
    deletion_requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="order_deletion_requests", editable=False)
    deletion_request_reason = models.CharField("刪除申請原因", max_length=500, blank=True, editable=False)
    deletion_effects = models.JSONField("刪除影響快照", default=dict, blank=True, editable=False)

    @property
    def display_status(self):
        if self.deletion_requested_at:
            return "刪除確認中"
        if self.awaiting_close:
            return "已交車／待結案"
        if self.is_closed:
            return "已結案"
        if self.is_returned_after_delivery:
            return "已退車"
        return self.status_label

    # T-430 C-09（使用者 2026-12-04）：畫面上的站名和營運總表一致（待配車／待領牌／待交車）；
    # Status.choices 不改（PDF、異動紀錄、匯出照舊用 get_status_display）。
    STATUS_STAGE_LABELS = {"allocated": "待領牌"}

    @property
    def status_label(self):
        # 中古車的領牌站叫「過戶」（T-469 Q1=A）：只改單張訂單的顯示；篩選、營運總表、匯出照舊叫「待領牌」。
        if self.status == self.Status.ALLOCATED and self.is_used_transaction:
            return f"待{self.registration_step_name}"
        # 中古車的配車步驟是「確認車輛資料」（T-482 Q4）：同樣只改單張訂單的顯示，篩選、營運總表、匯出照舊叫「待配車」。
        if self.status == self.Status.ALLOCATION_PENDING and self.is_used_transaction:
            return "待確認車輛資料"
        return self.STATUS_STAGE_LABELS.get(self.status) or self.get_status_display()

    @property
    def is_returned_after_delivery(self):
        """交車後退車沿用例外結案狀態；領牌後棄單不會有交車紀錄，以此區分。"""
        return self.status == self.Status.EXCEPTION_CLOSED and bool(self.delivered_at or self.delivered_by)

    @property
    def display_status_code(self):
        if self.deletion_requested_at:
            return "deletion_pending"
        return "close_pending" if self.awaiting_close else self.status

    @property
    def is_closed(self):
        return bool(self.closed_at) and self.is_delivered

    @property
    def awaiting_close(self):
        """已完成交車與領牌、還沒由人員確認結案：列表顯示為已交車／待結案，不改訂單狀態。"""
        return self.status == self.Status.COMPLETED and not self.closed_at

    @transaction.atomic
    def mark_closed(self, actor_name):
        """人員確認結案；不檢查文件或補助（使用者 2026-10-15：按了就給過）。"""
        self.lock_for_update()
        self.refresh_from_db(fields=["closed_at", "closed_by"])
        if not self.is_delivered:
            raise ValidationError("尚未交車的訂單不能結案。")
        # 一定先領牌才交車（使用者 2026-11-23 T-298）：結案也要先確認領牌；Excel 匯入單是已結清的歷史，不擋。
        if not self.is_registration_complete and not hasattr(self, "legacy_snapshot"):
            raise ValidationError("尚未確認領牌的訂單不能結案。")
        if self.closed_at:
            raise ValidationError("此訂單已結案。")
        now = timezone.now()
        # 只寫結案欄位，不經整單驗證，歷史資料不完整也能結案。
        type(self).all_objects.filter(pk=self.pk).update(closed_at=now, closed_by=actor_name, updated_at=now)
        self.closed_at, self.closed_by = now, actor_name
        OrderEvent.objects.create(order=self, event_type="order_closed", description="確認結案", actor_name=actor_name)

    @transaction.atomic
    def reopen_closed(self, actor_name):
        self.lock_for_update()
        self.refresh_from_db(fields=["closed_at", "closed_by"])
        if not self.closed_at:
            raise ValidationError("此訂單尚未結案。")
        now = timezone.now()
        type(self).all_objects.filter(pk=self.pk).update(closed_at=None, closed_by="", updated_at=now)
        self.closed_at, self.closed_by = None, ""
        OrderEvent.objects.create(order=self, event_type="order_reopened", description="撤回結案，回到已交車", actor_name=actor_name)

    class TransactionType(models.TextChoices):
        REGULAR_NEW = "regular_new", "一般新車"
        REGISTERED = "registered", "領牌車"
        TEST_RIDE = "test_ride", "試乘車"
        PRIZE = "prize", "中獎車"
        PROXY_DELIVERY = "proxy_delivery", "代交車"
        USED = "used", "中古車交易"
        OTHER = "other", "其他"

    # 不計業績的交易類型（T-320，使用者 2026-11-25 定案）：代交車、中獎車只能本店現金單，
    # 車價收入與車輛成本固定 0，不算業績、銷售速度、平均車價與本店人員傭金；庫存、配車、簽署、補助照舊。
    NON_PERFORMANCE_TRANSACTION_TYPES = (TransactionType.PROXY_DELIVERY, TransactionType.PRIZE)
    # 不計台數的交易類型（T-443，使用者 2026-12-07）：上面兩類再加中古車。中古車不算台數，但車價、成本、淨利照算，
    # 所以只用在台數類口徑（營運總表台數、人員業績、賣速、平均車價等）；代交車、中獎車的收支規則仍只看上面那組。
    NON_UNIT_TRANSACTION_TYPES = NON_PERFORMANCE_TRANSACTION_TYPES + (TransactionType.USED,)
    # 中古車收款不能刷卡（T-464，使用者 2026-12-08 選 A）：訂金、收款列、交車尾款都擋；表單與模型共用這組。
    # 收款列的方式存中文（「刷卡」），訂金存代碼（card）。
    USED_CARD_RECEIPT_METHOD = "刷卡"
    USED_CARD_RECEIPT_ERROR = "中古車的收款不能刷卡，請選現金、匯款或其他。"
    # 退款也不能刷卡（T-469）：取消結算、例外結案、溢收退款、交車後退車的表單與 create_refund_entry 共用。
    USED_CARD_REFUND_ERROR = "中古車的退款不能刷卡，請選現金、匯款或其他。"

    class SourceType(models.TextChoices):
        STORE = "store", "本店"
        DEALER = "dealer", "車行"
        PLATFORM = "platform", "網路平台"

    class OwnerType(models.TextChoices):
        LOCAL = "local", "本國自然人"
        FOREIGN = "foreign", "外籍／居留者"
        COMPANY = "company", "法人"

    class PaymentType(models.TextChoices):
        CASH = "cash", "現金"
        INSTALLMENT = "installment", "分期"
        CARD = "card", "刷卡"

    class PaymentSplitMethod(models.TextChoices):
        CASH = "cash", "現金"
        CARD = "card", "刷卡"
        TRANSFER = "transfer", "匯款"
        INSTALLMENT = "installment", "分期"

    class DiscountStatus(models.TextChoices):
        NONE = "", "未申請"
        PENDING = "pending", "待確認"
        APPROVED = "approved", "已核准"
        REJECTED = "rejected", "未採用"

    class PaymentMethod(models.TextChoices):
        CASH = "cash", "現金"
        TRANSFER = "transfer", "匯款"
        CARD = "card", "刷卡"
        OTHER = "other", "其他"

    class CompulsoryInsurancePeriod(models.IntegerChoices):
        ONE_YEAR = 1, "一年"
        TWO_YEARS = 2, "兩年"
        # 電動類固定牌險規則用（例如微型電動二輪車 3 年整包）；油車公式只支援一、兩年。
        THREE_YEARS = 3, "三年"

    class PlateChoice(models.TextChoices):
        # 待確認：接單時客人還沒決定要不要選號（使用者 2026-10-15）。
        PENDING = "pending", "待確認"
        NONE = "none", "不選號"
        WATCH = "watch", "指定號碼"
        PREFERENCE = "preference", "一般領牌偏好"

    class DeliveryMethod(models.TextChoices):
        STORE_PICKUP = "store_pickup", "客人來店取車"
        DEALER_PICKUP = "dealer_pickup", "車行領車"
        DIRECT_DELIVERY = "direct_delivery", "送至指定地點"
        CARRIER = "carrier", "委託託運公司"

    class Status(models.TextChoices):
        DRAFT = "draft", "草稿"
        ALLOCATION_PENDING = "allocation_pending", "待配車"
        ALLOCATED = "allocated", "已配車"
        DELIVERY_PENDING = "delivery_pending", "待交車"
        DELIVERED_DOCS_PENDING = "delivered_docs_pending", "已交車／待領牌"
        COMPLETED = "completed", "已完成"
        CANCEL_REFUND_PENDING = "cancel_refund_pending", "取消待退款"
        CANCELLED = "cancelled", "已取消／已退款"
        EXCEPTION_CLOSED = "exception_closed", "例外結案（領牌後棄單）"

    # 各流程方法（接單、配車、領牌、交車、取消、結案）的合法狀態轉移；集中一處供稽核與測試。
    STATUS_TRANSITIONS = {
        Status.DRAFT: {Status.ALLOCATION_PENDING, Status.CANCELLED, Status.CANCEL_REFUND_PENDING},
        Status.ALLOCATION_PENDING: {Status.ALLOCATED, Status.CANCELLED, Status.CANCEL_REFUND_PENDING},
        Status.ALLOCATED: {
            Status.ALLOCATION_PENDING, Status.ALLOCATED, Status.DELIVERY_PENDING, Status.COMPLETED,
            Status.CANCELLED, Status.CANCEL_REFUND_PENDING, Status.EXCEPTION_CLOSED,
        },
        # 一定先領牌才交車（使用者 2026-11-23 T-298）：交車一律進已完成，不再進入已交車／待領牌；
        # 舊狀態保留，離開它的轉移照舊。
        Status.DELIVERY_PENDING: {Status.COMPLETED, Status.EXCEPTION_CLOSED},
        # 交車後退車（admin，services/order_return.py）沿用例外結案，不另設狀態。
        Status.DELIVERED_DOCS_PENDING: {Status.COMPLETED, Status.EXCEPTION_CLOSED},
        Status.CANCEL_REFUND_PENDING: {Status.CANCELLED, Status.ALLOCATION_PENDING},
        Status.COMPLETED: {Status.EXCEPTION_CLOSED},
        Status.CANCELLED: set(),
        Status.EXCEPTION_CLOSED: set(),
    }

    def ensure_transition(self, new_status, current=None):
        current = self.status if current is None else current
        if current != new_status and new_status not in self.STATUS_TRANSITIONS.get(current, set()):
            labels = dict(self.Status.choices)
            raise ValidationError(f"訂單目前為「{labels.get(current, current)}」，不能轉為「{labels.get(new_status, new_status)}」。")

    class InstallmentStatus(models.TextChoices):
        NONE = "", "未送件"
        SUBMITTED = "submitted", "審核中"
        APPROVED = "approved", "已核准"
        REJECTED = "rejected", "未核准"

    number = models.CharField("訂單編號", max_length=24, unique=True, editable=False)
    submission_key = models.UUIDField(null=True, blank=True, unique=True, editable=False)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="submitted_orders", verbose_name="下單帳號")
    print_company = models.ForeignKey(PrintCompany, on_delete=models.PROTECT, null=True, blank=True, verbose_name="開單公司")
    print_company_snapshot = models.JSONField(default=dict, blank=True, verbose_name="訂購單公司資料留存")
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="accepted_orders", verbose_name="接單人")
    accepted_name = models.CharField("接單人名稱快照", max_length=160, blank=True)
    accepted_at = models.DateTimeField("接單時間", null=True, blank=True)
    trade_in_intent = models.CharField("是否有汰舊", max_length=12, choices=(("unknown", "待確認"), ("yes", "是"), ("no", "否")), default="unknown")
    cash_receivable_v2 = models.BooleanField(default=False, editable=False)
    order_date = models.DateField("訂單日期", default=timezone.localdate)
    established_on = models.DateField("訂單成立日期", default=timezone.localdate, null=True, blank=True, editable=False, db_index=True)
    source_type = models.CharField(
        "訂單來源", max_length=20, choices=SourceType.choices, default=SourceType.STORE
    )
    source = models.ForeignKey(
        SalesSource,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name="來源名稱",
    )
    commission_recipient = models.ForeignKey(
        SalesSource, on_delete=models.PROTECT, blank=True, null=True,
        related_name="credited_orders", verbose_name="台數與傭金歸屬車行",
        limit_choices_to={"source_type": SalesSource.SourceType.DEALER},
    )
    status = models.CharField(
        "訂單狀態",
        max_length=32,
        choices=Status.choices,
        default=Status.DRAFT,
    )

    owner_type = models.CharField(
        "車主類型", max_length=20, choices=OwnerType.choices, default=OwnerType.LOCAL
    )
    owner_name = models.CharField("車主姓名／公司名稱", max_length=160)
    owner_name_en = models.CharField("英文姓名", max_length=160, blank=True)
    owner_phone = models.CharField("電話", max_length=30, blank=True)
    owner_email = models.EmailField("Email", blank=True)
    owner_birth_date = models.DateField("生日", blank=True, null=True)
    owner_nationality = models.CharField("國籍", max_length=80, blank=True)
    owner_address = models.TextField("戶籍／公司地址", blank=True)
    owner_id_number = models.CharField("證件號碼／統一編號", max_length=40, blank=True)
    residence_expiry = models.DateField("居留期限", blank=True, null=True)
    id_front = models.ImageField("證件正面", upload_to="orders/id/%Y/%m/", blank=True)
    id_back = models.ImageField("證件反面", upload_to="orders/id/%Y/%m/", blank=True)
    # T-190：原始照片不動，只存裁切四角與上緣（格式見 services/id_card_crop.py）；NULL＝尚未裁切。
    id_front_crop = models.JSONField("證件正面裁切", blank=True, null=True)
    id_back_crop = models.JSONField("證件反面裁切", blank=True, null=True)
    id_verified = models.BooleanField("已人工核對證件", default=False)
    id_verified_at = models.DateTimeField("證件核對時間", blank=True, null=True)

    vehicle_model = models.ForeignKey(
        VehicleModel, on_delete=models.PROTECT, verbose_name="車型"
    )
    color = models.ForeignKey(
        VehicleColor, on_delete=models.PROTECT, verbose_name="車色"
    )
    allocated_vehicle = models.OneToOneField(
        VehicleInventory,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        related_name="active_order",
        verbose_name="已配車輛",
    )
    transaction_type = models.CharField(
        "交易類型",
        max_length=20,
        choices=TransactionType.choices,
        default=TransactionType.REGULAR_NEW,
        db_index=True,
        help_text="用來區分一般新車、領牌車、試乘車、中獎車、代交車或中古車交易；代交車、中獎車不計業績。",
    )
    registration_date = models.DateField("實際領牌日期", blank=True, null=True)
    # 中古車的引擎／車身號碼（T-443，選填）：中古車不占新車庫存，號碼記在訂單上；資料庫預設空字串，部署期間舊版照常寫入。
    used_vehicle_identifier = models.CharField(
        "中古車引擎／車身號碼", max_length=60, blank=True, default="", db_default=""
    )
    registration_county = models.CharField(
        "領牌縣市",
        max_length=10,
        choices=TaiwanCounty.choices,
        blank=True,
    )
    compulsory_insurance_period = models.PositiveSmallIntegerField(
        "強制險期間",
        choices=CompulsoryInsurancePeriod.choices,
        default=CompulsoryInsurancePeriod.ONE_YEAR,
    )
    registration_rate_class = models.CharField(
        "領牌費率級距", max_length=10, blank=True
    )
    registration_plate_fee = models.DecimalField(
        "號牌費", max_digits=12, decimal_places=0, default=0
    )
    registration_license_fee = models.DecimalField(
        "行照費", max_digits=12, decimal_places=0, default=0
    )
    registration_inspection_fee = models.DecimalField(
        "檢驗費", max_digits=12, decimal_places=0, default=0
    )
    road_maintenance_fee = models.DecimalField(
        "公路養管費", max_digits=12, decimal_places=0, default=0
    )
    license_tax_fee = models.DecimalField(
        "使用牌照稅", max_digits=12, decimal_places=0, default=0
    )
    compulsory_insurance_fee = models.DecimalField(
        "強制險", max_digits=12, decimal_places=0, default=0
    )
    plate_selection_fee = models.DecimalField(
        "選號費", max_digits=12, decimal_places=0, default=0
    )
    lien_registration_fee = models.DecimalField(
        "動保設定費", max_digits=12, decimal_places=0, default=0
    )
    registration_calculated_total = models.DecimalField(
        "系統試算牌險合計",
        max_digits=12,
        decimal_places=0,
        default=0,
    )
    registration_fee_variance_confirmed_at = models.DateTimeField(
        "牌險差額確認時間", blank=True, null=True, editable=False
    )
    registration_fee_variance_confirmed_by = models.CharField(
        "牌險差額確認人員", max_length=150, blank=True, editable=False
    )
    registration_fee_variance_confirmed_calculated_total = models.DecimalField(
        "已確認系統牌險金額",
        max_digits=12,
        decimal_places=0,
        blank=True,
        null=True,
        editable=False,
    )
    registration_fee_variance_confirmed_actual_total = models.DecimalField(
        "已確認實際牌險金額",
        max_digits=12,
        decimal_places=0,
        blank=True,
        null=True,
        editable=False,
    )

    # 計價基準：由付款方式明細推導（有分期＝分期，全刷卡＝刷卡，其餘＝現金），決定帶現金價或分期價與分期撥款。
    payment_type = models.CharField(
        "計價基準",
        max_length=20,
        choices=PaymentType.choices,
        default=PaymentType.CASH,
    )
    # 付款方式可多筆（使用者 2026-10-16）：[{"method": "cash", "amount": 20000}, ...]，車價＝各筆加總。
    payment_splits = models.JSONField("付款方式", default=list, blank=True)
    vehicle_price = models.DecimalField(
        "車價", max_digits=12, decimal_places=0, default=0
    )
    vehicle_price_adjustment_reason = models.TextField(
        "車價調整原因",
        blank=True,
        help_text="成交車價與售價版本不同時，記錄本次人工調整原因。",
    )
    price_version = models.ForeignKey(
        VehiclePriceVersion,
        on_delete=models.PROTECT,
        related_name="orders",
        verbose_name="訂單售價版本",
        blank=True,
        null=True,
        editable=False,
    )
    price_snapshot = models.JSONField(
        "訂單售價快照",
        default=dict,
        blank=True,
        editable=False,
    )
    price_snapshot_locked_at = models.DateTimeField(
        "售價快照保存時間",
        blank=True,
        null=True,
        editable=False,
    )
    dealer_reward_snapshot = models.JSONField(
        "車行附加獎勵快照",
        default=dict,
        blank=True,
        editable=False,
        help_text="建立訂單時適用的車行附加獎勵方案；空白表示舊訂單，顯示時依日期查詢主檔。",
    )
    dealer_reward_snapshot_locked_at = models.DateTimeField(
        "附加獎勵快照保存時間",
        blank=True,
        null=True,
        editable=False,
    )
    plate_insurance_fee = models.DecimalField(
        "實際牌險合計", max_digits=12, decimal_places=0, default=0
    )
    # 牌險費三種狀態由輸入推導、不讓人員選（使用者 2026-10-19）：空白＝照系統試算（本欄 True，牌險費存試算值、領牌時重算）；
    # 填 0＝不向客人收；填正數＝照填的金額收。既有訂單預設 False，依金額判斷，不重算。
    plate_insurance_auto = models.BooleanField("牌險費照系統試算", default=False, editable=False)
    installment_opening_fee = models.DecimalField(
        "分期開辦費", max_digits=12, decimal_places=0, default=0
    )
    deposit_amount = models.DecimalField(
        "訂金", max_digits=12, decimal_places=0, default=0
    )
    deposit_date = models.DateField(
        "訂金日期", default=timezone.localdate, blank=True, null=True
    )
    deposit_method = models.CharField(
        "訂金付款方式",
        max_length=20,
        choices=PaymentMethod.choices,
        blank=True,
    )
    calculated_balance = models.DecimalField(
        "系統試算尾款", max_digits=12, decimal_places=0, default=0, editable=False
    )
    actual_balance = models.DecimalField(
        "實際尾款", max_digits=12, decimal_places=0, default=0
    )
    balance_adjustment_reason = models.TextField("尾款調整原因", blank=True)

    installment_company = models.CharField("分期公司", max_length=100, blank=True)
    installment_custom = models.BooleanField("其他／自訂分期", default=False)
    installment_company_master = models.ForeignKey(
        InstallmentCompany,
        on_delete=models.SET_NULL,
        related_name="orders",
        verbose_name="分期公司主檔",
        blank=True,
        null=True,
        editable=False,
    )
    approved_discount_amount = models.DecimalField(
        "內部核准折扣", max_digits=12, decimal_places=0, default=0, editable=False
    )
    discount_requested_amount = models.DecimalField(
        "申請折扣金額", max_digits=12, decimal_places=0, default=0, editable=False
    )
    discount_reason = models.CharField("折扣原因", max_length=250, blank=True, editable=False)
    discount_status = models.CharField(
        "折扣狀態", max_length=20, choices=DiscountStatus.choices, blank=True, editable=False
    )
    discount_basis_total = models.DecimalField("申請折扣時的原總價", max_digits=12, decimal_places=0, blank=True, null=True, editable=False)
    discount_requested_at = models.DateTimeField("折扣申請時間", blank=True, null=True, editable=False)
    discount_requested_by = models.CharField("折扣申請人", max_length=150, blank=True, editable=False)
    discount_decided_at = models.DateTimeField("折扣確認時間", blank=True, null=True, editable=False)
    discount_decided_by = models.CharField("折扣確認人", max_length=150, blank=True, editable=False)
    discount_decision_note = models.CharField("折扣確認備註", max_length=250, blank=True, editable=False)
    # T-257：店內自己看的優惠備註，只在建單優惠區塊與訂單頁內部折扣卡顯示；不印訂購單、不進總覽／匯出／報表。
    discount_internal_note = models.CharField(
        "優惠備註（內部）", max_length=250, blank=True, default="", db_default="", editable=False
    )
    installment_plan_option = models.ForeignKey(
        InstallmentPlanOption,
        on_delete=models.SET_NULL,
        related_name="orders",
        verbose_name="套用分期方案",
        blank=True,
        null=True,
        editable=False,
    )
    installment_plan_snapshot = models.JSONField(
        "分期方案快照", default=dict, blank=True, editable=False
    )
    installment_amount = models.DecimalField(
        "分期申請金額", max_digits=12, decimal_places=0, default=0
    )
    installment_periods = models.PositiveSmallIntegerField("分期期數", default=0)
    installment_monthly = models.DecimalField(
        "每期金額", max_digits=12, decimal_places=0, default=0
    )
    installment_applied_on = models.DateField("分期申請日期", blank=True, null=True)
    installment_status = models.CharField(
        "分期狀態", max_length=30, blank=True, choices=InstallmentStatus.choices, default=InstallmentStatus.NONE,
    )
    installment_decided_on = models.DateField("核准／拒絕日期", blank=True, null=True)

    is_trade_in_subsidy = models.BooleanField("申請汰舊／政府補助", default=False)
    old_owner_same_as_owner = models.BooleanField(
        "新舊車主為同一人", default=True
    )
    trade_in_plate = models.CharField("舊車車牌", max_length=20, blank=True)
    old_owner_name = models.CharField("舊車主姓名", max_length=160, blank=True)
    old_owner_id_number = models.CharField(
        "舊車主身分證字號", max_length=40, blank=True
    )
    old_owner_phone = models.CharField("舊車主電話", max_length=50, blank=True)
    old_owner_household_address = models.CharField("舊車主戶籍", max_length=255, blank=True)
    old_owner_ocr_name = models.CharField(
        "OCR 辨識舊車主姓名", max_length=160, blank=True
    )
    old_owner_ocr_id_number = models.CharField(
        "OCR 辨識舊車主身分證字號", max_length=40, blank=True
    )
    subsidy_type = models.CharField("補助類型", max_length=120, blank=True)
    old_vehicle_valuation = models.DecimalField(
        "舊車估價", max_digits=12, decimal_places=0, default=0
    )
    old_vehicle_tax = models.DecimalField(
        "舊車未繳稅金", max_digits=12, decimal_places=0, default=0
    )

    plate_choice = models.CharField(
        "選號方式",
        max_length=20,
        choices=PlateChoice.choices,
        default=PlateChoice.NONE,
    )
    watched_numbers = models.TextField("指定號碼與志願序", blank=True)
    plate_preference_note = models.TextField("領牌偏好備註", blank=True)
    final_plate_number = models.CharField("最終車牌號碼", max_length=20, blank=True)
    registration_completed_at = models.DateTimeField(
        "領牌完成時間", blank=True, null=True
    )
    registration_completed_by = models.CharField(
        "領牌完成人員", max_length=150, blank=True
    )

    delivery_method = models.CharField(
        "交車方式", max_length=30, choices=DeliveryMethod.choices, blank=True
    )
    delivery_destination = models.CharField(
        "送達地點／託運目的地", max_length=250, blank=True
    )
    delivered_at = models.DateTimeField(
        "實際交車時間", blank=True, null=True, db_index=True
    )
    delivered_by = models.CharField("交車完成人員", max_length=150, blank=True)
    cancellation_requested_at = models.DateTimeField(
        "取消申請時間", blank=True, null=True
    )
    cancellation_requested_by = models.CharField(
        "取消登記人員", max_length=150, blank=True
    )
    cancellation_reason = models.CharField("取消原因", max_length=250, blank=True)
    cancellation_note = models.TextField("取消說明", blank=True)
    refund_amount = models.DecimalField(
        "退款金額", max_digits=12, decimal_places=0, default=0
    )
    refund_completed_on = models.DateField("退款完成日期", blank=True, null=True)
    refund_method = models.CharField(
        "退款方式", max_length=20, choices=PaymentMethod.choices, blank=True
    )
    refund_reference = models.CharField("退款帳號／交易資訊", max_length=250, blank=True)
    refund_proof = models.FileField(
        "退款證明", upload_to="orders/refunds/%Y/%m/", blank=True
    )
    cancellation_completed_at = models.DateTimeField(
        "取消完成時間", blank=True, null=True
    )
    cancellation_completed_by = models.CharField(
        "取消完成人員", max_length=150, blank=True
    )
    forfeited_amount = models.DecimalField(
        "沒收金額", max_digits=12, decimal_places=0, default=0, editable=False
    )
    forfeit_reason = models.CharField("沒收原因", max_length=250, blank=True, editable=False)
    refund_settled_legacy = models.BooleanField(
        "舊制退款", default=False, editable=False,
        help_text="1.19.0 前已完成取消；退款未記入收款帳本，沿用舊規則顯示與刪除。",
    )
    allocated_at = models.DateTimeField("配車時間", null=True, blank=True, editable=False)
    allocation_skip_reason = models.CharField("配車插隊原因", max_length=250, blank=True, editable=False)
    exception_reason = models.CharField("例外結案原因", max_length=250, blank=True, editable=False)
    exception_closed_at = models.DateTimeField("例外結案時間", null=True, blank=True, editable=False)
    exception_closed_by = models.CharField("例外結案人員", max_length=150, blank=True, editable=False)
    # 已交車到已結案由人員確認（使用者 2026-10-15）：只有人能判斷補助是否跑完，不設任何關卡。
    closed_at = models.DateTimeField("確認結案時間", null=True, blank=True, editable=False)
    closed_by = models.CharField("確認結案人員", max_length=150, blank=True, editable=False)
    exception_vehicle = models.ForeignKey(
        "VehicleInventory", on_delete=models.PROTECT, null=True, blank=True, editable=False,
        related_name="exception_orders", verbose_name="例外結案釋回車輛",
    )
    note = models.TextField("備註", blank=True)
    signed_contract = models.FileField(
        "已簽署合約", upload_to="orders/contracts/%Y/%m/", blank=True
    )
    signed_contract_uploaded_at = models.DateTimeField(
        "合約上傳時間", blank=True, null=True
    )
    privacy_consent = models.FileField(
        "已簽署個資同意書",
        upload_to="orders/privacy-consents/%Y/%m/",
        blank=True,
    )
    privacy_consent_uploaded_at = models.DateTimeField(
        "個資同意書上傳時間", blank=True, null=True
    )
    signed_contract_method = models.CharField(
        "合約簽署方式", max_length=20, choices=SignatureMethod.choices, blank=True
    )
    signed_contract_fingerprint = models.CharField(
        "合約簽署時內容指紋", max_length=64, blank=True, editable=False
    )
    privacy_consent_method = models.CharField(
        "個資同意書簽署方式", max_length=20, choices=SignatureMethod.choices, blank=True
    )
    privacy_consent_fingerprint = models.CharField(
        "個資同意書簽署時內容指紋", max_length=64, blank=True, editable=False
    )
    # T-174（使用者 2026-11-13 選 A）：欣鈴退稅同意書比照個資同意書，可電子簽署或上傳紙本；只對 SUZUKI 油車＋汰舊出現。
    tax_consent = models.FileField(
        "已簽署退稅同意書", upload_to="orders/tax-consents/%Y/%m/", blank=True, db_default=""
    )
    tax_consent_uploaded_at = models.DateTimeField(
        "退稅同意書上傳時間", blank=True, null=True
    )
    tax_consent_method = models.CharField(
        "退稅同意書簽署方式", max_length=20, choices=SignatureMethod.choices, blank=True, db_default=""
    )
    tax_consent_fingerprint = models.CharField(
        "退稅同意書簽署時內容指紋", max_length=64, blank=True, editable=False, db_default=""
    )
    revision = models.PositiveIntegerField("資料版本", default=1)
    editing_session = models.CharField("編輯工作階段", max_length=40, blank=True)
    editing_by = models.CharField("目前編輯人員", max_length=150, blank=True)
    editing_at = models.DateTimeField("最後編輯心跳", blank=True, null=True)

    class Meta:
        ordering = ["-order_date", "-id"]
        verbose_name = "銷售訂單"
        verbose_name_plural = "銷售訂單"
        indexes = [
            models.Index(fields=["number"]),
            models.Index(fields=["owner_name"]),
            models.Index(fields=["owner_phone"]),
            models.Index(fields=["owner_id_number"]),
            models.Index(fields=["status"]),
            models.Index(fields=["order_date"], name="sales_order_date_idx"),
            models.Index(
                fields=["registration_date"], name="sales_registration_date_idx"
            ),
        ]

    @property
    def masked_id_number(self):
        value = self.owner_id_number or ""
        if len(value) <= 4:
            return "＊" * len(value)
        return f"{value[:2]}{'＊' * (len(value) - 4)}{value[-2:]}"

    def document_fingerprint(self, document):
        """目前訂單內容的簽署指紋；同一個實例重複讀取時不重算。"""
        cache = self.__dict__.setdefault("_document_fingerprint_cache", {})
        if document not in cache:
            from .services.document_signing import current_fingerprint
            cache[document] = current_fingerprint(self, document)
        return cache[document]

    def refresh_from_db(self, *args, **kwargs):
        self.__dict__.pop("_document_fingerprint_cache", None)
        return super().refresh_from_db(*args, **kwargs)

    # 訂購單實務上不會讓客人重簽（使用者 2026-10-15）：改內容不再判定已簽文件失效；
    # 簽署當下的內容指紋照常記錄，供日後核對。
    @property
    def signed_contract_stale(self):
        return False

    @property
    def privacy_consent_stale(self):
        return False

    @property
    def needs_customer_signatures(self):
        """只有本店來源的訂單需要客人簽車輛訂購單與個資同意書；車行、網路平台略過這一步（使用者 2026-10-13）。"""
        return self.source_type == self.SourceType.STORE

    @property
    def is_non_performance(self):
        """代交車、中獎車（T-320）：不計業績（營運總表主數字、銷售速度、平均車價都不算）。
        收支與本店人員傭金只對系統建立的單生效，看 zero_vehicle_finance。"""
        return self.transaction_type in self.NON_PERFORMANCE_TRANSACTION_TYPES

    @property
    def zero_vehicle_finance(self):
        """車價收入、車輛成本固定 0，且只能本店現金單（T-320）：代交車、中獎車。
        Excel 匯入單是已結清的歷史，只改報表歸類與業績口徑，收支與欄位限制都不回頭套用。"""
        return self.is_non_performance and not hasattr(self, "legacy_snapshot")

    @property
    def is_used_transaction(self):
        """中古車交易：原「車輛類別＝中古車」，2026-10-20 起只看交易類型。"""
        return self.transaction_type == self.TransactionType.USED

    @property
    def counts_as_unit(self):
        """是否計入台數（T-443）：代交車、中獎車、中古車都不算台數；含 Excel 匯入的舊單。"""
        return self.transaction_type not in self.NON_UNIT_TRANSACTION_TYPES

    @property
    def applies_used_vehicle_rules(self):
        """系統建立的中古車單（T-443）：只能本店、不能刷卡、沒有傭金、不配新車庫存。
        Excel 匯入單是已結清的歷史，只改台數口徑，欄位限制不回頭套用。"""
        return self.is_used_transaction and not hasattr(self, "legacy_snapshot")

    @property
    def skips_inventory_allocation(self):
        """中古車不占新車庫存（T-443）：配車步驟改成確認車輛資料，不綁庫存車；以前已配庫存車的中古車單照舊。"""
        return self.is_used_transaction and not self.allocated_vehicle_id

    @property
    def has_vehicle_assignment(self):
        """已配車；中古車沒有庫存車時，按過「確認車輛資料」（有配車時間）就算完成這一步（T-443）。"""
        if self.allocated_vehicle_id:
            return True
        return self.skips_inventory_allocation and self.allocated_at is not None

    @property
    def registration_step_name(self):
        """領牌步驟的名稱：中古車叫「過戶」（T-443 Q6），過戶日沿用領牌日欄位當統計日。"""
        return "過戶" if self.is_used_transaction else "領牌"

    @property
    def offers_subsidy(self):
        """中古車沒有汰舊、補助，也不收舊車主文件與資料（T-443，使用者 2026-12-07）：畫面不顯示、後端不收。"""
        return not self.is_used_transaction

    def registration_document_types(self):
        """領牌（過戶）步驟的固定文件格；中古車只有行照（T-443）。"""
        if self.is_used_transaction:
            return (RegistrationDocument.DocumentType.NEW_LICENSE,)
        return RegistrationDocument.active_fixed_document_types()

    def registration_document_label(self, document_type):
        """文件格名稱；中古車的行照是過戶後的行照，不叫「新行照」（T-443）。"""
        if self.is_used_transaction and document_type == RegistrationDocument.DocumentType.NEW_LICENSE:
            return "行照照片"
        return RegistrationDocument.DocumentType(document_type).label

    # T-506／T-516：「有檔，或方式是電子簽署」都算已簽。2.62.2 起簽名當下就產存檔 PDF（T-514）；
    # 「電子簽署但沒檔」只剩更早只有簽署快照的舊單（刪除簽署檔會一併清掉方式）。
    @property
    def has_signed_contract(self):
        return (bool(self.signed_contract) or self.signed_contract_method == SignatureMethod.ELECTRONIC)             and not self.signed_contract_stale

    @property
    def has_privacy_consent(self):
        return (bool(self.privacy_consent) or self.privacy_consent_method == SignatureMethod.ELECTRONIC)             and not self.privacy_consent_stale

    @property
    def signed_contract_is_electronic(self):
        return self.has_signed_contract and self.signed_contract_method == SignatureMethod.ELECTRONIC

    @property
    def privacy_consent_is_electronic(self):
        return self.has_privacy_consent and self.privacy_consent_method == SignatureMethod.ELECTRONIC

    @property
    def has_tax_consent(self):
        return bool(self.tax_consent)

    @property
    def tax_consent_is_electronic(self):
        return self.has_tax_consent and self.tax_consent_method == SignatureMethod.ELECTRONIC

    @property
    def needs_tax_consent(self):
        """欣鈴退稅同意書只給 SUZUKI 油車＋汰舊（T-158）；簽署、列印都照這個條件。"""
        from .services.tax_consent_pdf import needs_tax_consent
        return needs_tax_consent(self)

    @property
    def signed_document_status(self):
        """簽署步驟右上角的「x／n 已簽署」；n 含符合條件時的退稅同意書（T-174）。"""
        from .services.document_signing import applicable_documents, document_state
        keys = applicable_documents(self)
        signed = sum(document_state(self, key) != "missing" for key in keys)
        return f"{signed}／{len(keys)} 已簽署" if signed else "尚未簽署"

    @property
    def has_any_electronic_signature(self):
        return self.signed_contract_is_electronic or self.privacy_consent_is_electronic or self.tax_consent_is_electronic

    @property
    def is_editable(self):
        return self.status not in {
            self.Status.DELIVERED_DOCS_PENDING,
            self.Status.COMPLETED,
            self.Status.CANCEL_REFUND_PENDING,
            self.Status.CANCELLED,
            self.Status.EXCEPTION_CLOSED,
        }

    def get_status_display(self):
        # 「已取消／已退款」只在真的有退款時才這樣寫；沒退款（沒收或沒收過錢）只寫「已取消」（使用者 2026-11-06）。
        if self.status == self.Status.CANCELLED and not self.refund_amount:
            return "已取消"
        return self._get_FIELD_display(self._meta.get_field("status"))

    @property
    def is_cancelled_sale(self):
        """取消、待退款與領牌後例外結案都不是有效售出。"""
        return self.status in {self.Status.CANCELLED, self.Status.CANCEL_REFUND_PENDING, self.Status.EXCEPTION_CLOSED}

    @property
    def source_display(self):
        name = self.source.name if self.source_id else ''
        if self.source_type == self.SourceType.STORE and name in ('', '本店'):
            return '馭盛'
        return name or self.get_source_type_display()

    @property
    def registration_display(self):
        # 尚未按「確認完成」的日期只是預計日（T-172 A′），加「預計」字樣，避免被當成實際領牌日。
        if not self.registration_date:
            return '—' if self.is_cancelled_sale else f'未{self.registration_step_name}'
        text = self.registration_date.strftime('%Y/%m/%d')
        return text if self.registration_completed_at else f'預計 {text}'

    @property
    def confirmed_registration_date(self):
        """實際領牌日：按過「確認完成」才算；確認前填的是預計日，回傳 None（T-172 A′）。"""
        return self.registration_date if self.registration_completed_at else None

    @property
    def is_registration_date_planned(self):
        return bool(self.registration_date and not self.registration_completed_at)

    @property
    def reward_basis_date(self):
        """獎勵活動的判斷日期（T-176）：確認領牌後依實際領牌日；確認前依訂單成立日預先觸發，預計日不影響。"""
        if self.registration_completed_at and self.registration_date:
            return self.registration_date
        return self.established_on or self.order_date

    @property
    def established_display(self):
        return self.established_on.strftime('%Y/%m/%d') if self.established_on else ('—' if self.is_cancelled_sale else '待補領牌日')

    @property
    def is_settled_closed(self):
        """已完成取消或例外結案：帳務已結算，收款唯讀。"""
        return self.status in {self.Status.CANCELLED, self.Status.EXCEPTION_CLOSED}

    @property
    def can_manage_subsidy(self):
        """補助可能在交付後才申請或補件，僅正式取消或例外結案後鎖定。中古車沒有補助（T-443），一律不能改。"""
        return self.offers_subsidy and self.status not in {self.Status.CANCELLED, self.Status.EXCEPTION_CLOSED}

    @property
    def can_edit_content(self):
        """完成後可稽核修正內容，但不放寬改配／交付等 is_editable 流程門檻。

        進入取消流程後鎖定，避免退款結算期間改動價款。"""
        return not self.is_cancelled_sale

    @property
    def accessory_total(self):
        """配件合計：加購配件（售價＋工資）×數量，扣掉配件金實際折抵（最多折到 0，T-305）。"""
        if not self.pk:
            return 0
        from sales.services.accessory_credit import breakdown

        return breakdown(self.accessories.all()).total

    @property
    def accessory_credit(self):
        """配件金折抵明細（小計、面額、實際折抵、作廢）；沒有配件金時面額為 0。"""
        from sales.services.accessory_credit import breakdown

        return breakdown(self.accessories.all() if self.pk else ())

    @property
    def accessory_lines(self):
        """畫面與訂購單用的配件明細：每列有 `effective_total`，配件金列另有 `credit_face`、`credit_void`。"""
        from sales.services.accessory_credit import display_lines

        return display_lines(self.accessories.all() if self.pk else ())

    @property
    def delivery_accessory_lines(self):
        """交車前要對照實車的配件：配件金、贈送強制險不是實物，不列（T-305、T-309）。"""
        return [line for line in self.accessories.all()
                if not line.is_credit and not line.is_compulsory_insurance] if self.pk else []

    @property
    def other_fee_total(self):
        return (
            sum(line.amount for line in self.other_fees.all())
            if self.pk
            else 0
        )

    @property
    def effective_installment_fee(self):
        return (
            self.installment_opening_fee
            if self.payment_type == self.PaymentType.INSTALLMENT
            else 0
        )

    @property
    def balance_adjustment_amount(self):
        return self.actual_balance - self.calculated_balance

    # 指定號碼與志願序（使用者 2026-10-22 T-67）：資料維持一行一個號碼；畫面、訂購單與列印以「、」串成一行。
    # 輸入接受頓號、逗號、分號、空白或換行分隔。
    WATCHED_NUMBER_SEPARATORS = re.compile(r"[\s、，,；;]+")

    @classmethod
    def split_watched_numbers(cls, text):
        return [item for item in cls.WATCHED_NUMBER_SEPARATORS.split(text or "") if item]

    @property
    def watched_numbers_display(self):
        return "、".join(self.split_watched_numbers(self.watched_numbers))

    @property
    def is_registration_complete(self):
        return bool(self.registration_completed_at)

    @property
    def is_delivered(self):
        return self.status in {
            self.Status.DELIVERED_DOCS_PENDING,
            self.Status.COMPLETED,
        }

    @property
    def delivery_destination_missing(self):
        """送至指定地點或託運卻還沒填目的地。建單時可留空（使用者 2026-10-20），
        交車頁提醒；實際交付時由交付核對要求填寫，不擋建單與交車前的作業。"""
        return self.delivery_method in {
            self.DeliveryMethod.DIRECT_DELIVERY, self.DeliveryMethod.CARRIER,
        } and not (self.delivery_destination or "").strip()

    @property
    def can_deliver(self):
        # 不分通路一律先領牌才交車（使用者 2026-11-23 T-298 取消車行單先交車例外）。
        return self.is_registration_complete

    def required_registration_document_types(self):
        # 領牌文件全部選填，不是完成領牌的條件：領牌完成只看配車、領牌日與車牌
        # （使用者 2026-11-11 T-145 選 A，取代 2026-10-22 T-95「只要行照跟登記書有才算領牌完成」）。
        return set()

    def subsidy_document_types_when_enabled(self):
        required = {
            SubsidyDocument.DocumentType.OLD_OWNER_ID_FRONT,
            SubsidyDocument.DocumentType.OLD_OWNER_ID_BACK,
            SubsidyDocument.DocumentType.OLD_VEHICLE_REGISTRATION,
            SubsidyDocument.DocumentType.SCRAP_CERTIFICATE,
            SubsidyDocument.DocumentType.RECYCLING_RECEIPT,
            SubsidyDocument.DocumentType.OLD_OWNER_BANKBOOK,
        }
        if not self.old_owner_same_as_owner:
            required.add(SubsidyDocument.DocumentType.OWNER_DECLARATION)
        return required

    def required_subsidy_document_types(self):
        if not self.is_trade_in_subsidy:
            return set()
        return self.subsidy_document_types_when_enabled()

    def missing_subsidy_requirements(self):
        if not self.is_trade_in_subsidy:
            return []
        missing = []
        if not self.trade_in_plate:
            missing.append("舊車車牌")
        if not self.subsidy_type and not self.subsidy_items.exists():
            missing.append("補助項目")
        if not self.old_owner_same_as_owner and not self.old_owner_name:
            missing.append("舊車主姓名")
        if not self.old_owner_same_as_owner and not self.old_owner_id_number:
            missing.append("舊車主身分證字號")
        # 補助文件改為選填（使用者 2026-10-22 T-95）：只算資料，文件另以 subsidy_document_progress 顯示已上傳幾份。
        return missing

    def subsidy_document_progress(self):
        """送件前要備妥的補助文件已上傳幾份（選填，不列為缺項）；回傳 (已上傳, 應備)。"""
        expected = self.required_subsidy_document_types()
        if not expected:
            return 0, 0
        uploaded = set(self.subsidy_documents.values_list("document_type", flat=True))
        uploaded.update(self.subsidy_intake_evidence())
        return len(expected & uploaded), len(expected)

    @property
    def owner_area_intake_attachments(self):
        """車主區的附件清單；新車主存摺封面改在補助分頁顯示。"""
        return self.intake_attachments.exclude(kind="owner_bankbook")

    def subsidy_intake_evidence(self):
        """引用已授權的原附件，不複製檔案或改寫附件身分。"""
        from django.urls import reverse
        evidence = {}
        mapping = {"old_id_front": ("old_owner_id_front",), "old_id_back": ("old_owner_id_back",), "old_bankbook": ("old_owner_bankbook",), "owner_bankbook": ("new_owner_bankbook",)}
        if self.old_owner_same_as_owner:
            mapping["owner_bankbook"] = ("new_owner_bankbook", "old_owner_bankbook")
        for attachment in self.intake_attachments.order_by("created_at", "pk"):
            for kind in mapping.get(attachment.kind, ()):
                # attachment：補助區可裁切沿用的附件（T-451）；件數與網址照舊。
                evidence[kind] = {"name": attachment.name, "url": reverse("order_intake_attachment", args=[attachment.pk]),
                                  "attachment": attachment}
        if self.old_owner_same_as_owner:
            for field, kind in (("id_front", "old_owner_id_front"), ("id_back", "old_owner_id_back")):
                document = getattr(self, field)
                if document and kind not in evidence:
                    evidence[kind] = {"name": document.name, "url": reverse("protected_media", args=["order", self.pk, field])}
        return evidence

    @property
    def subsidy_required_count(self):
        if not self.is_trade_in_subsidy:
            return 0
        different_owner = not self.old_owner_same_as_owner
        return 2 + (2 * int(different_owner))

    @property
    def subsidy_completed_count(self):
        if not self.is_trade_in_subsidy:
            return 0
        return self.subsidy_required_count - len(self.missing_subsidy_requirements())

    @property
    def is_subsidy_ready(self):
        return self.is_trade_in_subsidy and not self.missing_subsidy_requirements()

    @property
    def subsidy_total(self):
        if not self.pk:
            return Decimal("0")
        return self.subsidy_items.aggregate(total=models.Sum("expected_amount"))["total"] or Decimal("0")

    @property
    def subsidy_agency_summary(self):
        from sales.services.subsidy_summary import agency_summary
        if not self.pk:
            return agency_summary([])
        return agency_summary(self.subsidy_items.all())

    @property
    def subsidy_last_applied_on(self):
        if not self.pk:
            return None
        return self.subsidy_items.exclude(applied_on__isnull=True).aggregate(last=models.Max("applied_on"))["last"]

    def missing_registration_requirements(self):
        missing = []
        if not self.has_vehicle_assignment:
            missing.append("確認車輛資料" if self.skips_inventory_allocation else "完成配車")
        if not self.registration_date:
            missing.append(f"{self.registration_step_name}日期")
        if not self.final_plate_number:
            missing.append("車牌號碼")
        uploaded = set(
            self.registration_documents.values_list("document_type", flat=True)
        )
        labels = dict(RegistrationDocument.DocumentType.choices)
        for document_type in self.required_registration_document_types():
            if document_type not in uploaded:
                missing.append(labels[document_type])
        return missing

    LIFECYCLE_FIELDS = (
        "status", "allocated_vehicle", "registration_completed_at", "registration_completed_by",
        "delivered_at", "delivered_by", "discount_status", "installment_status", "cancellation_requested_at",
    )

    def lock_for_update(self):
        """流程方法自行鎖定訂單列並重讀狀態，不依賴呼叫端先鎖。"""
        type(self).all_objects.select_for_update().filter(pk=self.pk).values_list("pk", flat=True).get()
        self.refresh_from_db(fields=self.LIFECYCLE_FIELDS)

    @transaction.atomic
    def complete_registration(self, actor_name):
        self.lock_for_update()
        if self.is_registration_complete:
            raise ValidationError(f"此訂單已完成{self.registration_step_name}。")
        missing = self.missing_registration_requirements()
        if missing:
            raise ValidationError("尚缺：" + "、".join(missing))
        new_status = self.Status.COMPLETED if self.is_delivered else self.Status.DELIVERY_PENDING
        self.ensure_transition(new_status)
        self.registration_completed_at = timezone.now()
        self.registration_completed_by = actor_name
        self.status = new_status
        self.save(
            update_fields=[
                "registration_completed_at",
                "registration_completed_by",
                "status",
                "updated_at",
            ]
        )

    @property
    def customer_balance_due(self):
        from sales.services.customer_receivable import customer_balance
        return customer_balance(self)

    @property
    def customer_receivable_total(self):
        """扣訂金前的客人應收（現金單為總價、分期單為「分期外應收」）；尾款＝此金額－訂金。"""
        from sales.services.customer_receivable import customer_receivable_total
        return customer_receivable_total(self)

    @property
    def is_electric_vehicle(self):
        return bool(self.vehicle_model_id and self.vehicle_model.energy_type != VehicleModel.EnergyType.GAS)

    @property
    def needs_vehicle_control_contract(self):
        """有車控與電池合約：電動車但不含微型電動二輪車（使用者 2026-12-11 T-522：微電車沒有車控與電池合約）。

        只用於交車前確認的車控與電池合約區塊與交車閘門；信封、車身號碼等其他電車用途照舊看 is_electric_vehicle。"""
        return self.is_electric_vehicle and self.vehicle_model.energy_type != VehicleModel.EnergyType.MICRO_ELECTRIC

    @property
    def imported_balance(self):
        """Excel 匯入、尚未完成的訂單：總應付、已收與尾款剩餘（畫面顯示用）。"""
        from sales.services.imported_balance import imported_due
        from sales.services.payment_summary import payment_summary

        due = imported_due(self)
        if not due:
            return None
        summary = payment_summary(self)
        remaining = Decimal("0") if due["paid_in_excel"] else summary["customer_due"]
        return {**due, "received": summary["customer_received"], "remaining": remaining}

    def delivery_blockers(self, summary=None, ignore_balance=False, include_prep=True, balance_hint=None):
        """交車前的全部硬性檢查；畫面按鈕與 complete_delivery 共用同一份判斷。

        ignore_balance 只供畫面判斷：交車表單同時收尾款時，尾款於送出時再驗證。
        include_prep=False 只供畫面判斷：交車前確認可在交車表單一併勾選，送出時才寫入並再驗證。"""
        if self.is_cancelled_sale:
            return ["已進入取消或例外結案流程，不能交付車輛。"]
        blockers = []
        if not self.has_vehicle_assignment:
            blockers.append("尚未確認車輛資料，不能完成交付。" if self.skips_inventory_allocation
                            else "尚未配車，不能完成交付。")
        if not self.can_deliver:
            blockers.append(f"須先完成{self.registration_step_name}確認才能交付。")
        if self.discount_status == self.DiscountStatus.PENDING:
            blockers.append("折扣申請尚待確認，確認或退回後才能交車。")
        profile = getattr(self, "operations", None) if include_prep else None
        if include_prep and self.needs_vehicle_control_contract and not (profile and profile.vehicle_control_confirmed_at):
            blockers.append("電動車須先在「交車前確認」勾選「車控與電池合約已確認」。")
        # 「贈品與履約已確認」不再是交車條件（使用者 2026-10-21 T-57）；配件與贈品在交付核對一起勾選。
        from sales.services.payment_summary import payment_summary
        summary = summary or payment_summary(self)
        if self.source_type != self.SourceType.DEALER:
            if not summary["customer_settled"] and not ignore_balance:
                blockers.append(
                    f"尾款尚未收清，仍差 {summary['delivery_due']:,.0f} 元；"
                    + (balance_hint or "請在交車表單一併登記尾款，或到「收入與支出」確認收款。")
                )
        # 車行單可先交車，未收清記為車行未付、只追蹤不擋（車行額度 2026-11-23 T-288 移除）。
        return blockers

    @transaction.atomic
    def complete_delivery(self, delivered_at, actor_name):
        self.lock_for_update()
        if self.is_delivered:
            raise ValidationError("此訂單已完成交付。")
        blockers = self.delivery_blockers()
        if blockers:
            raise ValidationError(blockers[0])
        new_status = self.Status.COMPLETED
        self.ensure_transition(new_status)

        # 中古車沒有庫存車（T-443）：不動庫存，只記交車。
        if self.allocated_vehicle_id:
            vehicle = VehicleInventory.objects.select_for_update().get(
                pk=self.allocated_vehicle_id
            )
            before = vehicle.status
            vehicle.status = VehicleInventory.Status.DELIVERED
            vehicle.save(update_fields=["status", "updated_at"])
            record_vehicle_history(vehicle, actor_name=actor_name, reason=f"訂單 {self.number} 完成交付",
                                   before_status=before, order_number=self.number)
        self.delivered_at = delivered_at
        self.delivered_by = actor_name
        self.status = new_status
        self.save(
            update_fields=["delivered_at", "delivered_by", "status", "updated_at"]
        )

    @transaction.atomic
    def request_cancellation(self, actor_name, reason, note=""):
        self.lock_for_update()
        if self.is_delivered or self.status == self.Status.COMPLETED:
            raise ValidationError("車輛已交付，不能取消訂單。")
        if self.is_registration_complete:
            raise ValidationError("車輛已領牌，不再是新車，不能取消訂單。")
        if self.status == self.Status.CANCELLED:
            raise ValidationError("此訂單已取消。")
        if self.status == self.Status.CANCEL_REFUND_PENDING:
            raise ValidationError("此訂單已登記取消，請完成退款結算。")
        from sales.services.payment_ledger import ledger_totals
        ledger = ledger_totals(self)
        if ledger["lender"]["net"] > 0:
            raise ValidationError("分期公司已撥款，不能取消訂單。")
        if ledger["customer"]["unconfirmed"] or ledger["lender"]["unconfirmed"]:
            raise ValidationError("尚有已登記但未確認的實收金額，請先確認或清除後再取消。")
        # 退款依帳本上已確認的淨實收計算，不再依約定訂金欄位。
        new_status = self.Status.CANCEL_REFUND_PENDING if ledger["customer"]["net"] > 0 else self.Status.CANCELLED
        # 取消備註選填（使用者 2026-10-21 T-39），沒填時寫系統摘要。
        from sales.services.audit_note import money, note_or_summary
        reason = note_or_summary(reason, f"登記取消（已確認實收 {money(ledger['customer']['net'])}）", 250)
        self.ensure_transition(new_status)
        if self.allocated_vehicle_id:
            vehicle = VehicleInventory.objects.select_for_update().get(
                pk=self.allocated_vehicle_id
            )
            before = vehicle.status
            vehicle.status = VehicleInventory.Status.AVAILABLE
            vehicle.save(update_fields=["status", "updated_at"])
            record_vehicle_history(vehicle, actor_name=actor_name, reason=f"訂單 {self.number} 取消，解除配車",
                                   before_status=before, order_number=self.number)
            self.allocated_vehicle = None
            self.allocated_at = None
        elif self.skips_inventory_allocation:
            # 中古車的「確認車輛資料」一併撤回（T-443），撤銷取消回到待配車時要重新確認。
            self.allocated_at = None
        self.cancellation_requested_at = timezone.now()
        self.cancellation_requested_by = actor_name
        self.cancellation_reason = reason
        self.cancellation_note = note
        if new_status == self.Status.CANCEL_REFUND_PENDING:
            self.status = self.Status.CANCEL_REFUND_PENDING
            from sales.services.notifications import notify
            notify("cancellation_refund_pending", self, f"訂單 {self.number} 已登記取消，待退款結算",
                   f"{reason}。請確認已收款項並完成沒收／退款結算。",
                   dedupe_suffix=str(int(self.cancellation_requested_at.timestamp())))
        else:
            self.status = self.Status.CANCELLED
            self.refund_amount = 0
            self.cancellation_completed_at = timezone.now()
            self.cancellation_completed_by = actor_name
        self.save(
            update_fields=[
                "allocated_vehicle",
                "allocated_at",
                "cancellation_requested_at",
                "cancellation_requested_by",
                "cancellation_reason",
                "cancellation_note",
                "status",
                "refund_amount",
                "cancellation_completed_at",
                "cancellation_completed_by",
                "updated_at",
            ]
        )
        if self.status == self.Status.CANCELLED:
            from sales.services.cancelled_receivables import clear_cancelled_receivables
            clear_cancelled_receivables(self, actor_name=actor_name)

    @transaction.atomic
    def withdraw_cancellation(self, actor_name, reason):
        """客戶在退款前改變心意：撤銷取消回到待配車（原配車已釋回，需重新配車）。"""
        self.lock_for_update()
        if self.status != self.Status.CANCEL_REFUND_PENDING:
            raise ValidationError("只有「取消待退款」的訂單可以撤銷取消。")
        reason = (reason or "").strip()
        new_status = self.Status.ALLOCATION_PENDING
        self.ensure_transition(new_status)
        previous_reason = self.cancellation_reason
        self.status = new_status
        self.cancellation_requested_at = None
        self.cancellation_requested_by = ""
        self.cancellation_reason = ""
        self.cancellation_note = ""
        self.save(update_fields=[
            "status", "cancellation_requested_at", "cancellation_requested_by",
            "cancellation_reason", "cancellation_note", "updated_at",
        ])
        OrderEvent.objects.create(
            order=self, event_type="cancellation_withdrawn", actor_name=actor_name,
            description=(f"撤銷取消（原取消：{previous_reason}）" + (f"；備註：{reason}" if reason else "")
                         + "。原配車已釋回，需重新配車。"),
        )

    def complete_refund(
        self, actor_name, forfeited_amount, completed_on, method, reference="", proof=None, forfeit_reason=""
    ):
        """應退＝已確認淨實收－沒收；實際邏輯集中於收款帳本服務。"""
        from sales.services.payment_ledger import complete_cancellation_refund
        return complete_cancellation_refund(
            self, actor_name=actor_name, forfeited_amount=forfeited_amount, completed_on=completed_on,
            method=method, reference=reference, proof=proof, forfeit_reason=forfeit_reason,
        )

    registration_manual = models.BooleanField("自行調整牌險明細", default=False)
    registration_adjustment_reason = models.CharField("牌險調整原因", max_length=500, blank=True)

    @property
    def registration_bundle_fee(self):
        """固定整包規則沒有分項，試算合計扣掉分項後的差額即整包金額（試算合計不含選號與動保設定）。"""
        itemized = (
            self.registration_plate_fee + self.registration_license_fee
            + self.registration_inspection_fee + self.road_maintenance_fee
            + self.license_tax_fee + self.compulsory_insurance_fee
        )
        return max(self.registration_calculated_total - itemized, 0)

    @property
    def registration_tax_total(self):
        """顯示用：試算合計拆成「稅金總額＋強制險費用」的稅金總額（號牌、行照、檢驗、公路養管、牌照稅；
        使用者 2026-11-12 簡報 p5，例 715＋658＝1,373）。不改試算合計的算法。"""
        return (self.registration_calculated_total or 0) - (self.compulsory_insurance_fee or 0)

    @property
    def registration_extra_fee_total(self):
        """牌險以外另收的領牌費用：選號費＋舊有動保設定費（使用者 2026-10-15：牌險不含選號）。"""
        return (self.plate_selection_fee or 0) + (self.lien_registration_fee or 0)

    @property
    def plate_fee_surplus(self):
        from sales.services.agency_fee import plate_fee_surplus

        return plate_fee_surplus(self)

    @property
    def plate_fee_shortfall(self):
        surplus = self.plate_fee_surplus
        return surplus is not None and surplus < 0

    def calculate_balance(self):
        return (
            self.vehicle_price
            + self.plate_insurance_fee
            + self.registration_extra_fee_total
            + self.effective_installment_fee
            + self.other_fee_total
            + self.old_vehicle_tax
            + self.accessory_total
            - self.deposit_amount
            - self.old_vehicle_valuation
            - self.approved_discount_amount
        )

    @property
    def pre_discount_total(self):
        """客戶總費用，未扣訂金、舊車折抵與已核准優惠。"""
        return self.calculate_balance() + self.deposit_amount + self.old_vehicle_valuation + self.approved_discount_amount

    @property
    def discounted_total(self):
        return self.pre_discount_total - self.approved_discount_amount

    @staticmethod
    def payment_type_for_splits(splits):
        """付款方式明細 → 計價基準：有分期＝分期；全部刷卡＝刷卡；其餘（含匯款）＝現金。"""
        methods = {row.get("method") for row in splits or ()}
        if SalesOrder.PaymentSplitMethod.INSTALLMENT in methods:
            return SalesOrder.PaymentType.INSTALLMENT
        if methods == {SalesOrder.PaymentSplitMethod.CARD}:
            return SalesOrder.PaymentType.CARD
        return SalesOrder.PaymentType.CASH

    @property
    def payment_split_rows(self):
        """顯示用付款明細；舊資料沒有明細時以計價基準與車價視為一筆。"""
        labels = dict(self.PaymentSplitMethod.choices)
        rows = self.payment_splits or []
        if not rows and self.vehicle_price:
            rows = [{"method": self.payment_type, "amount": int(self.vehicle_price)}]
        return [
            {"method": row.get("method"), "label": labels.get(row.get("method"), row.get("method")),
             "amount": Decimal(str(row.get("amount") or 0))}
            for row in rows
        ]

    @property
    def payment_split_display(self):
        rows = self.payment_split_rows
        if len(rows) <= 1:
            return rows[0]["label"] if rows else self.get_payment_type_display()
        return "＋".join(f"{row['label']} ${int(row['amount']):,}" for row in rows)

    @property
    def payment_split_lines(self):
        """每筆付款各占一行的文字（訂購單 PDF、建立訂單確認頁、訂單頁共用）；單筆只列方式。"""
        rows = self.payment_split_rows
        if len(rows) <= 1:
            return [rows[0]["label"] if rows else self.get_payment_type_display()]
        return [f"{row['label']} ${int(row['amount']):,}" for row in rows]

    @property
    def payment_method_labels(self):
        """去重後的付款方式名稱（列表標籤用），例如「現金＋分期」。"""
        labels = []
        for row in self.payment_split_rows:
            if row["label"] not in labels:
                labels.append(row["label"])
        return "＋".join(labels) or self.get_payment_type_display()

    @property
    def payout_reconciliation_kind(self):
        """統一撥款對帳的範圍（使用者 2026-10-22 T-96）：分期、網路平台都是事後才撥款，要對帳；
        系統建立的分期單（不論來源，車行單也是）對分期公司撥款、網路平台單對平台撥款。Excel 匯入單不對帳。"""
        if hasattr(self, "legacy_snapshot"):
            return ""
        if self.source_type == self.SourceType.PLATFORM:
            return "platform"
        return "installment" if self.payment_type == self.PaymentType.INSTALLMENT else ""

    @property
    def installment_split_amount(self):
        """分期公司負擔的車款；沒有明細的舊分期單視為整筆車價。"""
        if self.payment_type != self.PaymentType.INSTALLMENT:
            return Decimal("0")
        if not self.payment_splits:
            return self.vehicle_price or Decimal("0")
        return sum(
            (Decimal(str(row.get("amount") or 0)) for row in self.payment_splits
             if row.get("method") == self.PaymentSplitMethod.INSTALLMENT),
            Decimal("0"),
        )

    @property
    def is_micro_installment(self):
        """微電車分期單（T-521）：分期金額可大於車價，分期列只寫「分期」。"""
        return bool(
            self.payment_type == self.PaymentType.INSTALLMENT and self.vehicle_model_id
            and self.vehicle_model.energy_type == VehicleModel.EnergyType.MICRO_ELECTRIC
        )

    @property
    def customer_vehicle_split_amount(self):
        """分期單裡由客人自付的車款（現金／刷卡／匯款各筆）。

        微電車分期單（T-521）的分期金額可大於車價：超出部分是分期公司代付的其他費用（例：牌險），這時為負數，
        分期外應收＝總價－分期金額、實際車價收入＝撥款＋這個值；其他分期單照舊不小於 0。"""
        if self.payment_type != self.PaymentType.INSTALLMENT:
            return self.vehicle_price or Decimal("0")
        part = (self.vehicle_price or Decimal("0")) - self.installment_split_amount
        if part < 0 and self.is_micro_installment:
            return part
        return max(part, Decimal("0"))

    @property
    def installment_beyond_vehicle_price(self):
        """微電車分期金額超過車價的部分（分期公司代付的其他費用）；其他單為 0。"""
        return max(-self.customer_vehicle_split_amount, Decimal("0")) if self.is_micro_installment else Decimal("0")

    def clear_installment_details(self):
        self.installment_company = ""
        self.installment_amount = 0
        self.installment_periods = 0
        self.installment_opening_fee = 0
        self.installment_monthly = 0
        self.installment_applied_on = None
        self.installment_status = ""
        self.installment_decided_on = None

    @property
    def effective_commission_recipient(self):
        if self.source_type not in {self.SourceType.DEALER, self.SourceType.STORE}:
            return None
        return self.commission_recipient or (self.source if self.source_type == self.SourceType.DEALER else None)

    @property
    def commission_attribution_block_reason(self):
        if self.source_type not in {self.SourceType.DEALER, self.SourceType.STORE}:
            return "目前僅本店與車行訂單可以調整台數歸屬。"
        if self.source_type == self.SourceType.DEALER and (not self.source_id or self.source.source_type != SalesSource.SourceType.DEALER):
            return "原銷售車行資料不完整，請先確認訂單來源。"
        if self.status == self.Status.CANCELLED:
            return "已取消的訂單不能調整台數與傭金歸屬。"
        if self.is_non_performance and not self.commission_recipient_id:
            return "代交車、中獎車不能指定台數與傭金歸屬車行。"
        if self.dealer_volume_bonus_allocations.exists():
            return "已結算台數獎金，歸屬已鎖定；不能直接更換收款車行。"
        return ""

    def clean(self):
        if self.payment_type != self.PaymentType.INSTALLMENT:
            self.clear_installment_details()
        errors = {}
        if self.source_type != self.SourceType.STORE and not self.source_id:
            errors["source"] = "車行或網路平台訂單必須選擇來源名稱。"
        if self.source_id and self.source.source_type != self.source_type:
            errors["source"] = "來源名稱與訂單來源類型不一致。"
        previous = type(self).objects.filter(pk=self.pk).values(
            "source_type", "source_id", "commission_recipient_id",
            "vehicle_model_id", "registration_date", "registration_completed_at", "status",
            "transaction_type", "is_trade_in_subsidy", "deposit_method",
        ).first() if self.pk else None
        # 代交車、中獎車（T-320）：只能本店現金單、不能指定歸屬車行；結案後不能改交易類型。表單有同樣的檢查。
        # Excel 匯入單是已結清的歷史，不回頭檢查。
        if self.zero_vehicle_finance:
            if self.source_type != self.SourceType.STORE:
                errors["source_type"] = "代交車、中獎車只能是本店訂單。"
            if self.payment_type != self.PaymentType.CASH or any(
                    row.get("method") != self.PaymentSplitMethod.CASH for row in self.payment_splits or ()):
                errors["payment_type"] = "代交車、中獎車的付款方式只能選現金。"
            if self.commission_recipient_id:
                errors["commission_recipient"] = "代交車、中獎車不能指定台數與傭金歸屬車行。"
        # 中古車（T-443）：只能本店單、付款不能刷卡、沒有傭金所以不能指定歸屬車行；表單有同樣的檢查。匯入單不回頭檢查。
        if self.applies_used_vehicle_rules:
            if self.source_type != self.SourceType.STORE:
                errors["source_type"] = "中古車只能是本店訂單。"
            if self.payment_type == self.PaymentType.CARD or any(
                    row.get("method") == self.PaymentSplitMethod.CARD for row in self.payment_splits or ()):
                errors["payment_type"] = "中古車的付款方式只能選現金、匯款或分期。"
            if self.commission_recipient_id:
                errors["commission_recipient"] = "中古車沒有台數與傭金，不能指定歸屬車行。"
            # 中古車沒有汰舊與補助（T-443）：不能新開；以前已存的舊值不擋其他欄位存檔。
            if self.is_trade_in_subsidy and not (previous and previous["is_trade_in_subsidy"]
                                                 and previous["transaction_type"] == self.TransactionType.USED):
                errors["is_trade_in_subsidy"] = "中古車沒有汰舊與補助。"
            # 中古車訂金不能刷卡（T-464）：不能新選；已存的刷卡舊值不擋其他欄位存檔。
            if self.deposit_method == self.PaymentMethod.CARD and not (
                    previous and previous["deposit_method"] == self.PaymentMethod.CARD
                    and previous["transaction_type"] == self.TransactionType.USED):
                errors["deposit_method"] = self.USED_CARD_RECEIPT_ERROR
        if previous and previous["transaction_type"] != self.transaction_type and self.is_closed:
            errors["transaction_type"] = "已結案的訂單不能改交易類型。"
        elif previous and previous["transaction_type"] != self.transaction_type:
            if self.is_used_transaction and self.allocated_vehicle_id:
                errors["transaction_type"] = "已配新車庫存的訂單不能改成中古車交易，請先取消配車。"
            elif self.is_used_transaction and self.subsidy_items.exists():
                errors["transaction_type"] = "已有補助項目的訂單不能改成中古車交易，請先移除補助。"
            elif self.applies_used_vehicle_rules and self.payment_records.filter(
                    entry_type=PaymentRecord.EntryType.RECEIPT, payment_method=self.USED_CARD_RECEIPT_METHOD,
                    reversal_entries__isnull=True).exists():
                # 中古車收款不能刷卡（T-464）：還有沒沖銷的刷卡收款就不能改成中古車。
                errors["transaction_type"] = "已有刷卡收款的訂單不能改成中古車交易，請先沖銷或改收款方式。"
            elif (previous["transaction_type"] == self.TransactionType.USED and not self.allocated_vehicle_id
                  and self.allocated_at and not hasattr(self, "legacy_snapshot")):
                errors["transaction_type"] = "已確認中古車車輛資料的訂單不能改成其他交易類型。"
        if self.commission_recipient_id:
            if (self.source_type not in {self.SourceType.DEALER, self.SourceType.STORE}
                    or self.commission_recipient.source_type != SalesSource.SourceType.DEALER):
                errors["commission_recipient"] = "本店與車行訂單只能指定車行作為歸屬。"
            elif (not self.commission_recipient.active and (
                not previous or previous["commission_recipient_id"] != self.commission_recipient_id
            )):
                errors["commission_recipient"] = "請選擇啟用中的車行。"
            if self.commission_recipient_id == self.source_id:
                self.commission_recipient = None
        if previous:
            changed = any(getattr(self, key) != previous[key] for key in (
                "source_type", "source_id", "commission_recipient_id", "vehicle_model_id",
                "registration_date", "registration_completed_at",
            )) or (self.status == self.Status.CANCELLED and previous["status"] != self.status)
            if changed and self.dealer_volume_bonus_allocations.exists():
                errors["commission_recipient"] = "此訂單已結算台數獎金，不可變更原車行或台數與傭金歸屬。"
        else:
            changed = True
        if (changed and self.effective_commission_recipient and self.registration_date
                and self.registration_completed_at and self.vehicle_model_id
                and self.status != self.Status.CANCELLED):
            from .services.dealer_commission import matching_bonus_rules
            recipient_id = self.commission_recipient_id or self.source_id
            if DealerVolumeBonusSettlement.objects.filter(
                dealer_id=recipient_id, rule__in=matching_bonus_rules(self, recipient_id),
                period__starts_on__lte=self.registration_date, period__ends_on__gte=self.registration_date,
            ).exists():
                errors["commission_recipient"] = "目標車行在該領牌期間已結算台數獎金，不能加入或變更已結算清單。"
        if self.color_id and self.vehicle_model_id:
            if self.color.vehicle_model_id != self.vehicle_model_id:
                errors["color"] = "此車色不屬於選定車型。"
        # 不再要求填尾款調整原因（使用者 2026-10-21 T-39）；各流程算完尾款後由系統寫摘要。
        if errors:
            raise ValidationError(errors)

    @transaction.atomic
    def save(self, *args, **kwargs):
        self.__dict__.pop("_document_fingerprint_cache", None)
        if self.pk:
            # 與結算共用訂單列鎖，避免歸屬變更和結算同時通過驗證。
            existing = type(self).all_objects.select_for_update().only("deleted_at").filter(pk=self.pk).first()
            if existing and existing.deleted_at:
                raise ValidationError("此訂單已刪除，請先由已授權人員還原。")
        receivable_fields = ("actual_balance", "deposit_amount", "payment_type", "installment_amount", "installment_plan_snapshot")
        persisted = type(self).objects.filter(pk=self.pk).values(*receivable_fields).first() if self.pk else None
        written_fields = kwargs.get("update_fields")
        self._receivable_changed = persisted is None or any(
            getattr(self, name) != persisted[name] for name in receivable_fields
            if written_fields is None or name in written_fields
        )
        from .services.financial_refresh import lock_bonus_periods
        lock_bonus_periods(self)
        if not self.number:
            # 6 碼隨機在同日撞號機率極低，仍重取避免唯一鍵錯誤。
            for _attempt in range(10):
                candidate = f"SO{timezone.localdate():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
                if not type(self).all_objects.filter(number=candidate).exists():
                    break
            self.number = candidate
        if self.pk and self.established_on is None and self.registration_date and hasattr(self, "legacy_snapshot"):
            self.established_on = self.registration_date
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"established_on"}
        if self.id_verified and not self.id_verified_at:
            self.id_verified_at = timezone.now()
        if self.signed_contract and not self.signed_contract_uploaded_at:
            self.signed_contract_uploaded_at = timezone.now()
        if self.privacy_consent and not self.privacy_consent_uploaded_at:
            self.privacy_consent_uploaded_at = timezone.now()
        if self.tax_consent and not self.tax_consent_uploaded_at:
            self.tax_consent_uploaded_at = timezone.now()
        if self.pk:
            self.calculated_balance = self.calculate_balance()
        if not self.deposit_amount and self.deposit_date:
            # 訂金日期欄位預設今天；沒收訂金時不留日期，避免合約與收款明細出現假的收款日。
            self.deposit_date = None
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"deposit_date"}
        if self.status == self.Status.DRAFT:
            self.status = self.Status.ALLOCATION_PENDING
        # 已交車但沒有交付時間時不再自動補「現在」（使用者 2026-11-09 T-138「不要補時間，留空」）。
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def allocate(self, vehicle, actor_name="", skip_reason=""):
        locked_order = type(self).objects.select_for_update().get(pk=self.pk)
        if not locked_order.is_editable:
            raise ValidationError("此訂單已交付、完成或進入取消流程，不能配車。")
        locked = VehicleInventory.objects.select_for_update().get(pk=vehicle.pk)
        if locked_order.allocated_vehicle_id:
            raise ValidationError("此訂單已配車，請先解除原配車。")
        if locked.status != VehicleInventory.Status.AVAILABLE:
            raise ValidationError("此車輛目前不可配車。")
        if (
            locked.vehicle_model_id != locked_order.vehicle_model_id
            or locked.color_id != locked_order.color_id
        ):
            raise ValidationError("實體車輛的車型或車色與訂單不一致。")
        registered_error = locked_order.registered_vehicle_error(locked)
        if registered_error:
            raise ValidationError(registered_error)
        # Excel 匯入、因無車牌改回「待交車」的舊單從未配車也未領牌，允許直接配車回到一般流程
        # （配車 → 領牌 → 交車；SO20261009-78AE3D 改車種後需重新配車）。已配過車或已領牌的不適用。
        unallocated_reopened = (
            locked_order.status == self.Status.DELIVERY_PENDING
            and not locked_order.registration_completed_at
        )
        if not unallocated_reopened:
            locked_order.ensure_transition(self.Status.ALLOCATED)
        before = locked.status
        locked.status = VehicleInventory.Status.RESERVED
        locked.save(update_fields=["status", "updated_at"])
        record_vehicle_history(locked, actor_name=actor_name, reason=f"配給訂單 {locked_order.number}",
                               before_status=before, order_number=locked_order.number)
        locked_order.allocated_vehicle = locked
        locked_order.allocated_at = timezone.now()
        locked_order.allocation_skip_reason = (skip_reason or "")[:250]
        locked_order.status = self.Status.ALLOCATED
        locked_order.save(update_fields=["allocated_vehicle", "allocated_at", "allocation_skip_reason", "status", "updated_at"])
        self.allocated_vehicle = locked
        self.allocated_vehicle_id = locked.pk
        self.allocated_at = locked_order.allocated_at
        self.allocation_skip_reason = locked_order.allocation_skip_reason
        self.status = self.Status.ALLOCATED

    def registered_vehicle_error(self, vehicle):
        """例外結案釋回的已領牌車不是新車，只能配給「領牌車」交易。"""
        if vehicle.is_registered_vehicle and self.transaction_type != self.TransactionType.REGISTERED:
            return f"此車已領牌（{vehicle.registered_plate_number}），只能配給交易類型為「領牌車」的訂單。"
        return ""

    @property
    def has_registration_started(self):
        active_documents_exist = self.registration_documents.exclude(
            document_type__in=RegistrationDocument.retired_document_types()
        ).exists()
        return bool(
            self.final_plate_number
            or self.registration_completed_at
            or active_documents_exist
        )

    @transaction.atomic
    def reallocate(self, vehicle, actor_name="", reason=""):
        self.lock_for_update()
        if not self.allocated_vehicle_id:
            raise ValidationError("此訂單尚未配車。")
        if not self.is_editable:
            raise ValidationError("此訂單已鎖定，無法改配。")
        if self.has_registration_started:
            raise ValidationError("已開始領牌作業，無法直接改配。")
        if vehicle.pk == self.allocated_vehicle_id:
            raise ValidationError("新配車輛不可與原車相同。")

        vehicle_ids = sorted([self.allocated_vehicle_id, vehicle.pk])
        locked_vehicles = {
            item.pk: item
            for item in VehicleInventory.objects.select_for_update().filter(
                pk__in=vehicle_ids
            )
        }
        original = locked_vehicles[self.allocated_vehicle_id]
        replacement = locked_vehicles.get(vehicle.pk)
        if not replacement or replacement.status != VehicleInventory.Status.AVAILABLE:
            raise ValidationError("新車輛目前不可配車。")
        if (
            replacement.vehicle_model_id != self.vehicle_model_id
            or replacement.color_id != self.color_id
        ):
            raise ValidationError("新車輛的車型或車色與訂單不一致。")
        registered_error = self.registered_vehicle_error(replacement)
        if registered_error:
            raise ValidationError(registered_error)

        self.ensure_transition(self.Status.ALLOCATED)
        original_before, replacement_before = original.status, replacement.status
        original.status = VehicleInventory.Status.AVAILABLE
        replacement.status = VehicleInventory.Status.RESERVED
        original.save(update_fields=["status", "updated_at"])
        replacement.save(update_fields=["status", "updated_at"])
        suffix = f"；原因：{reason}" if reason else ""
        record_vehicle_history(original, actor_name=actor_name, reason=f"訂單 {self.number} 改配，釋回此車{suffix}",
                               before_status=original_before, order_number=self.number)
        record_vehicle_history(replacement, actor_name=actor_name, reason=f"訂單 {self.number} 改配為此車{suffix}",
                               before_status=replacement_before, order_number=self.number)
        self.allocated_vehicle = replacement
        self.allocated_at = timezone.now()
        self.status = self.Status.ALLOCATED
        self.save(update_fields=["allocated_vehicle", "allocated_at", "status", "updated_at"])
        return original, replacement

    @property
    def unallocation_blocker(self):
        """不能取消配車的原因；可以取消時回傳空字串（使用者 2026-11-06 T-122）。"""
        if not self.allocated_vehicle_id:
            return "此訂單尚未配車。"
        if self.is_delivered or not self.is_editable:
            return "訂單已交車、結案或進入取消流程，不能取消配車。"
        if self.has_registration_started:
            return "已開始領牌（已有車牌、領牌完成或已上傳領牌文件），為避免車輛與文件對錯，不能取消配車。"
        return ""

    @transaction.atomic
    def unallocate(self, actor_name="", reason=""):
        """取消配車：車輛由已預留回到可銷售，訂單回到待配車並依原接單時間排隊；留 OrderEvent／OrderChange。

        預估成本與傭金依車型與領牌日計算、不綁實體車，取消配車不影響收支；之後若改車型，存檔時照舊依新車型重算。"""
        self.lock_for_update()
        blocker = self.unallocation_blocker
        if blocker:
            raise ValidationError(blocker)
        vehicle = VehicleInventory.objects.select_for_update().get(pk=self.allocated_vehicle_id)
        before = vehicle.status
        if vehicle.status == VehicleInventory.Status.RESERVED:
            vehicle.status = VehicleInventory.Status.AVAILABLE
            vehicle.save(update_fields=["status", "updated_at"])
        reason = (reason or "").strip()
        suffix = f"；原因：{reason}" if reason else ""
        record_vehicle_history(vehicle, actor_name=actor_name, reason=f"訂單 {self.number} 取消配車，釋回此車{suffix}",
                               before_status=before, order_number=self.number)
        # Excel 匯入、改回「待交車」後才配車的舊單（allocate 的 unallocated_reopened）維持待交車，其餘回到待配車。
        new_status = self.Status.DELIVERY_PENDING if self.status == self.Status.DELIVERY_PENDING else self.Status.ALLOCATION_PENDING
        if new_status != self.status:
            self.ensure_transition(new_status)
        self.allocated_vehicle = None
        self.allocated_at = None
        self.allocation_skip_reason = ""
        self.status = new_status
        self.save(update_fields=["allocated_vehicle", "allocated_at", "allocation_skip_reason", "status", "updated_at"])
        OrderChange.objects.create(
            order=self, actor_name=actor_name, reason=reason or f"取消配車 {vehicle}",
            changes={"已配車輛": {"before": str(vehicle), "after": "未配車"}},
        )
        OrderEvent.objects.create(
            order=self, event_type="unallocated", actor_name=actor_name,
            description=f"取消配車：{vehicle}，車輛回到可銷售，訂單回到待配車{suffix}",
        )
        return vehicle

    def __str__(self):
        return f"{self.number}／{self.owner_name}"


class DeliveryRecord(TimeStampedModel):
    order = models.OneToOneField(
        SalesOrder,
        on_delete=models.CASCADE,
        related_name="delivery_record",
        verbose_name="訂單",
    )
    recipient_name = models.CharField("實際收車人", max_length=160)
    recipient_phone = models.CharField("收車人電話", max_length=30, blank=True)
    carrier_name = models.CharField("託運公司", max_length=160, blank=True)
    handover_location = models.CharField("實際交付地點", max_length=250)
    vehicle_condition_note = models.TextField("交付車況")
    condition_checked = models.BooleanField("已核對車況", default=False)
    documents_checked = models.BooleanField("已核對交付文件", default=False)
    keys_checked = models.BooleanField("已核對鑰匙", default=False)
    accessories_checked = models.BooleanField("已核對配件與贈品", default=False)
    payment_checked = models.BooleanField("已核對收款狀態", default=False)
    on_account_amount = models.DecimalField(
        "交車時車行未付金額", max_digits=12, decimal_places=0, default=0, editable=False,
    )
    damage_found = models.BooleanField("發現刮傷或損壞", default=False)
    damage_note = models.TextField("刮傷／損壞說明", blank=True)
    handover_photo = models.ImageField(
        "交付照片", upload_to="orders/delivery/%Y/%m/", blank=True
    )
    note = models.TextField("交付備註", blank=True)
    completed_by = models.CharField("交付登記人員", max_length=150)

    class Meta:
        verbose_name = "交付紀錄"
        verbose_name_plural = "交付紀錄"

    def clean(self):
        errors = {}
        # 車況、交付文件、鑰匙、配件四項核對拿掉（使用者 2026-10-22 T-74），只留系統的收款狀態核對。
        for field_name, label in (
            ("payment_checked", "收款狀態"),
        ):
            if not getattr(self, field_name):
                errors[field_name] = f"必須完成{label}核對。"
        if self.damage_found and not self.damage_note.strip():
            errors["damage_note"] = "發現刮傷或損壞時必須填寫說明。"
        if (
            self.order_id
            and self.order.delivery_method == SalesOrder.DeliveryMethod.CARRIER
            and not self.carrier_name.strip()
        ):
            errors["carrier_name"] = "委託託運時必須填寫託運公司。"
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.order.number}／{self.recipient_name}"


class OrderOperationsProfile(TimeStampedModel):
    MANUAL_PROTECTABLE_FINANCIAL_FIELDS = (
        "vehicle_cost",
        "registration_tax_expense",
        "compulsory_insurance_expense",
        "plate_selection_expense",
        "registration_tax_income",
        "compulsory_insurance_income",
        "plate_selection_income",
        "agency_fee_income",
        "installment_fee_expense",
        "sales_bonus",
        "promotion_subsidy",
        "installment_interest_subsidy",
        "insurance_commission",
        "actual_disbursement",
        "dealer_commission_expense",
    )

    class AgencyStatus(models.TextChoices):
        NOT_SUBMITTED = "not_submitted", "未送件"
        SUBMITTED = "submitted", "已送件"
        SUPPLEMENT = "supplement", "待補件"
        REVIEWING = "reviewing", "審核中"
        APPROVED = "approved", "已核准"
        PAID = "paid", "已撥款"
        NOT_APPLICABLE = "not_applicable", "不適用"

    order = models.OneToOneField(
        SalesOrder,
        on_delete=models.CASCADE,
        related_name="operations",
        verbose_name="訂單",
    )
    dealer_name = models.CharField("車行", max_length=160, blank=True)
    actual_disbursement = models.DecimalField("實際撥款", max_digits=16, decimal_places=0, default=0)
    vehicle_cost = models.DecimalField("車輛成本", max_digits=16, decimal_places=0, default=0)
    vehicle_cost_manual = models.BooleanField("車輛成本已人工調整", default=False)
    vehicle_cost_rule = models.ForeignKey(
        VehicleSettlementCostRule,
        on_delete=models.SET_NULL,
        related_name="order_snapshots",
        verbose_name="套用成本規則",
        blank=True,
        null=True,
    )
    vehicle_cost_registration_date = models.DateField(
        "成本認列領牌日",
        blank=True,
        null=True,
    )
    vehicle_cost_locked_at = models.DateTimeField(
        "成本鎖定時間",
        blank=True,
        null=True,
    )
    vehicle_cost_locked_by = models.CharField(
        "成本鎖定人員",
        max_length=150,
        blank=True,
    )
    incentive_rule = models.ForeignKey(
        VehicleIncentiveRule,
        on_delete=models.SET_NULL,
        related_name="order_snapshots",
        verbose_name="套用獎勵補助版本",
        blank=True,
        null=True,
    )
    incentive_registration_date = models.DateField(
        "獎勵補助認列領牌日",
        blank=True,
        null=True,
    )
    incentive_locked_at = models.DateTimeField(
        "獎勵補助鎖定時間",
        blank=True,
        null=True,
    )
    incentive_locked_by = models.CharField(
        "獎勵補助鎖定人員",
        max_length=150,
        blank=True,
    )
    manual_financial_fields = models.JSONField(
        "已人工調整財務欄位",
        default=list,
        blank=True,
        help_text="記錄不應再被訂單同步覆蓋的收支欄位。",
    )
    payment_disbursement_snapshot = models.JSONField(
        "收款連動前撥款快照", default=dict, blank=True, editable=False,
        help_text="取消收款確認時恢復先前值；不回推舊資料。",
    )
    registration_tax_expense = models.DecimalField("領牌稅金支出", max_digits=16, decimal_places=0, default=0)
    compulsory_insurance_expense = models.DecimalField("強制險支出", max_digits=16, decimal_places=0, default=0)
    plate_selection_expense = models.DecimalField("選號支出", max_digits=16, decimal_places=0, default=0)
    gift_expense = models.DecimalField("贈品支出", max_digits=16, decimal_places=0, default=0)
    shipping_expense = models.DecimalField("運費支出", max_digits=16, decimal_places=0, default=0)
    dealer_commission_expense = models.DecimalField("車行傭金支出", max_digits=16, decimal_places=0, default=0)
    dealer_commission_base = models.DecimalField(
        "車行基礎佣金快照", max_digits=12, decimal_places=0, default=0
    )
    dealer_commission_adjustment = models.DecimalField(
        "車行加減佣金快照", max_digits=12, decimal_places=0, default=0
    )
    dealer_commission_policy = models.ForeignKey(
        SalesSourceBrandPolicy,
        on_delete=models.SET_NULL,
        related_name="order_snapshots",
        verbose_name="套用車行品牌規則",
        blank=True,
        null=True,
    )
    dealer_commission_registration_date = models.DateField(
        "車行佣金認列領牌日", blank=True, null=True
    )
    dealer_commission_locked_at = models.DateTimeField(
        "車行佣金鎖定時間", blank=True, null=True
    )
    card_fee_expense = models.DecimalField("銀行刷卡手續費支出", max_digits=16, decimal_places=0, default=0)
    registration_tax_income = models.DecimalField("領牌稅金收入", max_digits=16, decimal_places=0, default=0)
    compulsory_insurance_income = models.DecimalField("強制險收入", max_digits=16, decimal_places=0, default=0)
    agency_fee_income = models.DecimalField("代辦費收入", max_digits=16, decimal_places=0, default=0)
    plate_selection_income = models.DecimalField("選號收入", max_digits=16, decimal_places=0, default=0)
    installment_fee_income = models.DecimalField("分期手續費收入", max_digits=16, decimal_places=0, default=0)
    card_fee_income = models.DecimalField("刷卡手續費收入", max_digits=16, decimal_places=0, default=0)
    other_income = models.DecimalField("其他收入", max_digits=16, decimal_places=0, default=0)
    scrap_agency_income = models.DecimalField("報廢代辦收入", max_digits=16, decimal_places=0, default=0)
    scrap_vehicle_income = models.DecimalField("報廢車收入", max_digits=16, decimal_places=0, default=0)
    sales_bonus = models.DecimalField("實銷獎勵金", max_digits=16, decimal_places=0, default=0)
    promotion_subsidy = models.DecimalField("促銷補助金", max_digits=16, decimal_places=0, default=0)
    installment_interest_subsidy = models.DecimalField("分期補貼息", max_digits=16, decimal_places=0, default=0)
    insurance_commission = models.DecimalField("強制險傭金", max_digits=16, decimal_places=0, default=0)
    credit_card_commission = models.DecimalField("信用卡傭金", max_digits=16, decimal_places=0, default=0)
    payment_confirmed = models.BooleanField("確認收款", default=False)
    installment_transfer_confirmed = models.BooleanField("分期公司確認匯款", default=False)
    invoice_date = models.DateField("發票日期", blank=True, null=True)
    balance_invoice_number = models.CharField("尾款發票號碼", max_length=80, blank=True)
    subsidy_amount = models.DecimalField("補助金額", max_digits=12, decimal_places=0, default=0)
    bank_name = models.CharField("銀行", max_length=120, blank=True)
    remittance_account = models.CharField("匯款帳戶", max_length=120, blank=True)
    # T-428（使用者 2026-12-04 選 B）：新舊車主不同人時，舊車主自己的銀行與帳號；完全選填，不提醒、不擋任何步驟。
    # 上面那組（bank_name／remittance_account）仍是買受人（新車主）的撥款帳戶，退稅同意書照印那組。
    old_owner_bank_name = models.CharField("舊車主銀行", max_length=120, blank=True, default="", db_default="")
    old_owner_remittance_account = models.CharField("舊車主匯款帳戶", max_length=120, blank=True, default="", db_default="")
    subsidy_applied_on = models.DateField("申請日", blank=True, null=True)
    industry_bureau_status = models.CharField("工業局", max_length=30, choices=AgencyStatus.choices, default=AgencyStatus.NOT_SUBMITTED)
    environment_ministry_status = models.CharField("環境部", max_length=30, choices=AgencyStatus.choices, default=AgencyStatus.NOT_SUBMITTED)
    local_government_status = models.CharField("縣市政府", max_length=30, choices=AgencyStatus.choices, default=AgencyStatus.NOT_SUBMITTED)
    old_vehicle_engine_number = models.CharField("舊車引擎號碼", max_length=80, blank=True)
    old_vehicle_brand = models.CharField("舊車廠牌", max_length=120, blank=True)
    old_vehicle_displacement_cc = models.PositiveSmallIntegerField("舊車排氣量", blank=True, null=True)
    old_vehicle_manufactured_on = models.DateField("舊車出廠日期", blank=True, null=True)
    scrapped_on = models.DateField("報廢日期", blank=True, null=True)
    recycled_on = models.DateField("回收日期", blank=True, null=True)
    vehicle_control_account = models.CharField("車控帳號", max_length=160, blank=True)
    vehicle_control_password_encrypted = models.TextField("車控密碼（加密）", blank=True)
    battery_plan = models.CharField("電池合約方案", max_length=160, blank=True)
    battery_activated_on = models.DateField("電池合約啟用日期", blank=True, null=True)
    battery_account = models.CharField("電池合約帳號", max_length=160, blank=True)
    battery_password_encrypted = models.TextField("電池合約密碼（加密）", blank=True)
    # 交車前確認的備註（例如月租 499 方案）；原名「電池方案」，使用者 2026-10-15 改名。
    battery_rate_plan = models.CharField("備註", max_length=160, blank=True)
    helmet = models.CharField("安全帽", max_length=250, blank=True)
    company_gift_or_remittance = models.CharField("公司禮券、匯款", max_length=250, blank=True)
    other_fulfillment = models.TextField("其他", blank=True)
    platform_gift = models.CharField("平台贈品", max_length=250, blank=True)
    customer_service_phone = models.CharField("客服電話", max_length=50, blank=True)
    vehicle_control_confirmed_at = models.DateTimeField("車控與電池合約確認時間", blank=True, null=True, editable=False)
    vehicle_control_confirmed_by = models.CharField("車控與電池合約確認人", max_length=150, blank=True, editable=False)
    fulfillment_confirmed_at = models.DateTimeField("贈品與履約確認時間", blank=True, null=True, editable=False)
    fulfillment_confirmed_by = models.CharField("贈品與履約確認人", max_length=150, blank=True, editable=False)
    installment_info = models.TextField("分期資訊", blank=True)
    updated_by = models.CharField("最後更新人員", max_length=150, blank=True)

    legacy_finance_reconciliation = models.JSONField("匯入財務核對", default=dict, blank=True, editable=False)
    legacy_card_fee_expense = models.DecimalField("匯入信用卡手續費支出", max_digits=16, decimal_places=0, default=0)
    installment_fee_expense = models.DecimalField("分期手續費支出", max_digits=16, decimal_places=0, default=0)
    # 牌險手續費支出（T-332 A 案，使用者 2026-11-28）：向客人收的牌險費比規則算出的多時，差額是否真有手續費支出只有店家知道，
    # 一律人工填寫、系統不自動算也不帶差額；所有品牌與交易類型都顯示，計入支出合計與淨利。db_default 讓上一版寫入也不失敗。
    plate_insurance_fee_expense = models.DecimalField(
        "牌險手續費支出", max_digits=16, decimal_places=0, default=0, db_default=0
    )
    used_vehicle_expense = models.DecimalField("中古車支出", max_digits=16, decimal_places=0, default=0)
    gift_shipping_expense = models.DecimalField("贈品、運費合併支出", max_digits=16, decimal_places=0, default=0)
    friendly_dealer_bonus_expense = models.DecimalField("友善車行獎金支出", max_digits=16, decimal_places=0, default=0)
    first_sale_bonus_expense = models.DecimalField("首賣獎金支出", max_digits=16, decimal_places=0, default=0)
    volume_bonus_expense = models.DecimalField("歷史台數獎金支出", max_digits=16, decimal_places=0, default=0)
    used_vehicle_income = models.DecimalField("中古車收入", max_digits=16, decimal_places=0, default=0)
    card_installment_fee_income = models.DecimalField("刷卡、分期手續費合併收入", max_digits=16, decimal_places=0, default=0)
    yamaha_bonus_income = models.DecimalField("山葉獎金收入", max_digits=16, decimal_places=0, default=0)
    friendly_dealer_bonus_income = models.DecimalField("友善車行獎金收入", max_digits=16, decimal_places=0, default=0)

    INCOME_FIELDS = (
        "used_vehicle_income", "card_installment_fee_income", "yamaha_bonus_income", "friendly_dealer_bonus_income",
        "registration_tax_income", "compulsory_insurance_income",
        "agency_fee_income", "plate_selection_income", "installment_fee_income",
        "card_fee_income", "other_income", "scrap_agency_income",
        "scrap_vehicle_income",
    )
    EXPENSE_FIELDS = (
        "legacy_card_fee_expense",
        "installment_fee_expense", "used_vehicle_expense", "gift_shipping_expense",
        "friendly_dealer_bonus_expense", "first_sale_bonus_expense", "volume_bonus_expense",
        "registration_tax_expense",
        "compulsory_insurance_expense", "plate_selection_expense",
        "gift_expense", "shipping_expense", "dealer_commission_expense",
        "card_fee_expense", "plate_insurance_fee_expense",
    )
    INCENTIVE_FIELDS = (
        "sales_bonus",
        "promotion_subsidy",
        "installment_interest_subsidy",
        "insurance_commission",
        "credit_card_commission",
    )

    @property
    def total_income(self):
        return sum(
            (getattr(self, field) or Decimal("0") for field in self.INCOME_FIELDS),
            Decimal("0"),
        )

    @property
    def total_expense(self):
        return sum(
            (getattr(self, field) or Decimal("0") for field in self.EXPENSE_FIELDS),
            Decimal("0"),
        )

    @property
    def net_profit(self):
        incentive_total = sum(
            (
                getattr(self, field) or Decimal("0")
                for field in self.INCENTIVE_FIELDS
            ),
            Decimal("0"),
        )
        return (
            (self.actual_disbursement or Decimal("0"))
            - (self.vehicle_cost or Decimal("0"))
            - self.total_expense
            + self.total_income
            + incentive_total
        )

    @property
    def profit_is_ready(self):
        # 系統建立的代交車、中獎車（T-320）沒有車輛成本，成本 0 也算可計入，不列「淨利待補」。
        # Excel 匯入單的收支不變：成本 0 的匯入中獎車照舊列「淨利待補」。
        cost_ready = bool(self.vehicle_cost) or self.order.zero_vehicle_finance
        return cost_ready and self.legacy_finance_reconciliation.get("status", "matched") not in ("missing", "mismatch", "invalid", "preserved_changes")

    @property
    def total_received(self):
        prefetched = getattr(self.order, "_prefetched_objects_cache", {}).get(
            "payment_records"
        )
        if prefetched is not None:
            return sum(
                (
                    record.received_amount or Decimal("0")
                    for record in prefetched
                    if record.confirmed
                ),
                Decimal("0"),
            )
        return self.order.payment_records.filter(confirmed=True).aggregate(
            total=models.Sum("received_amount")
        )["total"] or Decimal("0")

    class Meta:
        verbose_name = "訂單營運資料"
        verbose_name_plural = "訂單營運資料"


_PAYMENT_LEDGER_MAINTENANCE = contextvars.ContextVar("payment_ledger_maintenance", default=False)


@contextlib.contextmanager
def payment_ledger_maintenance():
    """僅供歷史匯入等受控批次使用；一般畫面與服務不得繞過收款防改。

    例外：撤回尾款區登記的「退還溢收」（payment_ledger.withdraw_overpayment_refund，T-495），刪前留快照。"""
    token = _PAYMENT_LEDGER_MAINTENANCE.set(True)
    try:
        yield
    finally:
        _PAYMENT_LEDGER_MAINTENANCE.reset(token)


class PaymentRecord(TimeStampedModel):
    class ReceiptKind(models.TextChoices):
        CUSTOMER = "customer", "客戶收款"
        LENDER = "lender", "分期公司撥款"

    class EntryType(models.TextChoices):
        RECEIPT = "receipt", "收款"
        REVERSAL = "reversal", "沖銷"
        REFUND = "refund", "退款"

    # 已確認的收款即為入帳事實，只能以沖銷／退款列更正，不可直接改寫；勾錯可單獨取消確認。
    LOCKED_FIELDS = (
        "order_id", "entry_type", "reverses_id", "received_amount", "received_on",
        "payment_method", "receiving_account", "card_principal", "card_fee_charged", "bank_card_fee",
    )
    ADJUSTMENT_LOCKED_FIELDS = LOCKED_FIELDS + (
        "expected_amount", "item_name", "system_key", "adjustment_reason", "confirmed",
    )

    def _ledger_violation(self, previous, written_fields):
        def written(name):
            return written_fields is None or name in written_fields or name.removesuffix("_id") in written_fields

        if previous["entry_type"] != self.EntryType.RECEIPT:
            locked = self.ADJUSTMENT_LOCKED_FIELDS
        elif previous["confirmed"]:
            locked = self.LOCKED_FIELDS
        else:
            return ""
        changed = [name for name in locked if written(name) and getattr(self, name) != previous[name]]
        if previous["entry_type"] == self.EntryType.RECEIPT:
            previous_kind = self.ReceiptKind.LENDER if previous["system_key"] in self.PAYOUT_KEYS else previous["receipt_kind"]
            if (written("receipt_kind") or written("system_key")) and self.effective_receipt_kind != previous_kind:
                changed.append("receipt_kind")
            # 勾錯可取消確認（使用者 2026-10-17）：只改勾選、其他入帳欄位不變時允許；已沖銷的收款不可取消。
            if written("confirmed") and not self.confirmed and self.reversal_entries.exists():
                changed.append("confirmed")
        if written("proof") and previous["proof"] and getattr(self.proof, "name", "") != previous["proof"]:
            changed.append("proof")
        if not changed:
            return ""
        if previous["entry_type"] != self.EntryType.RECEIPT:
            return "沖銷與退款紀錄不可修改。"
        return "已確認的收款不可直接修改；如登記有誤，請以沖銷更正後重新登記。"

    @transaction.atomic
    def save(self, *args, **kwargs):
        order = SalesOrder.objects.select_for_update().get(pk=self.order_id)
        fields = ("received_amount", "confirmed", "system_key", "receipt_kind")
        ledger_fields = tuple(dict.fromkeys((
            *fields, *self.ADJUSTMENT_LOCKED_FIELDS, "proof",
        )))
        previous = type(self).objects.filter(pk=self.pk).values(*ledger_fields).first() if self.pk else None
        maintenance = _PAYMENT_LEDGER_MAINTENANCE.get()
        if previous and not maintenance:
            violation = self._ledger_violation(previous, kwargs.get("update_fields"))
            if violation:
                raise ValidationError(violation)
        if self.entry_type == self.EntryType.RECEIPT:
            if self.reverses_id:
                raise ValidationError("只有沖銷紀錄可以指定沖銷對象。")
            # 中古車收款不能刷卡（T-464）：新選刷卡才擋；已存的刷卡舊值、沖銷與退款列不擋，Excel 匯入單不套用。
            if (self.payment_method == SalesOrder.USED_CARD_RECEIPT_METHOD
                    and (previous is None or previous["payment_method"] != self.payment_method)
                    and order.applies_used_vehicle_rules):
                raise ValidationError(SalesOrder.USED_CARD_RECEIPT_ERROR)
            if previous is None and not maintenance and (
                (self.received_amount or 0) < 0 or (self.expected_amount or 0) < 0
            ):
                raise ValidationError("收款金額不可為負數；退款或更正請使用沖銷／退款。")
        elif previous is None and (
            (self.received_amount or 0) >= 0 or self.expected_amount or not self.confirmed
            or not (self.adjustment_reason or "").strip()
            or (self.entry_type == self.EntryType.REVERSAL) != bool(self.reverses_id)
        ):
            raise ValidationError("沖銷／退款紀錄須為已確認的負數金額，並填寫原因。")
        self._disbursement_changed = previous is None or any(
            previous[name] != getattr(self, name) for name in fields
        )
        return super().save(*args, **kwargs)

    @transaction.atomic
    def delete(self, *args, **kwargs):
        SalesOrder.objects.select_for_update().get(pk=self.order_id)
        if not _PAYMENT_LEDGER_MAINTENANCE.get():
            # 收款（含已確認）可直接刪除（使用者 2026-10-21 T-47）；沖銷、退款紀錄與已被沖銷的收款仍不可刪。
            current = type(self).objects.filter(pk=self.pk).values("entry_type").first()
            if current and current["entry_type"] != self.EntryType.RECEIPT:
                raise ValidationError("沖銷與退款紀錄不可刪除。")
            if current and self.reversal_entries.exists():
                raise ValidationError("這筆收款已沖銷，不能刪除。")
        return super().delete(*args, **kwargs)

    order = models.ForeignKey(
        SalesOrder,
        on_delete=models.CASCADE,
        related_name="payment_records",
        verbose_name="訂單",
    )
    system_key = models.CharField(
        "系統同步代碼",
        max_length=40,
        blank=True,
        help_text="空白代表人工新增的收款紀錄。",
    )
    item_name = models.CharField("收款項目", max_length=160)
    receipt_kind = models.CharField("款項分類", max_length=20, choices=ReceiptKind.choices, default=ReceiptKind.CUSTOMER)

    # 分期公司撥款與平台撥款都是第三方事後撥入的車款，歸在撥款，不算客人付的錢（T-96）。
    PAYOUT_KEYS = ("installment_disbursement", "platform_disbursement")

    @property
    def effective_receipt_kind(self):
        return self.ReceiptKind.LENDER if self.system_key in self.PAYOUT_KEYS else self.receipt_kind

    @property
    def receipt_kind_label(self):
        if self.effective_receipt_kind != self.ReceiptKind.LENDER:
            # 車行單向車行收錢，畫面寫「車行收款」；資料值仍是 customer，計算不變（T-125 問題 2 方案 A）。
            return "車行收款" if self.order.source_type == SalesOrder.SourceType.DEALER else "客戶收款"
        return "平台撥款" if self.order.source_type == SalesOrder.SourceType.PLATFORM else "分期公司撥款"

    @property
    def is_receivable_only(self):
        # 保留原應收與人工調整；沒有實際收款資料的同步列不當作收款明細。
        return bool(self.system_key in {"balance", *self.PAYOUT_KEYS} and not any((
            self.received_amount, self.confirmed, self.confirmed_at, self.confirmed_by,
            self.received_on, self.receiving_account, self.proof, self.note,
            self.card_principal, self.card_fee_charged, self.bank_card_fee,
        )))
    expected_amount = models.DecimalField("應收金額", max_digits=12, decimal_places=0, default=0)
    expected_amount_overridden = models.BooleanField(
        "預計金額已人工調整",
        default=False,
        editable=False,
    )
    expected_amount_override_reason = models.CharField(
        "預計金額調整原因",
        max_length=250,
        blank=True,
    )
    # 系統列（訂金、尾款、撥款）的項目名稱可以改；改過就不再被同步覆寫（T-125 問題 1 方案 B）。
    item_name_overridden = models.BooleanField("項目名稱已手動修改", default=False, db_default=False, editable=False)
    received_amount = models.DecimalField("實收金額", max_digits=12, decimal_places=0, default=0)
    card_principal = models.DecimalField(
        "刷卡本金",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
    )
    card_fee_charged = models.DecimalField(
        "向客戶收取手續費",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
    )
    bank_card_fee = models.DecimalField(
        "銀行實扣手續費",
        max_digits=12,
        decimal_places=0,
        default=0,
        validators=[MinValueValidator(0)],
    )
    received_on = models.DateField("收款日期", blank=True, null=True)
    payment_method = models.CharField("付款方式", max_length=50, blank=True)
    receiving_account = models.CharField("收款帳戶", max_length=120, blank=True)
    confirmed = models.BooleanField("已確認", default=False)
    confirmed_by = models.CharField("確認人員", max_length=150, blank=True)
    confirmed_at = models.DateTimeField("確認時間", blank=True, null=True)
    proof = models.FileField("匯款／收款證明", upload_to="orders/payments/%Y/%m/", blank=True)
    note = models.CharField("備註", max_length=250, blank=True)
    entry_type = models.CharField(
        "款項類型", max_length=20, choices=EntryType.choices, default=EntryType.RECEIPT, editable=False,
    )
    reverses = models.ForeignKey(
        "self", on_delete=models.RESTRICT, null=True, blank=True, editable=False,
        related_name="reversal_entries", verbose_name="沖銷對象",
    )
    adjustment_reason = models.CharField("沖銷／退款原因", max_length=250, blank=True, editable=False)

    @property
    def is_adjustment(self):
        return self.entry_type != self.EntryType.RECEIPT

    @property
    def card_fee_difference(self):
        return (self.card_fee_charged or Decimal("0")) - (
            self.bank_card_fee or Decimal("0")
        )

    @property
    def outstanding_amount(self):
        return max(
            (self.expected_amount or Decimal("0"))
            - (self.received_amount or Decimal("0")),
            Decimal("0"),
        )

    @property
    def is_settled(self):
        return bool(
            (self.expected_amount or Decimal("0")) <= 0
            or (self.confirmed and self.outstanding_amount <= 0)
        )

    class Meta:
        ordering = ["received_on", "id"]
        indexes = [
            models.Index(
                fields=["order", "confirmed"], name="payment_order_confirmed_idx"
            )
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "system_key"],
                condition=~models.Q(system_key=""),
                name="unique_order_system_payment",
            ),
            models.UniqueConstraint(
                fields=["reverses"],
                condition=Q(entry_type="reversal"),
                name="payment_single_reversal",
            ),
            models.CheckConstraint(
                condition=Q(entry_type="receipt") | (
                    Q(received_amount__lt=0) & Q(expected_amount=0) & Q(confirmed=True)
                ),
                name="payment_adjustment_negative",
            ),
            models.CheckConstraint(
                condition=Q(reverses__isnull=True) | Q(entry_type="reversal"),
                name="payment_reverses_only_reversal",
            ),
        ]
        verbose_name = "收款紀錄"
        verbose_name_plural = "收款紀錄"


class Notification(TimeStampedModel):
    """通知 outbox：交易提交後才建立，背景發送並記錄失敗與重試。"""

    class Channel(models.TextChoices):
        IN_APP = "in_app", "系統內"
        EMAIL = "email", "Email"

    class Status(models.TextChoices):
        PENDING = "pending", "待發送"
        SENT = "sent", "已送達"
        FAILED = "failed", "發送失敗"
        SKIPPED = "skipped", "未設定通道"

    order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, null=True, blank=True, related_name="notifications")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="dmis_notifications")
    channel = models.CharField("通道", max_length=20, choices=Channel.choices, default=Channel.IN_APP)
    event_key = models.CharField("事件", max_length=60)
    dedupe_key = models.CharField("去重代碼", max_length=200, unique=True)
    title = models.CharField("標題", max_length=160)
    body = models.TextField("內容", blank=True)
    status = models.CharField("狀態", max_length=20, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveSmallIntegerField("嘗試次數", default=0)
    last_error = models.CharField("最後錯誤", max_length=500, blank=True)
    sent_at = models.DateTimeField("送達時間", null=True, blank=True)
    read_at = models.DateTimeField("已讀時間", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["recipient", "channel", "read_at"], name="notification_inbox_idx")]
        verbose_name = "通知"
        verbose_name_plural = "通知"

    def __str__(self):
        return f"{self.get_channel_display()}／{self.title}"


class RegistrationDocument(TimeStampedModel):
    class DocumentType(models.TextChoices):
        NEW_LICENSE = "new_license", "新行照照片"
        REGISTRATION_APPLICATION = (
            "registration_application",
            "新車領牌登記書",
        )
        MOTOR_VEHICLE_RECEIPT = "motor_vehicle_receipt", "監理站單據"
        INVOICE = "invoice", "發票"
        COMPULSORY_INSURANCE = "compulsory_insurance", "強制險單"
        PLATE_SELECTION = "plate_selection", "選號單"
        OTHER_INSURANCE = "other_insurance", "其他保險單"
        OTHER = "other", "其他領牌相關資料"

    @classmethod
    def multi_document_types(cls):
        """可一張訂單存多份、不是固定文件格的類型（其他領牌相關資料：使用者 2026-10-22 T-101）。"""
        return frozenset({cls.DocumentType.OTHER_INSURANCE, cls.DocumentType.OTHER})

    @classmethod
    def retired_document_types(cls):
        """保留歷史檔案與顯示名稱，但不再接受新上傳或列入流程。"""
        return frozenset({cls.DocumentType.MOTOR_VEHICLE_RECEIPT})

    @classmethod
    def active_fixed_document_types(cls):
        # 領牌固定文件格；全部選填，不是領牌完成條件（2026-11-11 T-145，見 SalesOrder.required_registration_document_types）。
        return (
            cls.DocumentType.NEW_LICENSE,
            cls.DocumentType.REGISTRATION_APPLICATION,
            cls.DocumentType.INVOICE,
            cls.DocumentType.PLATE_SELECTION,
            cls.DocumentType.COMPULSORY_INSURANCE,
        )

    order = models.ForeignKey(
        SalesOrder,
        on_delete=models.CASCADE,
        related_name="registration_documents",
        verbose_name="訂單",
    )
    document_type = models.CharField(
        "文件類型", max_length=40, choices=DocumentType.choices
    )
    name = models.CharField("文件名稱", max_length=160, blank=True)
    file = models.FileField(
        "檔案", upload_to="orders/registration/%Y/%m/"
    )
    uploaded_by = models.CharField("上傳人員", max_length=150, blank=True)

    class Meta:
        ordering = ["document_type", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "document_type"],
                condition=~models.Q(document_type__in=["other_insurance", "other"]),
                name="unique_fixed_registration_document",
            )
        ]
        verbose_name = "領牌文件"
        verbose_name_plural = "領牌文件"

    @property
    def type_label(self):
        """文件類型名稱；中古車的行照叫「行照照片」（T-469，同 SalesOrder.registration_document_label）。"""
        return self.order.registration_document_label(self.document_type)

    @property
    def display_name(self):
        return self.name or self.type_label

    def delete_with_file(self):
        stored_file = self.file
        super().delete()
        if stored_file:
            stored_file.delete(save=False)

    def __str__(self):
        return f"{self.order.number}／{self.display_name}"


class OrderAttachment(TimeStampedModel):
    """訂單的其他附件：任何檔案，只給店內人員（使用者 2026-10-13 選 A）。"""

    MAX_PER_ORDER = 50

    order = models.ForeignKey(
        SalesOrder,
        on_delete=models.CASCADE,
        related_name="other_attachments",
        verbose_name="訂單",
    )
    name = models.CharField("原始檔名", max_length=200)
    note = models.CharField("說明", max_length=250, blank=True)
    file = models.FileField("檔案", upload_to="orders/attachments/%Y/%m/")
    uploaded_by = models.CharField("上傳人員", max_length=150, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        verbose_name = "訂單其他附件"
        verbose_name_plural = "訂單其他附件"

    @property
    def suffix(self):
        stem, dot, suffix = self.name.rpartition(".")
        return f".{suffix.lower()}" if dot and stem else ""

    @property
    def extension(self):
        return self.suffix.removeprefix(".").upper() or "檔案"

    @property
    def is_preview_type(self):
        return self.suffix in {".jpg", ".jpeg", ".png", ".webp", ".pdf"}

    def __str__(self):
        return f"{self.order.number}／{self.name}"


class SubsidyDocument(TimeStampedModel):
    class DocumentType(models.TextChoices):
        OLD_OWNER_ID_FRONT = "old_owner_id_front", "舊車主身分證正面"
        OLD_OWNER_ID_BACK = "old_owner_id_back", "舊車主身分證反面"
        OLD_VEHICLE_REGISTRATION = "old_vehicle_registration", "舊車行照"
        SCRAP_CERTIFICATE = "scrap_certificate", "報廢證明"
        RECYCLING_RECEIPT = "recycling_receipt", "回收管制聯"
        NEW_OWNER_BANKBOOK = "new_owner_bankbook", "新車主存摺封面"
        OLD_OWNER_BANKBOOK = "old_owner_bankbook", "舊車主存摺封面"
        OWNER_DECLARATION = "owner_declaration", "新舊車主不同人聲明書"
        OTHER = "other", "其他補助文件"

    order = models.ForeignKey(
        SalesOrder,
        on_delete=models.CASCADE,
        related_name="subsidy_documents",
        verbose_name="訂單",
    )
    document_type = models.CharField(
        "文件類型", max_length=40, choices=DocumentType.choices
    )
    name = models.CharField("文件名稱", max_length=160, blank=True)
    note = models.CharField("備註", max_length=250, blank=True)
    file = models.FileField(
        "檔案", upload_to="orders/subsidy/%Y/%m/"
    )
    uploaded_by = models.CharField("上傳人員", max_length=150, blank=True)
    # T-451：圖片的裁切參數（四角、上緣等，格式同 id_card_crop），原檔不改；NULL＝沒調整過，替換檔案時清掉。
    crop = models.JSONField("裁切", blank=True, null=True)

    class Meta:
        ordering = ["document_type", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "document_type"],
                condition=~models.Q(document_type="other"),
                name="unique_subsidy_document",
            )
        ]
        verbose_name = "汰舊補助文件"
        verbose_name_plural = "汰舊補助文件"

    def delete_with_file(self):
        stored_file = self.file
        super().delete()
        if stored_file:
            stored_file.delete(save=False)

    def __str__(self):
        return f"{self.order.number}／{self.name or self.get_document_type_display()}"


class OrderDraft(TimeStampedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_account = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="order_drafts", verbose_name="下單帳號")
    data = models.JSONField("草稿內容", default=dict, blank=True)

    @property
    def is_reception_draft(self):
        return bool(self.data.get("_reception"))
    id_front = models.ImageField(
        "證件正面", upload_to="drafts/id/%Y/%m/", blank=True
    )
    id_back = models.ImageField(
        "證件反面", upload_to="drafts/id/%Y/%m/", blank=True
    )
    id_front_crop = models.JSONField("證件正面裁切", blank=True, null=True)
    id_back_crop = models.JSONField("證件反面裁切", blank=True, null=True)
    revision = models.PositiveIntegerField("版本", default=1)
    created_by = models.CharField("建立人員", max_length=150, blank=True)
    updated_by = models.CharField("最後編輯人員", max_length=150, blank=True)
    editing_session = models.CharField("編輯工作階段", max_length=40, blank=True)
    editing_by = models.CharField("目前編輯人員", max_length=150, blank=True)
    editing_at = models.DateTimeField("最後編輯心跳", blank=True, null=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "訂單草稿"
        verbose_name_plural = "訂單草稿"

    @property
    def display_name(self):
        return self.data.get("owner_name") or "尚未填寫車主"

    @property
    def display_vehicle(self):
        model_id = self.data.get("vehicle_model")
        if not model_id:
            return "尚未選擇車型"
        vehicle = VehicleModel.objects.filter(pk=model_id).first()
        return str(vehicle) if vehicle else "原車型已不存在"

    def delete_with_files(self):
        front = self.id_front
        back = self.id_back
        super().delete()
        if front:
            front.delete(save=False)
        if back:
            back.delete(save=False)


class DraftFieldState(models.Model):
    draft = models.ForeignKey(
        OrderDraft, on_delete=models.CASCADE, related_name="field_states"
    )
    field_key = models.CharField("欄位識別碼", max_length=200)
    value = models.JSONField("欄位值", default=str)
    version = models.PositiveIntegerField("欄位版本", default=0)
    updated_by = models.CharField("最後編輯人員", max_length=150, blank=True)
    updated_at = models.DateTimeField("更新時間", auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["draft", "field_key"], name="unique_draft_field_state"
            )
        ]


class DraftFieldPresence(models.Model):
    draft = models.ForeignKey(
        OrderDraft, on_delete=models.CASCADE, related_name="field_presences"
    )
    session_key = models.CharField("編輯工作階段", max_length=40)
    client_id = models.CharField("瀏覽器連線", max_length=64)
    field_key = models.CharField("目前欄位", max_length=200, blank=True)
    editing_by = models.CharField("編輯人員", max_length=150)
    color = models.CharField("識別顏色", max_length=20, blank=True)
    updated_at = models.DateTimeField("最後活動時間", auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["draft", "session_key", "client_id"],
                name="unique_draft_editor_client",
            )
        ]


class AccessoryLine(TimeStampedModel):
    class LineType(models.TextChoices):
        PURCHASE = "purchase", "加購"
        GIFT = "gift", "贈送"

    order = models.ForeignKey(
        SalesOrder, on_delete=models.CASCADE, related_name="accessories"
    )
    accessory_product = models.ForeignKey(
        AccessoryProduct,
        on_delete=models.PROTECT,
        related_name="order_lines",
        verbose_name="配件主檔",
        blank=True,
        null=True,
    )
    name = models.CharField("配件名稱", max_length=160)
    quantity = models.PositiveSmallIntegerField("數量", default=1)
    line_type = models.CharField(
        "類型", max_length=20, choices=LineType.choices, default=LineType.PURCHASE
    )
    amount = models.DecimalField(
        "配件售價", max_digits=12, decimal_places=0, default=0
    )
    labor_fee = models.DecimalField(
        "安裝工資", max_digits=12, decimal_places=0, default=0
    )
    note = models.CharField("備註", max_length=250, blank=True)
    # 配件金快照（T-305）：建立明細時由主檔種類帶入，主檔斷開連結後仍看得出是配件金。
    is_credit = models.BooleanField("配件金", default=False, db_default=False, editable=False)
    # 贈送強制險快照（T-309）：建立明細時由主檔種類帶入；送了牌險費扣掉強制險、強制險不列收入（services/compulsory_gift.py）。
    is_compulsory_insurance = models.BooleanField("贈送強制險", default=False, db_default=False, editable=False)

    class Meta:
        ordering = ["id"]
        verbose_name = "配件"
        verbose_name_plural = "配件"
        constraints = [
            # 一般配件與自行填寫不能是負數；配件金只能是負的面額、沒有工資、數量 1、加購（T-305）。
            models.CheckConstraint(
                condition=(Q(is_credit=False) & Q(amount__gte=0) & Q(labor_fee__gte=0))
                | (Q(is_credit=True) & Q(amount__lte=0) & Q(labor_fee=0) & Q(quantity=1) & Q(line_type="purchase")),
                name="accessory_line_credit_amounts",
            ),
            # 贈送強制險（T-309）：只能贈送、0 元、數量 1，不是配件金。
            models.CheckConstraint(
                condition=Q(is_compulsory_insurance=False)
                | (Q(is_credit=False) & Q(amount=0) & Q(labor_fee=0) & Q(quantity=1) & Q(line_type="gift")),
                name="accessory_line_compulsory_insurance_gift",
            ),
        ]

    @property
    def line_total(self):
        """本列面額；配件金是負的面額，實際折抵（最多折到配件小計 0）看 `SalesOrder.accessory_lines`。"""
        if self.line_type == self.LineType.GIFT:
            return 0
        return (self.amount + self.labor_fee) * self.quantity

    @property
    def display_total(self):
        return (self.amount + self.labor_fee) * self.quantity

    def __str__(self):
        return self.name


class OtherFeeLine(TimeStampedModel):
    order = models.ForeignKey(
        SalesOrder, on_delete=models.CASCADE, related_name="other_fees"
    )
    name = models.CharField("費用項目", max_length=160)
    amount = models.DecimalField("金額", max_digits=12, decimal_places=0)

    class Meta:
        ordering = ["id"]
        verbose_name = "其他費用"
        verbose_name_plural = "其他費用"

    def __str__(self):
        return self.name


class OrderEvent(TimeStampedModel):
    order = models.ForeignKey(
        SalesOrder, on_delete=models.CASCADE, related_name="events"
    )
    event_type = models.CharField("事件類型", max_length=50)
    description = models.TextField("內容")
    actor_name = models.CharField("操作人員", max_length=150, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "訂單事件"
        verbose_name_plural = "訂單事件"


class OrderChange(TimeStampedModel):
    order = models.ForeignKey(
        SalesOrder, on_delete=models.CASCADE, related_name="changes"
    )
    reason = models.TextField("變更原因")
    changes = models.JSONField("欄位變更", default=dict)
    actor_name = models.CharField("操作人員", max_length=150)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "訂單變更"
        verbose_name_plural = "訂單變更"


class SalesOrderSearchIndex(TimeStampedModel):
    order = models.OneToOneField(
        SalesOrder,
        on_delete=models.CASCADE,
        related_name="search_index",
        primary_key=True,
    )
    search_text = models.TextField("搜尋文字", blank=True)
    match_payload = models.JSONField("命中欄位資料", default=list, blank=True)
    safe_search_text = models.TextField("不含原始財務的搜尋文字", blank=True)
    safe_match_payload = models.JSONField("不含原始財務的命中資料", default=list, blank=True)

    class Meta:
        verbose_name = "訂單搜尋索引"
        verbose_name_plural = "訂單搜尋索引"


class IdOcrJob(TimeStampedModel):
    class DocumentType(models.TextChoices):
        NATIONAL_ID = "national_id", "國民身分證"
        RESIDENT_CERTIFICATE = "resident_certificate", "居留證"

    class Status(models.TextChoices):
        QUEUED = "queued", "排隊中"
        RUNNING = "running", "辨識中"
        SUCCEEDED = "succeeded", "已完成"
        FAILED = "failed", "失敗"
        INVALIDATED = "invalidated", "已失效"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="id_ocr_jobs",
    )
    front = models.ImageField("證件正面", upload_to="ocr_jobs/%Y/%m/")
    back = models.ImageField("證件反面", upload_to="ocr_jobs/%Y/%m/")
    document_type = models.CharField(
        "證件類型",
        max_length=30,
        choices=DocumentType.choices,
        default=DocumentType.NATIONAL_ID,
    )
    photo_token = models.CharField("照片版本", max_length=80)
    status = models.CharField(
        "狀態", max_length=20, choices=Status.choices, default=Status.QUEUED
    )
    result = models.JSONField("辨識結果", default=dict, blank=True)
    error = models.CharField("錯誤訊息", max_length=500, blank=True)
    attempts = models.PositiveSmallIntegerField("嘗試次數", default=0)
    started_at = models.DateTimeField("開始時間", blank=True, null=True)
    finished_at = models.DateTimeField("完成時間", blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["created_by", "status", "-created_at"]),
        ]


class SignedDocumentRender(models.Model):
    """T-506：2.62.x 電子簽署當下凍結的 HTML 快照（含 SHA-256）。

    快照永久保留、唯讀（sales/services/signed_pdf.py）。同一張單同一份文件以最新一筆為準，舊的標成 superseded。
    T-516 收掉背景轉檔：嘗試次數、錯誤、PDF 雜湊、起訖時間、PDF 標題／作者 0242 從程式狀態移除、
    0243 刪除資料庫欄位與狀態索引；pending／running／done／failed 只剩歷史值。
    """

    class Status(models.TextChoices):
        PENDING = "pending", "等待產生"
        RUNNING = "running", "產生中"
        DONE = "done", "已完成"
        FAILED = "failed", "產生失敗"
        SUPERSEDED = "superseded", "已被取代"

    order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name="signed_renders")
    document = models.CharField("文件", max_length=20)
    contract_version = models.CharField("訂購單版本", max_length=20, blank=True, default="", db_default="")
    layout = models.CharField("版面", max_length=20, blank=True, default="", db_default="")
    snapshot = models.FileField("簽署快照", upload_to="orders/signing-snapshots/%Y/%m/")
    snapshot_sha256 = models.CharField("快照 SHA-256", max_length=64)
    fingerprint = models.CharField("內容指紋", max_length=64)
    signed_at = models.DateTimeField("簽署時間")
    status = models.CharField(
        "狀態", max_length=12, choices=Status.choices, default=Status.PENDING, db_default=Status.PENDING,
    )
    created_at = models.DateTimeField("建立時間", null=True, blank=True, default=timezone.now)

    class Meta:
        indexes = [
            models.Index(fields=["order", "document", "-created_at"], name="signed_render_order_idx"),
        ]
        verbose_name = "簽署快照與存檔 PDF"
        verbose_name_plural = "簽署快照與存檔 PDF"

    def __str__(self):
        return f"{self.order_id} {self.document} {self.status}"


class UserAppearancePreference(TimeStampedModel):
    calendar_view = models.CharField("工作日曆檢視", max_length=5, default="month", choices=[("year", "年"), ("month", "月"), ("day", "日")])
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="appearance_preference",
        verbose_name="使用者",
    )
    theme = models.CharField(
        "介面主題",
        max_length=30,
        choices=THEME_CHOICES,
        default=DEFAULT_THEME,
    )
    mobile_quick_links = models.JSONField(
        "手機快速前往",
        default=list,
        blank=True,
        help_text="依顯示順序保存每個帳號選用的手機快捷功能代碼。",
    )
    home_favorites = models.JSONField("首頁我的最愛", null=True, blank=True, default=None)
    home_favorites_version = models.PositiveIntegerField("首頁收藏設定版本", default=0)

    class Meta:
        verbose_name = "使用者外觀偏好"
        verbose_name_plural = "使用者外觀偏好"

    def __str__(self):
        return f"{self.user.get_username()}－{self.get_theme_display()}"


class HelpSeen(models.Model):
    """使用說明「看過」紀錄（T-445 A 案）：首頁導覽看完或略過就記一筆，換電腦、手機都不再自動跑。

    key 只接受 sales/help/tour.py 的 SEEN_KEYS；導覽內容大改時換新 key，所有人會再看一次。
    """
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="help_seen",
                             verbose_name="使用者")
    key = models.CharField("項目", max_length=40)
    seen_at = models.DateTimeField("看過時間", auto_now_add=True)

    class Meta:
        verbose_name = "使用說明看過紀錄"
        verbose_name_plural = "使用說明看過紀錄"
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="help_seen_user_key_unique")]

    def __str__(self):
        return f"{self.user.get_username()}－{self.key}"


def sync_catalog_entry(vehicle_model_id, active):
    """選車上架只跟著機種啟用狀態：啟用即上架、停用即下架，不另外維護。"""
    if active:
        VehicleCatalogEntry.objects.get_or_create(vehicle_model_id=vehicle_model_id, defaults={"published": True})
    VehicleCatalogEntry.objects.filter(vehicle_model_id=vehicle_model_id).exclude(published=active).update(
        published=active, revision=F("revision") + 1, updated_at=timezone.now()
    )


class VehicleCatalogEntry(TimeStampedModel):
    vehicle_model = models.OneToOneField(VehicleModel, on_delete=models.CASCADE, related_name="catalog_entry")
    image = models.ImageField("車款主圖", upload_to="catalog/%Y/%m/", blank=True)
    description = models.TextField("車款介紹", blank=True, max_length=4000)
    published = models.BooleanField("上架至公開選車入口", default=False)
    position = models.PositiveIntegerField("排序（小的在前）", default=0)
    revision = models.PositiveIntegerField(default=0)


class OfficialCatalogBrand(models.TextChoices):
    SYM = "sym", "SYM"
    SUZUKI = "suzuki", "SUZUKI"


class OfficialCatalogCheck(TimeStampedModel):
    """一次原廠官網檢查；只記錄讀取結果，不寫入車型主檔。"""

    class Status(models.TextChoices):
        QUEUED = "queued", "等待中"
        RUNNING = "running", "讀取中"
        SUCCEEDED = "succeeded", "已完成"
        FAILED = "failed", "失敗"

    brand = models.CharField("原廠", max_length=12, choices=OfficialCatalogBrand.choices)
    status = models.CharField("狀態", max_length=12, choices=Status.choices, default=Status.QUEUED)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    job_id = models.CharField(max_length=80, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    pages_total = models.PositiveIntegerField(default=0)
    pages_done = models.PositiveIntegerField(default=0)
    entries_found = models.PositiveIntegerField(default=0)
    error_count = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class OfficialCatalogModel(TimeStampedModel):
    """官網上的一款車（含版本）與系統車型的對應；對應須由人確認。"""

    brand = models.CharField("原廠", max_length=12, choices=OfficialCatalogBrand.choices)
    source_key = models.CharField("官網識別", max_length=160)
    source_url = models.URLField("官網網址", max_length=500)
    name = models.CharField("官網名稱", max_length=200)
    data = models.JSONField("官網內容", default=dict)
    content_hash = models.CharField(max_length=64)
    acknowledged_data = models.JSONField("上次確認的官網內容", default=dict, blank=True)
    acknowledged_hash = models.CharField(max_length=64, blank=True)
    vehicle_model = models.ForeignKey(
        VehicleModel, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="official_catalog_links", verbose_name="對應系統車型",
    )
    linked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    linked_at = models.DateTimeField(null=True, blank=True)
    ignored_hash = models.CharField("忽略時的官網內容", max_length=64, blank=True)
    missing = models.BooleanField("官網已下架", default=False)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_check = models.ForeignKey(OfficialCatalogCheck, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["brand", "name", "source_key"]
        constraints = [
            models.UniqueConstraint(fields=["brand", "source_key"], name="unique_official_catalog_source"),
            models.UniqueConstraint(
                fields=["vehicle_model"], condition=models.Q(vehicle_model__isnull=False),
                name="unique_official_catalog_vehicle_model",
            ),
        ]

    @property
    def is_ignored(self):
        return bool(self.ignored_hash) and self.ignored_hash == self.content_hash

    @property
    def has_changes(self):
        return bool(self.vehicle_model_id) and self.acknowledged_hash != self.content_hash


class OrderAccountProfile(TimeStampedModel):
    """店內帳號的預設店別與訂單資料範圍（系統只有店內人員使用，使用者 2026-10-16）。"""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="order_account")
    source = models.ForeignKey(SalesSource, on_delete=models.PROTECT, null=True, blank=True, verbose_name="預設店別")
    revision = models.PositiveIntegerField(default=0)
    identity_epoch = models.PositiveIntegerField(default=0, editable=False)
    order_scope = models.CharField("訂單資料範圍", max_length=12,
        choices=(("own", "本人建立的訂單"), ("all", "全公司訂單")), default="own")

    @transaction.atomic
    def save(self, *args, **kwargs):
        if kwargs.get("update_fields") is not None and not kwargs["update_fields"]:
            return
        if self.pk:
            previous = type(self).objects.select_for_update().get(pk=self.pk)
            fields = kwargs.get("update_fields")
            source_id = self.source_id if fields is None or {"source", "source_id"}.intersection(fields) else previous.source_id
            self.identity_epoch = previous.identity_epoch + int(source_id != previous.source_id)
            if fields is not None:
                kwargs["update_fields"] = set(fields) | {"identity_epoch"}
        super().save(*args, **kwargs)



class OrderCustomerAccessGrant(TimeStampedModel):
    """只授予客戶視角；不更動銷售來源，也不授予內部業務操作。"""
    order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name="customer_access_grants")
    account = models.ForeignKey(OrderAccountProfile, on_delete=models.CASCADE, related_name="order_grants")
    identity_epoch = models.PositiveIntegerField()
    can_view = models.BooleanField("查看本筆訂單", default=True)
    can_print = models.BooleanField("列印客戶簽署文件", default=False)
    is_override = models.BooleanField("使用本筆自訂權限", default=False)
    active = models.BooleanField("啟用授權", default=True)
    revision = models.PositiveIntegerField(default=1)
    reason = models.CharField("授權／撤銷原因", max_length=500)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("order", "account"), name="unique_order_customer_account")]


class OrderIntakeAttachment(TimeStampedModel):
    checksum = models.CharField(max_length=64)
    order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, null=True, blank=True, related_name="intake_attachments")
    draft = models.ForeignKey(OrderDraft, on_delete=models.CASCADE, null=True, blank=True, related_name="intake_attachments")
    kind = models.CharField("附件類型", max_length=16, choices=(("installment", "分期表"), ("supplement", "補充檔案"), ("owner_bankbook", "車主存摺封面"), ("old_id_front", "舊車主證件正面"), ("old_id_back", "舊車主證件反面"), ("old_bankbook", "舊車主存摺封面")))
    file = models.FileField("附件", upload_to="orders/intake/%Y/%m/")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    name = models.CharField("原始檔名", max_length=200)
    # T-451：補助區沿用的舊車主證件／存摺可裁切；只存參數（格式同 id_card_crop），原檔不改，NULL＝沒調整過。
    crop = models.JSONField("裁切", blank=True, null=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=(models.Q(order__isnull=False, draft__isnull=True) | models.Q(order__isnull=True, draft__isnull=False)), name="intake_attachment_one_parent")]


# 同屬 sales app；分開模組，避免報表定義擴大營運模型檔案。
class OrderIncentiveApplication(TimeStampedModel):
    """訂單套用的原廠獎勵活動明細（T-149）：依實際領牌日，領牌完成後固定；三個金額合計寫在收支欄位。"""

    profile = models.ForeignKey(
        OrderOperationsProfile,
        on_delete=models.CASCADE,
        related_name="incentive_applications",
        verbose_name="訂單收支",
    )
    campaign = models.ForeignKey(
        IncentiveCampaign,
        on_delete=models.PROTECT,
        related_name="order_applications",
        verbose_name="原廠獎勵活動",
    )
    kind = models.CharField("類型", max_length=10, choices=IncentiveCampaign.Kind.choices)
    campaign_name = models.CharField("活動名稱", max_length=120)
    sales_bonus = models.DecimalField("實銷獎勵金", max_digits=12, decimal_places=0, default=0)
    promotion_subsidy = models.DecimalField("促銷補助金", max_digits=12, decimal_places=0, default=0)
    installment_interest_subsidy = models.DecimalField("分期補貼息", max_digits=12, decimal_places=0, default=0)
    registration_date = models.DateField("認列領牌日")

    class Meta:
        ordering = ["-kind", "id"]
        verbose_name = "訂單原廠獎勵明細"
        verbose_name_plural = "訂單原廠獎勵明細"

    def __str__(self):
        return f"{self.profile.order_id}／{self.campaign_name}"


class OrderDealerRewardLine(RewardItemFields):
    """訂單的車行獎勵明細（T-149）：依實際領牌日套用車行獎勵活動，一列一個品項；領牌完成後固定。

    給付列表（T-150）依車行、領牌日查詢本表即可，不必再解析活動條件。
    """

    order = models.ForeignKey(
        SalesOrder,
        on_delete=models.CASCADE,
        related_name="dealer_reward_lines",
        verbose_name="訂單",
    )
    campaign = models.ForeignKey(
        DealerRewardCampaign,
        on_delete=models.PROTECT,
        related_name="order_lines",
        verbose_name="車行獎勵活動",
    )
    campaign_name = models.CharField("活動名稱", max_length=120)
    dealer = models.ForeignKey(
        SalesSource,
        on_delete=models.PROTECT,
        related_name="dealer_reward_lines",
        verbose_name="收款車行",
    )
    catalog_item = models.ForeignKey(
        DealerRewardCatalogItem,
        on_delete=models.PROTECT,
        related_name="order_lines",
        verbose_name="獎勵品項",
        blank=True,
        null=True,
    )
    registration_date = models.DateField("認列領牌日")

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["dealer", "registration_date"], name="order_reward_line_dealer")]
        verbose_name = "訂單車行獎勵明細"
        verbose_name_plural = "訂單車行獎勵明細"


from .reporting.models import ReportDefinition, ReportRevision  # noqa: E402,F401
from .reporting.models import ReportClassification, ReportClassificationRevision  # noqa: E402,F401
from .access.models import UserAccessState, ScreenAccessGrant, ReportAccessGrant, UserAccessRevision  # noqa: E402,F401


class OrderArchiveRecord(models.Model):
    """訂單檔案同步到 NAS 的狀態（使用者 2026-10-13：系統為正本，NAS 為依車型／年／月整理的副本）。"""
    order = models.OneToOneField(SalesOrder, on_delete=models.CASCADE, related_name="archive_record")
    folder = models.CharField("NAS 資料夾（相對路徑）", max_length=500, blank=True)
    files = models.JSONField("系統放入的檔名", default=list, blank=True)
    synced_at = models.DateTimeField("最近同步", null=True, blank=True)
    last_error = models.CharField("最近錯誤", max_length=500, blank=True)


class OrderExportRecord(TimeStampedModel):
    """訂單匯出紀錄（T-232）：誰、何時、匯出哪些欄位與幾張，含不含個資或淨利。

    `baseline` 存每張單匯出當時「之後可回匯修改」欄位的值，回匯時做三方比對（匯出時／系統現值／檔案值），
    匯出後在系統被改過的欄位列為衝突、不覆蓋；檔案本身只放 `token` 的簽章，基準值不靠檔案。
    """

    token = models.UUIDField("匯出代碼", default=uuid.uuid4, unique=True, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="order_export_records", verbose_name="匯出帳號",
    )
    actor_name = models.CharField("匯出人員", max_length=150, blank=True)
    scope = models.JSONField("匯出範圍（篩選條件）", default=dict, blank=True)
    columns = models.JSONField("匯出欄位代碼", default=list, blank=True)
    row_count = models.PositiveIntegerField("匯出張數", default=0)
    contains_pii = models.BooleanField("含個資欄位", default=False)
    contains_finance = models.BooleanField("含收支欄位", default=False)
    contains_profit = models.BooleanField("含淨利欄位", default=False)
    baseline = models.JSONField("回匯比對用的匯出時值", default=dict, blank=True)
    baseline_cleared_at = models.DateTimeField("基準值清除時間", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "訂單匯出紀錄"
        verbose_name_plural = "訂單匯出紀錄"

    def __str__(self):
        return f"{self.actor_name or '未知人員'} {timezone.localtime(self.created_at):%Y/%m/%d %H:%M} 匯出 {self.row_count} 張"


class OrderBulkUpdate(TimeStampedModel):
    """訂單回匯批次修改（T-232 第 3a 版）：一次上傳一筆。

    `rows` 存上傳檔裡每一列的欄位值（已整理成與匯出基準值相同的格式）；預覽每次依系統現值重新比對，
    使用者按確認時帶回預覽的指紋，比對結果變了就整批不寫。寫入結果與當時的勾選存在 `result`／`decisions`。
    """

    class Status(models.TextChoices):
        PREVIEW = "preview", "預覽中"
        APPLIED = "applied", "已寫入"
        DISCARDED = "discarded", "已放棄"

    token = models.UUIDField("回匯代碼", default=uuid.uuid4, unique=True, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="order_bulk_updates", verbose_name="上傳帳號",
    )
    actor_name = models.CharField("上傳人員", max_length=150, blank=True)
    export_record = models.ForeignKey(
        "OrderExportRecord", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="bulk_updates", verbose_name="對應的匯出紀錄",
    )
    file_name = models.CharField("檔名", max_length=255, blank=True)
    status = models.CharField("狀態", max_length=20, choices=Status.choices, default=Status.PREVIEW)
    columns = models.JSONField("檔案欄位代碼", default=list, blank=True)
    rows = models.JSONField("檔案各列的值", default=list, blank=True)
    skipped_rows = models.JSONField("略過的列（沒有系統編號）", default=list, blank=True)
    decisions = models.JSONField("寫入時的勾選", default=dict, blank=True)
    result = models.JSONField("寫入結果", default=dict, blank=True)
    last_error = models.TextField("最近一次確認失敗原因", blank=True)
    applied_at = models.DateTimeField("寫入時間", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "訂單回匯批次修改"
        verbose_name_plural = "訂單回匯批次修改"

    def __str__(self):
        return f"{self.file_name or '回匯'}（{self.get_status_display()}）"


# T-334：原廠代墊／代轉另放一個檔，這裡匯入讓 Django 認得（不影響本檔其他模型）。
from .manufacturer_advance_models import (  # noqa: E402,F401
    ManufacturerAdvance, ManufacturerAdvanceCampaign, ManufacturerAdvanceExclusion, ManufacturerAdvancePayout,
)

# T-405 9-10：依領域從本檔原樣搬出的模型，在這裡 re-export，既有的 from sales.models import 照用。
# 新檔從本檔 import TimeStampedModel 等，所以這幾行必須留在檔尾（那些名稱都已定義後）。
from .price_list_models import PriceListDistributionItem, PriceListDistributionMonth  # noqa: E402,F401
from .account_models import UserAccountAuditLog, UserSecurityProfile  # noqa: E402,F401
