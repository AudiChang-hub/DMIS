"""首頁新手導覽（T-445）：3 步，在真實畫面上框出「建立訂單」「全部訂單」「使用說明」。

- 非 admin 帳號第一次到首頁時自動跑；沒有 HelpSeen 紀錄就算沒看過（已在用的同事上線後也會跑一次）。
- admin 不自動跑；任何人都能從說明首頁「重新開始導覽」（首頁 ?tour=1）再看。
- 看完或略過都寫 HelpSeen（伺服器記錄，換裝置不再跑）。導覽內容大改時把 TOUR_KEY 換成新值，所有人會再看一次。
- 每一步的目標在畫面上找不到（沒有權限、選單沒顯示）就跳過那一步。
"""
from dataclasses import dataclass

TOUR_KEY = "tour-v1"
SEEN_KEYS = frozenset({TOUR_KEY})


@dataclass(frozen=True)
class TourStep:
    key: str
    title: str
    text: str
    desktop: tuple  # ((CSS 選擇器, 需要相符的 href 的 context 鍵或 ""), ...)
    mobile: tuple
    needs: str = ""  # context 裡要為真的旗標（例如 order_entry_visible）


STEPS = (
    TourStep("order", "客人來買車，從這裡開單",
             "按「建立訂單」選車款、填資料；填到一半會自動存草稿，回首頁就接得下去。",
             ((".desktop-nav a", "order_entry_url"),), ((".mobile-nav .mobile-new", ""),), needs="order_entry_visible"),
    TourStep("orders", "配車、領牌、交車，都從這裡找單",
             "打開「{orders_group_label}」找到那張單，照訂單頁左側的順序一站一站走。",
             ((".desktop-nav a", "orders_group_url"),), ((".mobile-nav a", "orders_group_url"),), needs="orders_group_visible"),
    TourStep("help", "不會的時候，打開使用說明",
             "電腦在右上的姓名選單、手機在「更多」裡都有「使用說明」；想再看一次導覽，也從那裡開始。",
             ((".account-menu__summary", ""),), ((".mobile-data-menu > summary", ""),)),
)


def tour_steps(context):
    rows = []
    for step in STEPS:
        if step.needs and not context.get(step.needs):
            continue

        def targets(pairs):
            return [{"sel": sel, "href": str(context.get(href_key) or "") if href_key else ""} for sel, href_key in pairs]

        rows.append({"key": step.key, "title": step.title,
                     "text": step.text.format(orders_group_label=context.get("orders_group_label") or "全部訂單"),
                     "desktop": targets(step.desktop), "mobile": targets(step.mobile)})
    return rows


def has_seen(user, key=TOUR_KEY):
    from sales.models import HelpSeen
    return HelpSeen.objects.filter(user=user, key=key).exists()


def should_autostart(user, policy):
    """非 admin、而且還沒看過（沒有紀錄）才自動跑；admin 不需要導覽。"""
    return bool(user.is_authenticated and not policy.root and not has_seen(user))
