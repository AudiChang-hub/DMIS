"""T-508（使用者選 A）：訂購單、個資同意書的字型隨系統提供，網頁、瀏覽器列印、伺服器轉 PDF 用同一份。

- 字型：DMIS Doc Sans（Noto Sans TC 400／700）、DMIS Doc Kai（霞鶩文楷 TC），SIL OFL 1.1，官方來源與 SHA-256 記在
  tools/document_fonts/manifest.json；網頁用 static/fonts/document/*.woff2，Docker 映像與 CI 裝同一份 TTF。
- 文件樣式的字型清單第一順位是這兩套，罕用字缺字時照原清單退回。
- 存檔 HTML（＝T-506 的簽署快照）不引用外部資源，只記家族名；快照列印頁在列印框裡另外連結字型 CSS。
- Linux 轉 PDF（CI 設 DMIS_REQUIRE_DOC_FONTS=1，必須裝好字型）：嵌入的是文件字型，抽出的文字不多空白。

T-514（PM 同意改測試）：簽署存檔與列印改成 reportlab PDF（同一份 TTF，見 document_pdf_fonts）；網頁版只剩簽署頁，
以及 2.62.x 舊單（只有快照、PDF 還沒產生）的快照列印頁，舊單資料用 order_document_page.legacy_signed_snapshot 建。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from pypdf import PdfReader

from sales.models import SalesOrder, SignedDocumentRender
from sales.services.order_document import PRIVACY_CLAUSES, render_archive_html
from sales.tests import test_document_signing as signing
from sales.tests import test_order_flow as flow
from sales.tests.order_document_page import legacy_signed_snapshot

ROOT = Path(settings.BASE_DIR)
DOCUMENT_CSS = ROOT / "static" / "css" / "order-document.css"
FONTS_CSS = ROOT / "static" / "css" / "order-document-fonts.css"
FONT_DIR = ROOT / "static" / "fonts" / "document"
MANIFEST = ROOT / "tools" / "document_fonts" / "manifest.json"
SANS, KAI = "DMIS Doc Sans", "DMIS Doc Kai"
# 罕用字缺字時依序退回的原字型清單（T-489／2.61.1），不能因為加了文件字型就拿掉。
SANS_FALLBACK = ['"Microsoft JhengHei"', '"PingFang TC"', '"Noto Sans TC"', '"Noto Sans CJK TC"', '"WenQuanYi Zen Hei"', "sans-serif"]
KAI_FALLBACK = ['"DFKai-SB"', '"BiauKai"', '"標楷體"', '"Kaiti TC"', '"AR PL KaitiM Big5"', '"AR PL UKai TW"',
                '"AR PL UMing TW"', '"WenQuanYi Zen Hei"', "serif"]
_FACE = re.compile(r"@font-face\s*\{([^}]*)\}")


def font_stack(css, pattern):
    match = re.search(pattern + r"\s*([^;]+);", css)
    return [item.strip() for item in match.group(1).split(",")]


def font_faces():
    faces = []
    for body in _FACE.findall(FONTS_CSS.read_text(encoding="utf-8")):
        family = re.search(r'font-family:\s*"([^"]+)"', body).group(1)
        weight = int(re.search(r"font-weight:\s*(\d+)", body).group(1))
        url = re.search(r'src:\s*url\("([^"]+)"\)\s*format\("woff2"\)', body).group(1)
        span = re.search(r"unicode-range:\s*U\+([0-9A-F]+)-([0-9A-F]+)", body)
        faces.append({"family": family, "weight": weight, "url": url,
                      "range": (int(span.group(1), 16), int(span.group(2), 16)) if span else None})
    return faces


def document_fonts_installed():
    """系統字型（fontconfig）裡有沒有兩套文件字型；Windows 本機沒有 fc-list，視為沒裝。"""
    fc_list = shutil.which("fc-list")
    if not fc_list:
        return False
    families = subprocess.run([fc_list, ":", "family"], capture_output=True, text=True, check=False).stdout.splitlines()
    return SANS in families and KAI in families


def embedded_fonts(content):
    """嵌入的字型名稱（去掉子集前綴）。Type3 沒有字型名稱，記成 "Type3"：Chromium 把合成粗體的字形畫成 Type3
    （霞鶩文楷沒有粗體，個資同意書的粗體標題由瀏覽器合成，網頁與列印也是同樣合成）。"""
    names = set()
    for page in PdfReader(BytesIO(content)).pages:
        for ref in ((page.get("/Resources") or {}).get("/Font") or {}).values():
            font = ref.get_object()
            names.add("Type3" if font.get("/Subtype") == "/Type3" else str(font.get("/BaseFont")).split("+")[-1])
    return names


def pdf_text(content):
    return [page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages]


class DocumentFontFilesTests(SimpleTestCase):
    def test_document_styles_use_document_fonts_first_and_keep_fallbacks(self):
        css = DOCUMENT_CSS.read_text(encoding="utf-8")
        sans = font_stack(css, r"--doc-font-sans:")
        kai = font_stack(css, r"--doc-font-kai:")
        page = font_stack(css, r"@page \{ size: A4; margin: [^;]+; font-family:")
        self.assertEqual(sans, [f'"{SANS}"'] + SANS_FALLBACK)
        self.assertEqual(kai, [f'"{KAI}"'] + KAI_FALLBACK)
        # 頁尾（頁邊框）讀不到變數，字型清單要和 --doc-font-sans 相同，頁尾才不換字型。
        self.assertEqual(page, sans)
        # 文件樣式本身不放字型網址：存檔 HTML 內嵌這份樣式，轉檔時不連網（T-489）。
        self.assertNotRegex(css, r"@font-face\s*\{")
        self.assertNotRegex(css, r"url\((?!\"?data:)")

    def test_font_faces_cover_each_weight_with_core_last_and_files_present(self):
        faces = font_faces()
        self.assertEqual({(face["family"], face["weight"]) for face in faces}, {(SANS, 400), (SANS, 700), (KAI, 400)})
        for key in ((SANS, 400), (SANS, 700), (KAI, 400)):
            with self.subTest(face=key):
                group = [face for face in faces if (face["family"], face["weight"]) == key]
                # 核心（不設範圍）在最後：瀏覽器先找核心，核心沒有的字才下載延伸片。
                self.assertIsNone(group[-1]["range"])
                self.assertTrue(all(face["range"] for face in group[:-1]))
                spans = sorted(face["range"] for face in group[:-1])
                self.assertTrue(all(low <= high for low, high in spans))
                self.assertTrue(all(prev[1] < cur[0] for prev, cur in zip(spans, spans[1:])), "延伸片的字碼範圍不可重疊")
        for face in faces:
            self.assertTrue(face["url"].startswith("../fonts/document/"), face["url"])
            self.assertTrue((FONT_DIR / face["url"].rsplit("/", 1)[-1]).is_file(), face["url"])
        listed = {face["url"].rsplit("/", 1)[-1] for face in faces}
        self.assertEqual(listed, {path.name for path in FONT_DIR.glob("*.woff2")}, "每個 woff2 都要被 CSS 用到")

    def test_web_font_files_match_recorded_checksums(self):
        sums = dict(reversed(line.split("  ", 1)) for line in (FONT_DIR / "SHA256SUMS").read_text(encoding="utf-8").splitlines())
        self.assertEqual(set(sums), {path.name for path in FONT_DIR.glob("*.woff2")})
        for name, digest in sums.items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((FONT_DIR / name).read_bytes()).hexdigest(), digest)

    def test_sources_are_official_with_checksums_and_licenses_in_repo(self):
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["sources"]), {"noto-sans-tc", "lxgw-wenkai-tc"})
        for key, source in manifest["sources"].items():
            with self.subTest(source=key):
                self.assertRegex(source["url"], r"^https://(raw\.githubusercontent\.com/google/fonts/[0-9a-f]{40}/ofl/notosanstc/"
                                                r"|github\.com/lxgw/LxgwWenkaiTC/releases/download/v[\d.]+/)")
                self.assertRegex(source["sha256"], r"^[0-9a-f]{64}$")
                self.assertEqual(source["license"], "SIL Open Font License 1.1")
                self.assertTrue(source["license_url"].startswith("https://raw.githubusercontent.com/"))
                license_text = (ROOT / source["license_file"]).read_text(encoding="utf-8")
                self.assertIn("SIL OPEN FONT LICENSE Version 1.1", license_text)
        self.assertEqual([(font["family"], font["wght"]) for font in manifest["fonts"]], [(SANS, 400), (SANS, 700), (KAI, None)])
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", font["sha256"]) for font in manifest["fonts"]))


class DocumentFontPagesTests(TestCase):
    setUp = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order
    sign = signing.DocumentSigningTests.sign

    def test_print_and_sign_pages_link_font_faces(self):
        # T-514：未簽的列印改成 PDF；還有網頁文件的列印頁只剩 2.62.x 舊單的快照列印頁。
        order = self.make_order()
        legacy = self.make_order()
        legacy_signed_snapshot(legacy, "contract")
        self.client.force_login(self.user)
        for name, response in (
            ("列印頁", self.client.get(reverse("order_documents_print", args=[legacy.pk]),
                                    {"part": ["contract_customer", "privacy"]})),
            ("簽署頁", self.client.get(reverse("order_sign", args=[order.pk]))),
        ):
            with self.subTest(page=name):
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                self.assertIn("css/order-document-fonts.css", html)
                self.assertLess(html.index("css/order-document-fonts.css"), html.index("css/order-document.css"))

    def test_snapshot_keeps_family_names_only_and_print_frame_links_font_faces(self):
        order = self.make_order()
        self.client.force_login(self.user)
        archive = render_archive_html(order, "privacy")
        self.assertIn(SANS, archive)
        self.assertIn(KAI, archive)
        self.assertNotRegex(archive, r"@font-face\s*\{")
        self.assertNotRegex(archive, r"url\((?!\"?data:)")
        # T-514：新簽的單不再凍結快照；2.62.x 舊單的快照（背景 job 還沒跑）直接建。
        for document in ("contract", "privacy"):
            legacy_signed_snapshot(order, document)
        self.assertEqual(SignedDocumentRender.objects.filter(order=order).count(), 2)
        for render in SignedDocumentRender.objects.filter(order=order):
            with self.subTest(document=render.document), render.snapshot.open("rb") as handle:
                snapshot = handle.read().decode()
                self.assertIn(SANS, snapshot)
                self.assertNotRegex(snapshot, r"@font-face\s*\{")
        response = self.client.post(reverse("order_documents_print", args=[order.pk]), {"part": ["contract_customer", "privacy"]})
        self.assertContains(response, "signed-print-sources")
        self.assertRegex(response.content.decode(), r'data-signed-print data-fonts-href="[^"]*css/order-document-fonts\.css"')


class LinuxDocumentPdfTests(TestCase):
    """伺服器轉 PDF（Linux headless Chromium）用文件字型。CI 設 DMIS_REQUIRE_DOC_FONTS=1：沒裝字型就失敗、不跳過。"""

    setUp_flow = flow.OrderFlowTests.setUp
    make_order = flow.OrderFlowTests.make_order
    sign = signing.DocumentSigningTests.sign

    def setUp(self):
        if not document_fonts_installed():
            if os.environ.get("DMIS_REQUIRE_DOC_FONTS") == "1":
                self.fail("DMIS_REQUIRE_DOC_FONTS=1，但系統字型裡沒有 DMIS Doc Sans／DMIS Doc Kai（tools/document_fonts/build.py ttf）")
            self.skipTest("這台沒有安裝文件字型（Windows 本機或沒裝字型的環境）；CI 以 DMIS_REQUIRE_DOC_FONTS=1 必跑")
        self.setUp_flow()

    def signed_pdfs(self, **fields):
        order = self.make_order()
        if fields:
            SalesOrder.objects.filter(pk=order.pk).update(**fields)
        self.client.force_login(self.user)
        self.assertEqual(self.sign(order).status_code, 302)
        order.refresh_from_db()
        with order.signed_contract.open("rb") as handle:
            contract = handle.read()
        with order.privacy_consent.open("rb") as handle:
            privacy = handle.read()
        return order, contract, privacy

    def test_archived_pdfs_embed_only_document_fonts(self):
        _, contract, privacy = self.signed_pdfs()
        # 常用字的文件整份用文件字型，沒有退回文泉驛、DejaVu 等其他字型。
        self.assertEqual(embedded_fonts(contract), {"DMISDocSans-Regular", "DMISDocSans-Bold"})
        self.assertIn("DMISDocKai-Regular", embedded_fonts(privacy))
        self.assertTrue(embedded_fonts(privacy) <= {"DMISDocKai-Regular", "DMISDocSans-Regular", "DMISDocSans-Bold", "Type3"},
                        embedded_fonts(privacy))

    def test_rare_name_and_address_characters_fall_back_instead_of_missing(self):
        # 「硘」不在 DMIS Doc Sans 裡：照字型清單退回系統字型（Linux 是文泉驛），印得出來、抽得出來，不是方塊。
        _, contract, _ = self.signed_pdfs(owner_name="林曌堃", owner_address="測試市示範區硘磘里鯤鯓路 7 號")
        self.assertTrue(embedded_fonts(contract) - {"DMISDocSans-Regular", "DMISDocSans-Bold"}, "缺字應退回其他字型")
        flat = "".join("".join(pdf_text(contract)).split())
        self.assertIn("林曌堃", flat)
        self.assertIn("硘磘里鯤鯓路7號", flat)

    def test_extracted_text_has_no_extra_spaces(self):
        order, contract, privacy = self.signed_pdfs()
        pages = pdf_text(contract) + pdf_text(privacy)
        for index, text in enumerate(pages):
            with self.subTest(page=index + 1):
                # 2.61.1：換字型處 pypdf 會補空白，「訂單編號：」後、楷書每個空白都多一個。
                self.assertNotRegex(text, r"\S  +\S")
                self.assertFalse(set(text) & {"∕", "·"}, "「／」「・」不可抽成共用字形的其他字碼")
                self.assertFalse([char for char in text if 0x2E80 <= ord(char) <= 0x2FDF])
        for index in (0, 1):
            self.assertIn(f"車輛訂購單・訂單編號：{order.number}", pages[index])
        # 個資條文整段同一字型：去掉換行後和原文完全相同，字與字之間沒有多出的空白。
        body = "".join(pdf_text(privacy)[0].splitlines())
        for clause in PRIVACY_CLAUSES:
            with self.subTest(clause=clause[:12]):
                self.assertIn(clause, body)
