#!/usr/bin/env python3
"""DB vs 磁碟儲存 — 概念說明簡報。
Output: doc/DB_vs_Disk_Storage.pptx"""
import os
from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR

# ---------- palette ----------
C_DEEP    = RGBColor(0x1D, 0x2D, 0x3D)
C_INK     = RGBColor(0x41, 0x61, 0x80)
C_ACCENT  = RGBColor(0x59, 0x80, 0xA6)
C_TEXT    = RGBColor(0x1D, 0x1F, 0x20)
C_DIM     = RGBColor(0x5D, 0x5D, 0x60)
C_BG      = RGBColor(0xF2, 0xF2, 0xF3)
C_CARDBG  = RGBColor(0xFF, 0xFF, 0xFF)
C_BORDER  = RGBColor(0xCF, 0xCF, 0xD2)
C_OK      = RGBColor(0x2F, 0x7A, 0x4A)
C_WARN    = RGBColor(0xB3, 0x40, 0x2F)
C_YELLOW  = RGBColor(0xE8, 0xD3, 0x6B)
C_DB      = RGBColor(0x41, 0x61, 0x80)   # ink → DB
C_DISK    = RGBColor(0x2F, 0x7A, 0x4A)   # green → disk

SLIDE_W = Inches(13.333)
SLIDE_H = Inches(7.5)

pres = Presentation()
pres.slide_width = SLIDE_W
pres.slide_height = SLIDE_H
BLANK = pres.slide_layouts[6]


# ---------- primitives (identical style to previous deck) ----------

def add_rect(slide, x, y, w, h, fill=C_CARDBG, line=None):
    shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
    shp.fill.solid(); shp.fill.fore_color.rgb = fill
    if line is None:
        shp.line.fill.background()
    else:
        shp.line.color.rgb = line
        shp.line.width = Pt(0.75)
    shp.text_frame.margin_left = Inches(0.1)
    shp.text_frame.margin_right = Inches(0.1)
    shp.text_frame.margin_top = Inches(0.05)
    shp.text_frame.margin_bottom = Inches(0.05)
    return shp


def add_text(slide, x, y, w, h, text, size=14, bold=False, color=C_TEXT,
             align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, font="Microsoft JhengHei"):
    tb = slide.shapes.add_textbox(x, y, w, h)
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = 0; tf.margin_right = 0; tf.margin_top = 0; tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    lines = text.split("\n") if isinstance(text, str) else text
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        r = p.add_run()
        r.text = line
        r.font.name = font
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = color
    return tb


def add_bullet_list(slide, x, y, w, h, bullets, size=14, color=C_TEXT,
                    font="Microsoft JhengHei", spacing=6):
    tb = slide.shapes.add_textbox(x, y, w, h)
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = 0; tf.margin_right = 0; tf.margin_top = 0; tf.margin_bottom = 0
    for i, b in enumerate(bullets):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = PP_ALIGN.LEFT
        p.space_after = Pt(spacing)
        r = p.add_run()
        r.text = "• " + b if not b.startswith(("•", "▸", "→", "－", " ")) else b
        r.font.name = font
        r.font.size = Pt(size)
        r.font.color.rgb = color
    return tb


def add_header_band(slide, title, subtitle=None, page_no=None, total=None):
    band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, SLIDE_W, Inches(0.75))
    band.fill.solid(); band.fill.fore_color.rgb = C_DEEP
    band.line.fill.background()

    add_text(slide, Inches(0.5), Inches(0.15), Inches(9.5), Inches(0.5),
             title, size=22, bold=True, color=C_BG)
    if subtitle:
        add_text(slide, Inches(0.5), Inches(0.85), Inches(11), Inches(0.45),
                 subtitle, size=12, color=C_DIM)
    if page_no is not None and total is not None:
        add_text(slide, SLIDE_W - Inches(1.5), Inches(0.22), Inches(1.2), Inches(0.4),
                 f"{page_no} / {total}", size=11, color=C_BG, align=PP_ALIGN.RIGHT)


def add_footer(slide, text="TSC TOOL · DB vs 磁碟儲存"):
    add_text(slide, Inches(0.5), SLIDE_H - Inches(0.4), Inches(10), Inches(0.3),
             text, size=9, color=C_DIM)


TOTAL_PAGES = 10


# ============================================================
# Slide 1 — Cover
# ============================================================

s = pres.slides.add_slide(BLANK)
bg = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, SLIDE_W, SLIDE_H)
bg.fill.solid(); bg.fill.fore_color.rgb = C_DEEP
bg.line.fill.background()

bar = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(0.3), SLIDE_H)
bar.fill.solid(); bar.fill.fore_color.rgb = C_ACCENT
bar.line.fill.background()

add_text(s, Inches(0.9), Inches(1.2), Inches(11), Inches(0.55),
         "STORAGE 101", size=18, bold=False, color=C_ACCENT)
add_text(s, Inches(0.9), Inches(1.7), Inches(12), Inches(1.4),
         "DB vs 磁碟", size=48, bold=True, color=C_BG)
add_text(s, Inches(0.9), Inches(3.3), Inches(12), Inches(0.7),
         "兩種存資料的方式,為什麼要一起用?",
         size=20, color=RGBColor(0xB5, 0xD9, 0xFD))

add_rect(s, Inches(0.9), Inches(4.7), Inches(11.5), Inches(1.6),
         fill=RGBColor(0x2A, 0x3B, 0x4D))
add_bullet_list(s, Inches(1.1), Inches(4.85), Inches(11), Inches(1.4), [
    "DB(資料庫)= 存「資訊」— 短、可搜尋、有欄位",
    "磁碟(檔案)= 存「內容」— 大、原始、無結構",
    "兩者搭配 = 又快、又能存大檔、又好備份",
], size=14, color=C_BG, spacing=8)

add_text(s, Inches(0.9), Inches(6.6), Inches(11), Inches(0.4),
         "以 TSC TOOL 內的實際功能為例", size=11, color=C_DIM)


# ============================================================
# Slide 2 — 圖書館比喻
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "先講個比喻:圖書館", "為什麼一本書會被「拆」成兩個地方存?", 2, TOTAL_PAGES)

add_text(s, Inches(0.5), Inches(1.3), Inches(12), Inches(0.4),
         "去圖書館找書時,會經歷這樣的流程 —",
         size=14, color=C_TEXT)

# Two boxes
add_rect(s, Inches(0.5), Inches(2.0), Inches(6.0), Inches(3.0), line=C_BORDER)
add_text(s, Inches(0.7), Inches(2.15), Inches(5.6), Inches(0.4),
         "📇 索引卡片(= DB)", size=15, bold=True, color=C_DB)
add_bullet_list(s, Inches(0.7), Inches(2.6), Inches(5.6), Inches(2.4), [
    "書名、作者、ISBN、出版年",
    "書在幾樓幾號書架",
    "是否已被借走 / 何時歸還",
    "小小一張卡片,但可以「按條件查」",
    "→ 找『2024 年後的科幻小說』10 秒搞定",
], size=12)

add_rect(s, Inches(6.8), Inches(2.0), Inches(6.0), Inches(3.0), line=C_BORDER)
add_text(s, Inches(7.0), Inches(2.15), Inches(5.6), Inches(0.4),
         "📚 書架上的實體書(= 磁碟)", size=15, bold=True, color=C_DISK)
add_bullet_list(s, Inches(7.0), Inches(2.6), Inches(5.6), Inches(2.4), [
    "書的實際內容 — 幾百頁的紙",
    "很大、很重、內容豐富",
    "拿到書才能真的看內容",
    "但你不可能為了找書名而翻遍每本書",
    "→ 需要靠索引卡片指引",
], size=12)

# Insight
add_rect(s, Inches(0.5), Inches(5.4), Inches(12.3), Inches(1.7),
         fill=RGBColor(0xE9, 0xF0, 0xF8), line=C_ACCENT)
add_text(s, Inches(0.7), Inches(5.55), Inches(12), Inches(0.4),
         "💡 為什麼要分兩邊?", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(0.7), Inches(5.95), Inches(12), Inches(1.1), [
    "如果沒有索引卡片,找一本書要翻完整個圖書館 → 太慢",
    "如果只有索引卡片沒有書,你只能看到書名,看不到內容 → 沒用",
    "兩個一起用:先靠索引「快速定位」,再去書架「拿實體內容」",
], size=12)

add_footer(s)


# ============================================================
# Slide 3 — DB 是什麼
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "DB(資料庫)是什麼", "把資料當成 Excel 表格,但更聰明", 3, TOTAL_PAGES)

# Left: what it is
add_rect(s, Inches(0.5), Inches(1.4), Inches(6.0), Inches(2.6), line=C_DB)
add_text(s, Inches(0.7), Inches(1.55), Inches(5.6), Inches(0.4),
         "DB 是專門存「有結構」的資料", size=14, bold=True, color=C_DB)
add_bullet_list(s, Inches(0.7), Inches(1.95), Inches(5.6), Inches(2.0), [
    "像 Excel 一樣有欄位(id、name、created_at…)",
    "但快 100 倍 — 千萬筆資料能秒查",
    "多人同時讀寫不會打架",
    "我們用的是 MariaDB(免費、業界標準)",
], size=12)

# Right: what looks like
add_rect(s, Inches(6.8), Inches(1.4), Inches(6.0), Inches(2.6),
         fill=RGBColor(0xFA, 0xFA, 0xFA), line=C_BORDER)
add_text(s, Inches(7.0), Inches(1.55), Inches(5.6), Inches(0.4),
         "看起來像這樣", size=13, color=C_DIM)

# Fake table
table_data = [
    ("id",  "vehicle_id", "size", "fetched_at"),
    ("1",   "BB201",      "487KB", "09-29 15:02"),
    ("2",   "CR101",      "379KB", "09-29 15:02"),
    ("3",   "CS101",      "835KB", "09-29 15:03"),
]
th_h = Inches(0.35)
row_h = Inches(0.32)
col_w = [Inches(0.6), Inches(2.0), Inches(1.2), Inches(1.8)]
tx = Inches(7.0)
ty = Inches(2.0)
# header
cx = tx
for i, hdr in enumerate(table_data[0]):
    add_rect(s, cx, ty, col_w[i], th_h, fill=C_DEEP)
    add_text(s, cx, ty + Inches(0.05), col_w[i], th_h, hdr,
             size=10, bold=True, color=C_BG, align=PP_ALIGN.CENTER, font="Consolas")
    cx += col_w[i]
# rows
for r, row in enumerate(table_data[1:]):
    cx = tx
    yy = ty + th_h + row_h * r
    row_fill = RGBColor(0xFF, 0xFF, 0xFF) if r % 2 == 0 else RGBColor(0xF5, 0xF5, 0xF7)
    for i, val in enumerate(row):
        add_rect(s, cx, yy, col_w[i], row_h, fill=row_fill, line=C_BORDER)
        add_text(s, cx, yy + Inches(0.05), col_w[i], row_h, val,
                 size=10, color=C_TEXT, align=PP_ALIGN.CENTER, font="Consolas")
        cx += col_w[i]

# Bottom: what you can do
add_rect(s, Inches(0.5), Inches(4.4), Inches(12.3), Inches(2.7),
         fill=RGBColor(0xE9, 0xF0, 0xF8), line=C_ACCENT)
add_text(s, Inches(0.7), Inches(4.55), Inches(12), Inches(0.4),
         "DB 擅長做這些事", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(0.7), Inches(4.95), Inches(12), Inches(2.0), [
    "查詢:『找出 BB201 昨天以後的所有快照』→ 一句 SQL,毫秒回應",
    "排序:『所有快照依大小排序』→ SQL 內建 ORDER BY",
    "統計:『每台 AMR 抓過幾次?』→ SELECT vehicle_id, COUNT(*) GROUP BY vehicle_id",
    "關聯:『這個快照對應哪個 project?』→ 兩張表 JOIN 一下就出來",
], size=12)

add_footer(s)


# ============================================================
# Slide 4 — 磁碟是什麼
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "磁碟(檔案系統)是什麼", "就是你電腦裡的資料夾 + 檔案", 4, TOTAL_PAGES)

# Left: what it is
add_rect(s, Inches(0.5), Inches(1.4), Inches(6.0), Inches(2.6), line=C_DISK)
add_text(s, Inches(0.7), Inches(1.55), Inches(5.6), Inches(0.4),
         "磁碟就是「一坨 bytes」的存放地", size=14, bold=True, color=C_DISK)
add_bullet_list(s, Inches(0.7), Inches(1.95), Inches(5.6), Inches(2.0), [
    "跟你 Windows / Mac 的資料夾一樣",
    "檔案可以是任何格式:txt / json / png / mp4 / zip",
    "沒有欄位概念,系統只看到 bytes",
    "檔案再大都行(幾 GB 也 OK)",
], size=12)

# Right: what looks like
add_rect(s, Inches(6.8), Inches(1.4), Inches(6.0), Inches(2.6),
         fill=RGBColor(0xFA, 0xFA, 0xFA), line=C_BORDER)
add_text(s, Inches(7.0), Inches(1.55), Inches(5.6), Inches(0.4),
         "看起來像這樣", size=13, color=C_DIM)
add_bullet_list(s, Inches(7.0), Inches(1.95), Inches(5.6), Inches(2.0), [
    "routemaps/",
    "  ├── 1.json    (487 KB)",
    "  ├── 2.json    (379 KB)",
    "  ├── 3.json    (835 KB)",
    "  └── 4.json    (770 KB)",
], size=11, color=C_TEXT, font="Consolas")

# Bottom: pros/cons
add_rect(s, Inches(0.5), Inches(4.4), Inches(12.3), Inches(2.7),
         fill=RGBColor(0xE3, 0xF1, 0xE7), line=C_DISK)
add_text(s, Inches(0.7), Inches(4.55), Inches(12), Inches(0.4),
         "磁碟適合做這些事", size=14, bold=True, color=C_DISK)
add_bullet_list(s, Inches(0.7), Inches(4.95), Inches(12), Inches(2.0), [
    "存單個大檔:JSON / 圖片 / 影片 / PDF / zip 這種",
    "檔案原封不動:bytes-for-bytes 一致,方便驗算 hash / 給下游程式吃",
    "不用學 SQL:cp / mv / rm 就搞定,任何工程師都會",
    "缺點:『找出所有超過 500KB 的檔』→ 得寫程式掃整個資料夾",
], size=12)

add_footer(s)


# ============================================================
# Slide 5 — 兩者比一比
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "兩者比一比", "同一件事,兩種做法各有優缺", 5, TOTAL_PAGES)

rows = [
    ("特性",           "DB",                            "磁碟"),
    ("存什麼",         "短、有欄位的資訊(metadata)", "整個檔案(內容)"),
    ("典型例子",       "使用者、訂單、快照的資訊",     "JPG、PDF、log、影片"),
    ("查詢速度",       "極快(有索引,毫秒級)",         "慢(要一個一個開)"),
    ("能不能搜尋",     "SQL 隨你查",                   "只能用 find/grep 硬掃"),
    ("能不能排序統計", "SELECT ... ORDER BY / COUNT",  "要寫程式一個個算"),
    ("適合檔案大小",   "幾 KB~MB 沒問題",              "GB / TB 都可以"),
    ("備份方式",       "mysqldump 一個檔",             "rsync 增量備份"),
    ("多人同時寫",     "有交易/鎖機制,安全",           "要自己處理,容易衝突"),
]

th_h = Inches(0.45)
row_h = Inches(0.48)
col_w = [Inches(3.0), Inches(4.6), Inches(4.7)]
tx = Inches(0.5)
ty = Inches(1.5)
# header
cx = tx
for i, hdr in enumerate(rows[0]):
    fill = C_DEEP if i == 0 else (C_DB if i == 1 else C_DISK)
    add_rect(s, cx, ty, col_w[i], th_h, fill=fill)
    add_text(s, cx, ty + Inches(0.08), col_w[i], th_h, hdr,
             size=13, bold=True, color=C_BG, align=PP_ALIGN.CENTER)
    cx += col_w[i]
# rows
for r, row in enumerate(rows[1:]):
    cx = tx
    yy = ty + th_h + row_h * r
    row_fill = RGBColor(0xFF, 0xFF, 0xFF) if r % 2 == 0 else RGBColor(0xF5, 0xF5, 0xF7)
    for i, val in enumerate(row):
        add_rect(s, cx, yy, col_w[i], row_h, fill=row_fill, line=C_BORDER)
        add_text(s, cx, yy + Inches(0.12), col_w[i], row_h, val,
                 size=11.5, color=C_TEXT, align=PP_ALIGN.CENTER)
        cx += col_w[i]

add_footer(s)


# ============================================================
# Slide 6 — 用 routemap 舉例
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "用 AMR RouteMap 當例子", "為什麼一份 routemap.json 要分兩邊存?", 6, TOTAL_PAGES)

# scenario 1: only DB
add_rect(s, Inches(0.5), Inches(1.4), Inches(4.15), Inches(4.2),
         fill=RGBColor(0xFD, 0xEA, 0xE7), line=C_WARN)
add_text(s, Inches(0.7), Inches(1.55), Inches(3.8), Inches(0.4),
         "❌ 只放 DB", size=14, bold=True, color=C_WARN)
add_bullet_list(s, Inches(0.7), Inches(1.95), Inches(3.8), Inches(3.5), [
    "整份 500KB 塞 DB 一個 BLOB 欄位",
    "問題 1:每次讀都要拉整份出來,慢",
    "問題 2:想搜『含 charger 的 station』→ 要拉全部進記憶體 parse",
    "問題 3:DB 備份會很肥",
    "問題 4:不方便給其他工具使用",
], size=11)

# scenario 2: only disk
add_rect(s, Inches(4.85), Inches(1.4), Inches(4.15), Inches(4.2),
         fill=RGBColor(0xFD, 0xEA, 0xE7), line=C_WARN)
add_text(s, Inches(5.05), Inches(1.55), Inches(3.8), Inches(0.4),
         "❌ 只放磁碟", size=14, bold=True, color=C_WARN)
add_bullet_list(s, Inches(5.05), Inches(1.95), Inches(3.8), Inches(3.5), [
    "500 個 JSON 檔散在 routemaps/ 資料夾",
    "問題 1:『BB201 昨天的』→ 要掃檔名解析",
    "問題 2:『每台抓過幾次』→ 要 ls + 統計",
    "問題 3:排序、篩選都要寫程式",
    "問題 4:無 orphan 偵測、無時間戳",
], size=11)

# scenario 3: both
add_rect(s, Inches(9.2), Inches(1.4), Inches(3.6), Inches(4.2),
         fill=RGBColor(0xE3, 0xF1, 0xE7), line=C_OK)
add_text(s, Inches(9.4), Inches(1.55), Inches(3.4), Inches(0.4),
         "✔ 兩邊都用", size=14, bold=True, color=C_OK)
add_bullet_list(s, Inches(9.4), Inches(1.95), Inches(3.4), Inches(3.5), [
    "DB 存快照 metadata",
    "磁碟存 JSON 內容",
    "查詢用 DB(毫秒回)",
    "看內容才拉檔案",
    "備份、統計都輕鬆",
    "業界標準做法",
], size=11)

# Bottom rule of thumb
add_rect(s, Inches(0.5), Inches(5.9), Inches(12.3), Inches(1.2),
         fill=C_DEEP)
add_text(s, Inches(0.7), Inches(6.0), Inches(12), Inches(0.4),
         "💡 大原則", size=14, bold=True, color=C_YELLOW)
add_text(s, Inches(0.7), Inches(6.4), Inches(12), Inches(0.7),
         "凡是「你會想按條件查」的資訊 → 進 DB;   凡是「大坨原始內容」→ 進磁碟。\n"
         "DB 存 pointer(指向磁碟檔的 id + metadata),磁碟存實體 payload。",
         size=12, color=C_BG)

add_footer(s)


# ============================================================
# Slide 7 — TSC TOOL 全站對照
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "TSC TOOL 各功能的存法", "看看你這套工具內每個功能怎麼分工", 7, TOTAL_PAGES)

# Table
rows = [
    ("功能",              "DB 記什麼",                              "磁碟存什麼"),
    ("/projects 專案快照", "廠、label、檔數、大小、上傳時間",         "projects/<id>/*.json + *.csv + *.png"),
    ("/routemaps AMR",    "vehicle_id、IP、大小、撈取時間",           "routemaps/<id>.json"),
    ("/logs 共享 log",     "(沒用 DB,cookie 追 session)",           "/tmp/tsc_tool_sessions/<sid>/site 或 local/"),
    ("/vehicle spec",      "版本、每個 message 的欄位定義",           "(無 — 全在 DB,因為都是結構化)"),
    ("settings 表",        "exclude_devices 等 KV 設定",              "(無)"),
    ("派令流量 DB (opt)",  "dispatch_events 逐筆事件",                "log 原始檔存 log/(要保存原始才留)"),
]

th_h = Inches(0.5)
row_h = Inches(0.52)
col_w = [Inches(3.5), Inches(4.5), Inches(4.3)]
tx = Inches(0.5)
ty = Inches(1.4)
# header
cx = tx
for i, hdr in enumerate(rows[0]):
    fill = C_DEEP if i == 0 else (C_DB if i == 1 else C_DISK)
    add_rect(s, cx, ty, col_w[i], th_h, fill=fill)
    add_text(s, cx, ty + Inches(0.1), col_w[i], th_h, hdr,
             size=13, bold=True, color=C_BG, align=PP_ALIGN.CENTER)
    cx += col_w[i]
# rows
for r, row in enumerate(rows[1:]):
    cx = tx
    yy = ty + th_h + row_h * r
    row_fill = RGBColor(0xFF, 0xFF, 0xFF) if r % 2 == 0 else RGBColor(0xF5, 0xF5, 0xF7)
    for i, val in enumerate(row):
        add_rect(s, cx, yy, col_w[i], row_h, fill=row_fill, line=C_BORDER)
        add_text(s, cx, yy + Inches(0.13), col_w[i], row_h, val,
                 size=10.5, color=C_TEXT, align=PP_ALIGN.CENTER,
                 font="Consolas" if i > 0 else "Microsoft JhengHei")
        cx += col_w[i]

# Note
add_text(s, Inches(0.5), Inches(5.4), Inches(12.3), Inches(0.4),
         "看得出來規律 — 大檔案永遠在磁碟,查詢用的資訊都在 DB", size=11, color=C_DIM)

add_footer(s)


# ============================================================
# Slide 8 — 只用一邊的情境
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "什麼時候只用一邊?", "不是所有功能都需要兩邊", 8, TOTAL_PAGES)

# Only DB
add_rect(s, Inches(0.5), Inches(1.4), Inches(6.0), Inches(2.7), line=C_DB)
add_text(s, Inches(0.7), Inches(1.55), Inches(5.6), Inches(0.4),
         "只用 DB 的情況", size=14, bold=True, color=C_DB)
add_bullet_list(s, Inches(0.7), Inches(1.95), Inches(5.6), Inches(2.1), [
    "資料都是「欄位型」— 每筆都是幾個短字串或數字",
    "整份資料不會超過幾 MB",
    "例子:spec_messages(版本、msg id、byte 欄位定義)",
    "例子:settings(key/value 設定)",
    "例子:vehicles.csv 拆解後的 17 台車資料",
], size=11.5)

# Only Disk
add_rect(s, Inches(6.8), Inches(1.4), Inches(6.0), Inches(2.7), line=C_DISK)
add_text(s, Inches(7.0), Inches(1.55), Inches(5.6), Inches(0.4),
         "只用磁碟的情況", size=14, bold=True, color=C_DISK)
add_bullet_list(s, Inches(7.0), Inches(1.95), Inches(5.6), Inches(2.1), [
    "純檔案暫存,不需要按條件搜尋",
    "有其他機制(cookie / session id / 檔名規則)可以定位",
    "例子:/logs shared session — cookie 就是索引",
    "例子:原始 log 檔在 log/ — 檔名就是索引",
    "例子:project/ 現行版本 — 只有一份不用查",
], size=11.5)

# Both
add_rect(s, Inches(0.5), Inches(4.3), Inches(12.3), Inches(2.7),
         fill=RGBColor(0xE9, 0xF0, 0xF8), line=C_ACCENT)
add_text(s, Inches(0.7), Inches(4.45), Inches(12), Inches(0.4),
         "兩邊都用的情況(最常見)", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(0.7), Inches(4.85), Inches(12), Inches(2.1), [
    "檔案本身很大(幾百 KB ~ 幾 GB),而且要能按條件快查",
    "有多筆快照/版本,要能列表、篩選、排序",
    "例子:/projects 專案快照 — 每個 project 是一堆檔,要按「廠 + 日期」查",
    "例子:/routemaps AMR 備份 — 每個 JSON 500KB+,要按「vehicle_id + 時間」查",
    "→ DB 存 metadata + 檔案的 id,磁碟用該 id 當檔名存 payload",
], size=12)

add_footer(s)


# ============================================================
# Slide 9 — 分開的好處
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "為什麼分開比較好", "「關注點分離」— 業界標準的架構原則", 9, TOTAL_PAGES)

benefits = [
    ("效能不互相拖累",
     "DB 只存短的 metadata,即使有百萬 row 也能秒查。\n檔案讀寫走另一條路,不占 DB 資源。",
     C_OK),
    ("備份策略靈活",
     "DB 用 mysqldump 幾秒鐘備份完,含所有 metadata。\n磁碟檔案用 rsync 增量備份,只傳新的 / 改的。",
     C_OK),
    ("換工具容易",
     "以後要換 DB 引擎 (MariaDB → PostgreSQL)?磁碟檔案完全不動。\n以後要把檔案搬雲端 (S3)?DB metadata 不動,只改讀取路徑。",
     C_OK),
    ("壞掉時能互相提示",
     "磁碟檔案不小心被刪 → DB 還有 row,自動偵測成 orphan 提醒(/routemaps 已有)。\nDB 壞了 → 磁碟原始檔還在,可從檔名重建。",
     C_OK),
]

for i, (title, desc, color) in enumerate(benefits):
    r = i // 2; c = i % 2
    x = Inches(0.5 + c * 6.3)
    y = Inches(1.4 + r * 2.75)
    add_rect(s, x, y, Inches(6.0), Inches(2.5),
             fill=RGBColor(0xE3, 0xF1, 0xE7), line=color)
    add_text(s, x + Inches(0.2), y + Inches(0.15), Inches(5.6), Inches(0.4),
             "✔ " + title, size=14, bold=True, color=color)
    add_text(s, x + Inches(0.2), y + Inches(0.6), Inches(5.6), Inches(1.8),
             desc, size=12, color=C_TEXT)

add_footer(s)


# ============================================================
# Slide 10 — 總結
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "總結", "三句話帶走", 10, TOTAL_PAGES)

# Big text takeaways
add_rect(s, Inches(0.5), Inches(1.5), Inches(12.3), Inches(1.6),
         fill=C_DB)
add_text(s, Inches(0.8), Inches(1.7), Inches(11.7), Inches(0.5),
         "① DB", size=16, bold=True, color=C_YELLOW)
add_text(s, Inches(0.8), Inches(2.15), Inches(11.7), Inches(0.9),
         "存「資訊」— 短、有欄位、能搜尋。想像成一張張索引卡片。",
         size=18, color=C_BG)

add_rect(s, Inches(0.5), Inches(3.2), Inches(12.3), Inches(1.6),
         fill=C_DISK)
add_text(s, Inches(0.8), Inches(3.4), Inches(11.7), Inches(0.5),
         "② 磁碟", size=16, bold=True, color=C_YELLOW)
add_text(s, Inches(0.8), Inches(3.85), Inches(11.7), Inches(0.9),
         "存「內容」— 大坨原始資料,原封不動。想像成書架上的實體書。",
         size=18, color=C_BG)

add_rect(s, Inches(0.5), Inches(4.9), Inches(12.3), Inches(1.6),
         fill=C_DEEP)
add_text(s, Inches(0.8), Inches(5.1), Inches(11.7), Inches(0.5),
         "③ 一起用", size=16, bold=True, color=C_YELLOW)
add_text(s, Inches(0.8), Inches(5.55), Inches(11.7), Inches(0.9),
         "DB 存指向磁碟檔的 id + metadata;磁碟用該 id 當檔名存實際內容。",
         size=18, color=C_BG)

# Tagline
add_text(s, Inches(0.5), Inches(6.7), Inches(12.3), Inches(0.4),
         "「按條件快查」用 DB · 「大坨原始內容」用磁碟 · 兩者搭配就是最經典的做法",
         size=13, bold=True, color=C_INK, align=PP_ALIGN.CENTER)

add_footer(s)


# ---------- save ----------
out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "doc")
os.makedirs(out_dir, exist_ok=True)
out_path = os.path.join(out_dir, "DB_vs_Disk_Storage.pptx")
pres.save(out_path)
print(f"[OK] wrote {out_path}")
print(f"     slides: {len(pres.slides)}")
print(f"     size:   {os.path.getsize(out_path):,} bytes")
