"""說明首頁「你現在要做什麼？」（T-445）：以日常的事為入口，每件事依序列出要看的文章並直接連到要去的畫面。

- 每件事的 steps 是文章 slug，依做事順序；看不到的文章不列。
- requires 是這件事本身需要的路由權限（預設＝open_route）；沒有這個權限、或文章一篇都看不到，整張卡不顯示。
- admin=True 的事只給 admin（目前權限只分 admin／非 admin）。
"""
from dataclasses import dataclass

from django.urls import reverse


@dataclass(frozen=True)
class Task:
    key: str
    title: str
    lead: str
    steps: tuple
    open_route: str
    open_label: str
    requires: str = ""
    admin: bool = False


TASKS = (
    Task("sell", "客人來買車：開單", "選車款、拍證件、收訂金，最後讓客人簽訂購單。",
         ("create-order", "id-photo", "payments", "sign"), "catalog", "去開單", requires="order_start"),
    Task("deliver", "車到了：配車、領牌、交車", "打開那張單，照訂單頁左側的順序一站一站走。",
         ("find-order", "allocate", "registration", "delivery"), "order_list", "打開全部訂單"),
    Task("paperwork", "交車後：文件、補助、結案", "印好文件、跑完補助與原廠活動，最後結案。",
         ("form-print", "subsidy", "manufacturer-advance", "close"), "form_print", "打開套表列印"),
    Task("change", "客人要改單、退訂", "改車款或付款方式，或取消後退款、沒收訂金。",
         ("edit-order", "cancel", "order-deletion"), "order_list", "找那張單"),
    Task("month-end", "月底：結算車行台數獎金", "到車行給付頁，把上個月達標的台數獎金按「結算」，付給車行後再勾已給付。",
         ("dealer-payouts",), "dealer_payout_list", "打開車行給付"),
    Task("stock", "進車、調車、盤點", "新車進來登錄、調給車行，或點現在有幾台。",
         ("inventory",), "inventory_list", "打開車輛庫存"),
    Task("numbers", "看業績", "營運總表看今天要處理的事，報表中心看排行與趨勢。",
         ("operations", "report-ranking"), "operations_report", "打開營運總表"),
    Task("models", "新車款上市、調價", "建機種與售價、上傳車色圖，和原廠官網比對。",
         ("vehicle-models", "catalog-photos", "official-catalog"), "vehicle_model_list", "打開機種與售價", admin=True),
    Task("people", "新同事報到、有人離職", "開帳號、重設密碼、停用帳號。",
         ("accounts", "first-use"), "user_management", "打開帳號管理", admin=True),
    Task("dealers", "車行、傭金與活動設定", "新合作車行、傭金與台數獎金、原廠獎勵方案。",
         ("sales-sources", "dealer-rules", "incentives"), "sales_source_list", "打開通路設定", admin=True),
)


def visible_tasks(policy, titles):
    """titles＝這個人看得到的文章 {slug: 標題}。回傳 (每天的事, admin 的事)。"""
    daily, admin = [], []
    for task in TASKS:
        if task.admin and not policy.root:
            continue
        if not policy.route(task.requires or task.open_route) or not policy.route(task.open_route):
            continue
        links = [{"slug": slug, "title": titles[slug]} for slug in task.steps if slug in titles]
        if not links:
            continue
        (admin if task.admin else daily).append({"task": task, "links": links, "open_url": reverse(task.open_route)})
    return daily, admin
