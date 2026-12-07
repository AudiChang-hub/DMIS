"""原報表非財務分類的唯讀比對口徑；不覆寫 DMIS 主檔或獎金規則。"""
from django.db.models import BooleanField, Case, CharField, F, Func, Q, Value, When
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Coalesce, Replace, Trim, Upper


# 2026-09-08 原報表 MotorType / calc_l2y60pz9wd 實際公式。
# REGEXP_MATCH 是整段匹配，不能替換為 contains 或 regex 搜尋。
# 原公式只有有限文字選項，展開為精確 IN 比對，避免資料庫 regex 方言差異。
MOTOR_TYPE_GROUPS = (
    (("EV062", "EV060L", "EV076", "EV070V", "EV076S", "EV076SZV", "Gogoro", "Pulse", "S2 ABS", "S2ABS"), "白牌電車"),
    (("JEGO", "VIVA", "EZ1", "EZZY", "Ur2"), "綠牌電車"),
    (("BOBE", "SHINE", "TSV57", "M02", "M01", "JDL-B1"), "微型電車"),
    (("UQ", "UC", "UG", "UT", "UT125XZ"), "速克達"),
    (("DRZ-4SM", "GSX", "DS", "DS250"), "擋車"),
)


class ImportedJsonNull(Func):
    """區分 JSON null 與字面文字 null；只接受程式內固定白名單欄位。"""
    output_field = BooleanField()

    def __init__(self, key):
        if key not in ("model_number", "dealer_name_raw"):
            raise ValueError("不支援的匯入文字欄位")
        self.key = key
        super().__init__(F("legacy_snapshot__import_row__mapped_data"))

    def as_sqlite(self, compiler, connection, **extra_context):
        sql, params = compiler.compile(self.source_expressions[0])
        return f"JSON_TYPE({sql}, %s) = 'null'", [*params, '$."' + self.key + '"']

    def as_postgresql(self, compiler, connection, **extra_context):
        sql, params = compiler.compile(self.source_expressions[0])
        return f"({sql} -> %s) = 'null'::jsonb", [*params, self.key]


def imported_text(key):
    # JSON null 與字面文字 "null" 必須區分；SQLite 與 PostgreSQL 結果保持一致。
    return Case(When(ImportedJsonNull(key), then=Value("")),
                default=KeyTextTransform(key, "legacy_snapshot__import_row__mapped_data"), output_field=CharField())


def source_model_query(queryset):
    """歷史訂單沿用匯入映射型號；新訂單以 DMIS 型號分析，不冒充原資料庫。"""
    return queryset.annotate(report_source_model=Coalesce(
        imported_text("model_number"),
        F("vehicle_model__model_number"), output_field=CharField(),
    ))


def motor_type_expression():
    from .classification import classification_expression
    return classification_expression(master_name_fallback=True)


# 代交車、中獎車（T-320）排最後：新增的類別不改既有五類在篩選與圖例的順序；歸類時則最優先（sales_source_expression）。
SOURCE_CLASSIFICATIONS = ("馭盛", "網路平台", "店內員工", "展場", "車行", "代交車", "中獎車", "中古車")
SOURCE_ENERGIES = ("電車", "油車")
ELECTRIC_MODELS = ("BOBE", "VIVAMIX", "VIVABASIC", "TSV57", "SHINE", "S2ABS", "Pulse",
                   "JEGO", "EZ1", "EZZY", "VIVAXLSF", "Ur2", "M01", "M02")


def source_energy_expression():
    """油車／電車分類：依訂單車型主檔的能源別，油車為「油車」，其他（電動、輕型電動、微型電動二輪）一律為「電車」。

    只有沒連到車型主檔（或主檔未填能源別）的訂單，才退回原報表 calc_y9ocl9j2wd 公式：
    EV 大小寫敏感、gogoro 忽略大小寫、其餘整段匹配清單。
    """
    from sales.models import VehicleModel

    master_gas = Q(vehicle_model__energy_type=VehicleModel.EnergyType.GAS)
    master_other = Q(vehicle_model__isnull=False) & ~Q(vehicle_model__energy_type="") & ~master_gas
    legacy_electric = Q(report_source_model__regex=r"^EV") | Q(report_source_model__icontains="gogoro") | Q(report_source_model__in=ELECTRIC_MODELS)
    return Case(
        When(master_gas, then=Value("油車")),
        When(master_other, then=Value("電車")),
        When(legacy_electric, then=Value("電車")),
        default=Value("油車"), output_field=CharField(),
    )


MODEL_PRESENCE = {"present": "有原型號值（包含空字串）", "missing": "原型號為空值或未提供"}


def model_presence_query(queryset):
    """原 Model IS NOT NULL；空字串不同於 NULL，歷史缺鍵也不冒充已知原值。"""
    absent = Q(legacy_snapshot__isnull=False) & (
        ~Q(legacy_snapshot__import_row__mapped_data__has_key="model_number") | Q(ImportedJsonNull("model_number")))
    return queryset.annotate(report_model_presence=Case(
        When(absent, then=Value("missing")), default=Value("present"), output_field=CharField()))


def sales_source_query(queryset):
    """Sales Source / calc_kuiqd3i2wd：沿用歷史原車行文字，不使用正規化後的名稱。"""
    return queryset.annotate(report_source_name=Coalesce(
        imported_text("dealer_name_raw"),
        F("source__name"), Value(""), output_field=CharField(),
    ))


# 報表銷售來源分類（T-183，見 BUSINESS_RULES「報表銷售來源分類」）：先看訂單來源類型，
# 本店單再依原車行文字細分；名單外的本店單歸「馭盛」，不再落到「車行」。
# 代交車、中獎車（T-320）：依訂單交易類型，比其他五類都優先（含匯入的中獎車舊單）；這兩類不計業績。
STORE_STAFF_NAMES = ("文傑", "峻生")
STORE_EXHIBITION_NAMES = ("展場",)
SOURCE_TYPE_CLASSIFICATIONS = {"store": ("馭盛", "店內員工", "展場"), "dealer": ("車行",), "platform": ("網路平台",)}


def sales_source_expression():
    return Case(
        When(transaction_type="proxy_delivery", then=Value("代交車")),
        When(transaction_type="prize", then=Value("中獎車")),
        # 中古車（T-443）：依交易類型另成一類（含匯入的舊中古車單）；不計營運總表台數。
        When(transaction_type="used", then=Value("中古車")),
        When(source_type="platform", then=Value("網路平台")),
        When(source_type="dealer", then=Value("車行")),
        When(report_source_name__in=STORE_STAFF_NAMES, then=Value("店內員工")),
        When(report_source_name__in=STORE_EXHIBITION_NAMES, then=Value("展場")),
        default=Value("馭盛"), output_field=CharField(),
    )


def source_type_to_classifications(source_types):
    """舊網址的來源類型換算成銷售來源（五類是來源類型的細分）。
    代交車、中獎車（T-320）依交易類型另成一類，不在換算內：舊網址的結果不含這兩類的單。"""
    return [label for key in source_types for label in SOURCE_TYPE_CLASSIFICATIONS.get(key, ())]


def source_dealer_query(queryset):
    """Dealer_NotNull：只清理報表分組，不合併或修改正式車行資料。"""
    queryset = sales_source_query(queryset).annotate(report_trimmed_source=Trim(F("report_source_name")))
    cleaned = F("report_source_name")
    # 原 RE2 \\s 為 ASCII [\\t\\n\\f\\r ]，不是 Python 的所有 Unicode 空白。
    for whitespace in (" ", "\t", "\n", "\f", "\r"):
        cleaned = Replace(cleaned, Value(whitespace), Value(""))
    return queryset.annotate(report_dealer_label=Case(
        When(report_trimmed_source="", then=Value("馭盛")),
        default=Upper(Trim(cleaned)), output_field=CharField()))
