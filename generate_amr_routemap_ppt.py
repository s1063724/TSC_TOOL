#!/usr/bin/env python3
"""Generate a management-facing PowerPoint deck explaining the AMR routemap
remote-fetch feature. Output: doc/AMR_RouteMap_Remote_Fetch.pptx"""
import os
from pptx import Presentation
from pptx.util import Inches, Pt, Emu
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR

# ---------- palette (matches TSC TOOL light industrial theme) ----------
C_DEEP    = RGBColor(0x1D, 0x2D, 0x3D)   # dark navy
C_INK     = RGBColor(0x41, 0x61, 0x80)   # accent ink
C_ACCENT  = RGBColor(0x59, 0x80, 0xA6)   # accent
C_TEXT    = RGBColor(0x1D, 0x1F, 0x20)
C_DIM     = RGBColor(0x5D, 0x5D, 0x60)
C_BG      = RGBColor(0xF2, 0xF2, 0xF3)
C_CARDBG  = RGBColor(0xFF, 0xFF, 0xFF)
C_BORDER  = RGBColor(0xCF, 0xCF, 0xD2)
C_OK      = RGBColor(0x2F, 0x7A, 0x4A)
C_WARN    = RGBColor(0xB3, 0x40, 0x2F)
C_YELLOW  = RGBColor(0xE8, 0xD3, 0x6B)

SLIDE_W = Inches(13.333)     # 16:9
SLIDE_H = Inches(7.5)

pres = Presentation()
pres.slide_width = SLIDE_W
pres.slide_height = SLIDE_H

BLANK = pres.slide_layouts[6]


# ---------- primitives ----------

def add_rect(slide, x, y, w, h, fill=C_CARDBG, line=None, shadow=False):
    shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
    shp.fill.solid(); shp.fill.fore_color.rgb = fill
    if line is None:
        shp.line.fill.background()
    else:
        shp.line.color.rgb = line
        shp.line.width = Pt(0.75)
    if not shadow:
        # kill default shadow
        sp = shp.shadow
        try:
            sp.inherit = False
        except Exception:
            pass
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
                    font="Microsoft JhengHei"):
    tb = slide.shapes.add_textbox(x, y, w, h)
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = 0; tf.margin_right = 0; tf.margin_top = 0; tf.margin_bottom = 0
    for i, b in enumerate(bullets):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = PP_ALIGN.LEFT
        p.space_after = Pt(6)
        r = p.add_run()
        r.text = "• " + b if not b.startswith(("•", "▸", "→", "－")) else b
        r.font.name = font
        r.font.size = Pt(size)
        r.font.color.rgb = color
    return tb


def add_header_band(slide, title, subtitle=None, page_no=None, total=None):
    # top color band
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


def add_footer(slide, text="TSC TOOL · AMR RouteMap 遠端備份工具"):
    add_text(slide, Inches(0.5), SLIDE_H - Inches(0.4), Inches(10), Inches(0.3),
             text, size=9, color=C_DIM)


TOTAL_PAGES = 10


# ============================================================
# Slide 1 — Cover
# ============================================================

s = pres.slides.add_slide(BLANK)
# full-bleed background
bg = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, SLIDE_W, SLIDE_H)
bg.fill.solid(); bg.fill.fore_color.rgb = C_DEEP
bg.line.fill.background()

# left accent bar
bar = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(0.3), SLIDE_H)
bar.fill.solid(); bar.fill.fore_color.rgb = C_ACCENT
bar.line.fill.background()

add_text(s, Inches(0.9), Inches(1.2), Inches(11), Inches(0.55),
         "TSC TOOL", size=18, bold=False, color=C_ACCENT)
add_text(s, Inches(0.9), Inches(1.7), Inches(12), Inches(1.4),
         "AMR RouteMap 遠端備份工具", size=42, bold=True, color=C_BG)
add_text(s, Inches(0.9), Inches(3.3), Inches(12), Inches(0.6),
         "一鍵批次備份 17 台 AMR 的路徑檔,不用一台台 SSH 進去",
         size=18, color=RGBColor(0xB5, 0xD9, 0xFD))

add_rect(s, Inches(0.9), Inches(4.6), Inches(11.5), Inches(1.6),
         fill=RGBColor(0x2A, 0x3B, 0x4D), line=None)
add_bullet_list(s, Inches(1.1), Inches(4.75), Inches(11), Inches(1.4), [
    "問題:每次要備份 routemap.json 都要人工 SSH 每台 AMR,17 台約需 50 分鐘",
    "解法:網頁一鍵批次撈,17 台自動化 ≈ 1 分鐘,並自動存 DB + 記錄下載時間",
    "價值:節省 IT 人力、備份紀錄可追蹤、隨時比對哪台的 routemap 版本不同",
], size=13, color=C_BG)

add_text(s, Inches(0.9), Inches(6.6), Inches(11), Inches(0.4),
         "說明對象:主管   ·   簡報日期:2026-09-29", size=11, color=C_DIM)


# ============================================================
# Slide 2 — What is routemap.json
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "什麼是 routemap.json?", "AMR 車上最重要的一份設定檔", 2, TOTAL_PAGES)

add_text(s, Inches(0.5), Inches(1.3), Inches(12), Inches(0.5),
         "每台 AMR 車上都有一份 routemap.json — 定義它認得的所有站點與路徑",
         size=15, color=C_TEXT)

# Left card: 存放位置
add_rect(s, Inches(0.5), Inches(2.0), Inches(6.0), Inches(2.4), line=C_BORDER)
add_text(s, Inches(0.7), Inches(2.15), Inches(5.6), Inches(0.4),
         "存放位置", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(0.7), Inches(2.55), Inches(5.6), Inches(1.8), [
    "位於 AMR 車上,路徑固定為:\n     /home/gyro/car_info/json/routemap.json",
    "每台 AMR 都是自己一份 (17 台 = 17 份)",
    "檔案大小 300 KB ~ 1 MB 不等",
    "格式為 JSON,人類可讀但欄位很多",
], size=12)

# Right card: 內容組成
add_rect(s, Inches(6.8), Inches(2.0), Inches(6.0), Inches(2.4), line=C_BORDER)
add_text(s, Inches(7.0), Inches(2.15), Inches(5.6), Inches(0.4),
         "內容組成", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(7.0), Inches(2.55), Inches(5.6), Inches(1.8), [
    "station_list:所有可辨識站點 (500~700 個)",
    "main_route / moveappend_route:主路線",
    "charge_pose:充電站姿態",
    "apriltag_position:AprilTag 定位點",
    "每個 station 有 (x, y, w) 座標 + type + 屬性",
], size=12)

# Bottom warning
add_rect(s, Inches(0.5), Inches(4.7), Inches(12.3), Inches(1.8),
         fill=RGBColor(0xFD, 0xF3, 0xE2), line=C_YELLOW)
add_text(s, Inches(0.7), Inches(4.85), Inches(12), Inches(0.4),
         "為什麼要定期備份?", size=14, bold=True, color=C_WARN)
add_bullet_list(s, Inches(0.7), Inches(5.25), Inches(12), Inches(1.2), [
    "現場人員可能手動改車上檔案,改壞了要回滾就沒東西可回",
    "不同 AMR 的 routemap 應該一致 (或有計劃性差異),沒備份就無法比對",
    "版控:出事時能對照『哪天改了什麼、誰改的』",
], size=12)

add_footer(s)


# ============================================================
# Slide 3 — Before / After
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "以前 vs 現在", "為什麼需要這個工具", 3, TOTAL_PAGES)

# Before column
add_rect(s, Inches(0.5), Inches(1.4), Inches(6.0), Inches(5.4),
         fill=RGBColor(0xFD, 0xEA, 0xE7), line=C_WARN)
add_text(s, Inches(0.7), Inches(1.55), Inches(5.6), Inches(0.4),
         "以前:手動 SSH", size=16, bold=True, color=C_WARN)

steps_before = [
    "1. 開 terminal,ssh gyro@10.19.39.42",
    "2. 輸入密碼 asdf",
    "3. cd ~/car_info/json/",
    "4. cat routemap.json 或 scp 回本機",
    "5. 手動存到某個資料夾,標日期",
    "6. 換下一台 IP → 重複 1~5",
    "7. 17 台跑完 ≈ 50 分鐘",
]
add_bullet_list(s, Inches(0.7), Inches(2.05), Inches(5.5), Inches(3.0), steps_before, size=12)

add_rect(s, Inches(0.7), Inches(5.4), Inches(5.6), Inches(1.2),
         fill=RGBColor(0xF9, 0xDA, 0xD3), line=None)
add_text(s, Inches(0.85), Inches(5.5), Inches(5.4), Inches(0.4),
         "痛點", size=13, bold=True, color=C_WARN)
add_bullet_list(s, Inches(0.85), Inches(5.85), Inches(5.4), Inches(0.7), [
    "耗時、易漏、無紀錄、無法批次",
], size=11)

# After column
add_rect(s, Inches(6.8), Inches(1.4), Inches(6.0), Inches(5.4),
         fill=RGBColor(0xE3, 0xF1, 0xE7), line=C_OK)
add_text(s, Inches(7.0), Inches(1.55), Inches(5.6), Inches(0.4),
         "現在:網頁一鍵批次", size=16, bold=True, color=C_OK)

steps_after = [
    "1. 開瀏覽器進 /routemaps",
    "2. 頁面自動顯示 17 台 AMR",
    "3. 全選 → 按「批次撈取 routemap」",
    "4. 系統平行連進每台 AMR",
    "5. 抓到後自動存 DB + 磁碟",
    "6. 顯示每台成功/失敗 + 耗時",
    "7. 17 台跑完 ≈ 1 分鐘",
]
add_bullet_list(s, Inches(7.0), Inches(2.05), Inches(5.5), Inches(3.0), steps_after, size=12)

add_rect(s, Inches(7.0), Inches(5.4), Inches(5.6), Inches(1.2),
         fill=RGBColor(0xD3, 0xE9, 0xDB), line=None)
add_text(s, Inches(7.15), Inches(5.5), Inches(5.4), Inches(0.4),
         "效益", size=13, bold=True, color=C_OK)
add_bullet_list(s, Inches(7.15), Inches(5.85), Inches(5.4), Inches(0.7), [
    "50× 加速、有版本歷史、能回滾、能比對",
], size=11)

add_footer(s)


# ============================================================
# Slide 4 — Architecture flow
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "運作流程", "從瀏覽器一個按鈕到 AMR 車上檔案的完整路徑", 4, TOTAL_PAGES)

# Actor boxes: browser → TSC TOOL server → AMR
def actor_box(slide, x, y, w, h, title, sub, color=C_INK):
    rect = add_rect(slide, x, y, w, h, fill=C_CARDBG, line=color)
    add_text(slide, x, y + Inches(0.15), w, Inches(0.35),
             title, size=15, bold=True, color=color, align=PP_ALIGN.CENTER)
    add_text(slide, x, y + Inches(0.55), w, Inches(1.0),
             sub, size=11, color=C_DIM, align=PP_ALIGN.CENTER)

actor_box(s, Inches(0.4),  Inches(1.6), Inches(3.4), Inches(1.6),
          "① 你的瀏覽器", "192.168.56.20:9000/routemaps\n按下「撈取」")
actor_box(s, Inches(4.9), Inches(1.6), Inches(3.5), Inches(1.6),
          "② TSC TOOL Server", "Flask 後端\n代表你去連 AMR",
          color=C_ACCENT)
actor_box(s, Inches(9.5),  Inches(1.6), Inches(3.4), Inches(1.6),
          "③ AMR (17 台)", "gyro@10.19.x.x\nroutemap.json 存在車上",
          color=C_OK)

# arrows
def arrow(slide, x, y, w, h, label):
    a = slide.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, x, y, w, h)
    a.fill.solid(); a.fill.fore_color.rgb = C_DEEP
    a.line.fill.background()
    add_text(slide, x, y - Inches(0.35), w, Inches(0.3),
             label, size=10, bold=True, color=C_DEEP, align=PP_ALIGN.CENTER)

arrow(s, Inches(3.85), Inches(2.15), Inches(1.0), Inches(0.5), "HTTP POST")
arrow(s, Inches(8.45), Inches(2.15), Inches(1.0), Inches(0.5), "SSH + SFTP")

# Below: steps
add_rect(s, Inches(0.5), Inches(3.6), Inches(12.3), Inches(3.6), line=C_BORDER)
add_text(s, Inches(0.7), Inches(3.7), Inches(12), Inches(0.4),
         "逐步發生什麼事", size=14, bold=True, color=C_INK)

steps = [
    "1. 瀏覽器 POST 一個 JSON 到後端:{targets: [{vehicle_id, ip}, ...]}",
    "2. 後端逐台建立 SSH 連線 (paramiko 函式庫),使用 config.ini 內的帳密 (gyro/asdf)",
    "3. SSH 認證成功後開啟 SFTP session (SSH 內建的檔案傳輸協定,類似 scp)",
    "4. SFTP 讀 /home/gyro/car_info/json/routemap.json 內容進 Server 記憶體",
    "5. Server 寫一筆 DB 紀錄 (vehicle_id, ip, size, fetched_at) → 拿到自增 id",
    "6. Server 把 JSON 內容存到 routemaps/<id>.json (磁碟)",
    "7. 回傳給瀏覽器 {ok:true, snap_id:N, size:XXX, elapsed_ms:YYY}",
    "8. 瀏覽器即時把成功/失敗訊息顯示在每台 card 上",
]
add_bullet_list(s, Inches(0.7), Inches(4.1), Inches(12), Inches(3.1), steps, size=12)

add_footer(s)


# ============================================================
# Slide 5 — SSH / SFTP explanation for managers
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "為什麼用 SSH?", "SSH / SFTP — 業界標準的遠端存取方式", 5, TOTAL_PAGES)

add_rect(s, Inches(0.5), Inches(1.4), Inches(6.0), Inches(2.6), line=C_BORDER)
add_text(s, Inches(0.7), Inches(1.55), Inches(5.6), Inches(0.4),
         "SSH 是什麼?", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(0.7), Inches(1.95), Inches(5.6), Inches(2.0), [
    "Secure SHell — 加密的遠端登入通道",
    "所有 Linux 伺服器內建,AMR 車機也有",
    "類似「安全版的 telnet + 檔案傳輸」",
    "業界標準,銀行、雲端、工控都用",
], size=12)

add_rect(s, Inches(6.8), Inches(1.4), Inches(6.0), Inches(2.6), line=C_BORDER)
add_text(s, Inches(7.0), Inches(1.55), Inches(5.6), Inches(0.4),
         "SFTP 是什麼?", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(7.0), Inches(1.95), Inches(5.6), Inches(2.0), [
    "SSH File Transfer Protocol",
    "在 SSH 連線內傳檔,不用另開端口",
    "類似 scp,但可以 read/list/write 檔案",
    "我們用它從 AMR「讀取」routemap.json",
], size=12)

add_rect(s, Inches(0.5), Inches(4.2), Inches(12.3), Inches(2.9),
         fill=RGBColor(0xE9, 0xF0, 0xF8), line=C_ACCENT)
add_text(s, Inches(0.7), Inches(4.35), Inches(12), Inches(0.4),
         "為什麼是安全的?", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(0.7), Inches(4.75), Inches(12), Inches(2.2), [
    "傳輸過程全程加密,即使有人監聽網路也讀不出內容",
    "需要正確帳號密碼才能連 (gyro / asdf,寫在 Server 的 config.ini 內)",
    "只有 TSC TOOL 這台 Server 需要知道密碼,不用發給每個使用者",
    "使用者透過網頁操作,永遠看不到密碼",
    "只執行『讀取 routemap.json』這一個動作,不會亂改車上其他檔",
], size=12)

add_footer(s)


# ============================================================
# Slide 6 — Data persistence
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "抓到的檔案存哪裡?", "DB 存 metadata + 磁碟存 JSON 內容", 6, TOTAL_PAGES)

# DB card
add_rect(s, Inches(0.5), Inches(1.4), Inches(6.0), Inches(3.4), line=C_INK)
add_text(s, Inches(0.7), Inches(1.55), Inches(5.6), Inches(0.4),
         "MariaDB (資料庫)", size=14, bold=True, color=C_INK)
add_text(s, Inches(0.7), Inches(1.95), Inches(5.6), Inches(0.3),
         "table: routemap_snapshots", size=11, color=C_DIM,
         font="Consolas")
add_bullet_list(s, Inches(0.7), Inches(2.35), Inches(5.6), Inches(2.4), [
    "id  ← 自增流水號 (檔名也用它)",
    "vehicle_id  ← e.g. BB201, CR101",
    "ip  ← e.g. 10.19.39.42",
    "size_bytes  ← 檔案大小",
    "fetched_at  ← 撈取時間 (自動記)",
    "note  ← 備註 (選填)",
], size=12)

# File card
add_rect(s, Inches(6.8), Inches(1.4), Inches(6.0), Inches(3.4), line=C_OK)
add_text(s, Inches(7.0), Inches(1.55), Inches(5.6), Inches(0.4),
         "磁碟 (檔案)", size=14, bold=True, color=C_OK)
add_text(s, Inches(7.0), Inches(1.95), Inches(5.6), Inches(0.3),
         "path: routemaps/<id>.json", size=11, color=C_DIM,
         font="Consolas")
add_bullet_list(s, Inches(7.0), Inches(2.35), Inches(5.6), Inches(2.4), [
    "每筆快照 = 一個檔",
    "例:routemaps/10.json = ID #10 的 JSON",
    "檔案原封不動 (bytes-for-bytes 一致)",
    "可透過網頁下載 / 刪除",
    "可拿去 diff、驗算 hash、還原到 AMR",
], size=12)

# Bottom: lifecycle
add_rect(s, Inches(0.5), Inches(5.0), Inches(12.3), Inches(2.1),
         fill=RGBColor(0xF6, 0xEF, 0xD9), line=C_YELLOW)
add_text(s, Inches(0.7), Inches(5.15), Inches(12), Inches(0.4),
         "生命週期", size=14, bold=True, color=C_WARN)
add_bullet_list(s, Inches(0.7), Inches(5.55), Inches(12), Inches(1.5), [
    "撈取:DB 先插入 row → 拿到 id → 寫檔案到 routemaps/<id>.json",
    "下載:透過網頁按「下載」下載該 JSON,附上 vehicle_id + 時間戳的檔名",
    "刪除:同時清 DB row + 磁碟檔案",
    "檔案沒被刪就一直留著 — 磁碟空間不足才需清理",
], size=12)

add_footer(s)


# ============================================================
# Slide 7 — UI screenshot / mock-up
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "使用者介面", "/routemaps 頁 — 兩個頁籤:快照管理 + 分析", 7, TOTAL_PAGES)

# Tabs mockup
add_rect(s, Inches(0.5), Inches(1.3), Inches(2.5), Inches(0.5),
         fill=C_DEEP, line=None)
add_text(s, Inches(0.5), Inches(1.4), Inches(2.5), Inches(0.35),
         "快照管理", size=13, bold=True, color=C_BG, align=PP_ALIGN.CENTER)
add_rect(s, Inches(3.0), Inches(1.3), Inches(2.5), Inches(0.5), line=C_BORDER)
add_text(s, Inches(3.0), Inches(1.4), Inches(2.5), Inches(0.35),
         "分析", size=13, color=C_DIM, align=PP_ALIGN.CENTER)

# vehicle grid mock (2 rows of 4)
add_text(s, Inches(0.5), Inches(2.0), Inches(12), Inches(0.4),
         "Step 1. 選擇要撈的 AMR   [全選]  [測試連線]  [批次撈取 routemap]",
         size=12, bold=True, color=C_INK)

card_w = Inches(3.0); card_h = Inches(1.5)
vehicles_mock = [
    ("BB201", "10.19.39.42", "Type_B", "✔ 3 秒", C_OK),
    ("CR101", "10.19.37.48", "Type_G", "✔ 4 秒", C_OK),
    ("CS101", "10.19.37.46", "Type_A", "✔ 3 秒", C_OK),
    ("MG501", "10.19.45.43", "Type_D", "✗ 認證失敗", C_WARN),
    ("MG502", "10.19.45.44", "Type_D", "✔ 3 秒", C_OK),
    ("TB201", "10.19.39.41", "Type_C", "✔ 4 秒", C_OK),
    ("...",   "12 台省略",     "",       "",         C_DIM),
    ("MG509", "10.19.45.51", "Type_A", "✗ 逾時 5s", C_WARN),
]
for i, (vid, ip, model, status, sc) in enumerate(vehicles_mock):
    r = i // 4; c = i % 4
    x = Inches(0.5 + c * 3.15)
    y = Inches(2.5 + r * 1.65)
    add_rect(s, x, y, card_w, card_h, line=C_BORDER)
    add_text(s, x + Inches(0.15), y + Inches(0.1), card_w, Inches(0.3),
             vid, size=13, bold=True, color=C_TEXT)
    add_text(s, x + Inches(0.15), y + Inches(0.4), card_w, Inches(0.3),
             ip, size=11, color=C_ACCENT, font="Consolas")
    add_text(s, x + Inches(0.15), y + Inches(0.7), card_w, Inches(0.3),
             model, size=10, color=C_DIM)
    add_text(s, x + Inches(0.15), y + Inches(1.05), card_w, Inches(0.3),
             status, size=11, bold=True, color=sc)

add_text(s, Inches(0.5), Inches(6.4), Inches(12.3), Inches(0.7),
         "下方會列所有歷史快照 (依 vehicle_id 分組),每筆有下載 / 刪除按鈕", size=11, color=C_DIM)

add_footer(s)


# ============================================================
# Slide 8 — Analysis tab
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "分析頁", "撈回來不是躺著,可以直接看內容 + 座標散布", 8, TOTAL_PAGES)

add_rect(s, Inches(0.5), Inches(1.4), Inches(6.0), Inches(5.6), line=C_BORDER)
add_text(s, Inches(0.7), Inches(1.55), Inches(5.6), Inches(0.4),
         "摘要 (自動計算)", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(0.7), Inches(1.95), Inches(5.6), Inches(2.5), [
    "Groups:apriltag / charge / initial / main / moveappend",
    "RouteDetail 總數 (各 group 加總)",
    "station_list 條數 (通常 500 ~ 700)",
    "不同 type 數 (chargestation / stoplocation / reportpoint)",
    "個別 type 條數:充電站 3、停等點 470、回報點 8",
], size=12)

add_text(s, Inches(0.7), Inches(4.5), Inches(5.6), Inches(0.4),
         "Station 明細表", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(0.7), Inches(4.9), Inches(5.6), Inches(2.0), [
    "可依 type 過濾、可搜尋 (id / name)",
    "顯示 x, y, w (方位), speed ratio, 綁定的 port",
    "500 筆以上會截取,提示縮小搜尋範圍",
], size=12)

# Right: scatter mockup
add_rect(s, Inches(6.8), Inches(1.4), Inches(6.0), Inches(5.6), line=C_BORDER)
add_text(s, Inches(7.0), Inches(1.55), Inches(5.6), Inches(0.4),
         "座標散布圖", size=14, bold=True, color=C_INK)
add_text(s, Inches(7.0), Inches(1.95), Inches(5.6), Inches(0.4),
         "station_list 中每個 station 依 (x, y) 描點,顏色依 type 分",
         size=11, color=C_DIM)

# fake scatter — plot area
plot = add_rect(s, Inches(7.0), Inches(2.5), Inches(5.6), Inches(4.3),
                fill=RGBColor(0xFA, 0xFA, 0xFA), line=C_BORDER)

# random points
import random
random.seed(42)
def dot(slide, cx, cy, color):
    d = slide.shapes.add_shape(MSO_SHAPE.OVAL,
                                cx - Emu(50000), cy - Emu(50000),
                                Emu(100000), Emu(100000))
    d.fill.solid(); d.fill.fore_color.rgb = color
    d.line.fill.background()

plot_x = 7.0; plot_y = 2.5; plot_w = 5.6; plot_h = 4.3
for _ in range(45):
    x = plot_x + 0.3 + random.random() * (plot_w - 0.6)
    y = plot_y + 0.3 + random.random() * (plot_h - 0.6)
    dot(s, Inches(x), Inches(y), C_ACCENT)
for _ in range(8):
    x = plot_x + 0.3 + random.random() * (plot_w - 0.6)
    y = plot_y + 0.3 + random.random() * (plot_h - 0.6)
    dot(s, Inches(x), Inches(y), C_OK)
for _ in range(3):
    x = plot_x + 0.3 + random.random() * (plot_w - 0.6)
    y = plot_y + 0.3 + random.random() * (plot_h - 0.6)
    dot(s, Inches(x), Inches(y), C_WARN)

# legend
add_text(s, Inches(7.2), Inches(6.9), Inches(5.4), Inches(0.4),
         "■ stoplocation   ■ reportpoint   ■ chargestation",
         size=10, color=C_DIM)

add_footer(s)


# ============================================================
# Slide 9 — Error handling
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "錯誤處理", "遇到 AMR 掛掉、網路不通、認證錯,系統怎麼回應", 9, TOTAL_PAGES)

# 3 columns
scenarios = [
    ("網路不通 / AMR 沒開",
     "『Timeout: timed out』",
     "系統等 10 秒沒回應就放棄該台,\n繼續處理下一台。訊息回:『✗ timeout: timed out』",
     C_WARN),
    ("帳號密碼錯",
     "『AuthenticationException』",
     "AMR 有回應但拒絕登入。\n訊息回:『✗ Authentication failed』\n檢查 config.ini 帳密",
     C_WARN),
    ("檔案不存在",
     "『FileNotFoundError』",
     "SSH OK 但車上沒有\n/home/gyro/car_info/json/routemap.json\n檢查車機是否有裝該路徑",
     C_WARN),
]

for i, (title, err, desc, color) in enumerate(scenarios):
    x = Inches(0.5 + i * 4.15)
    add_rect(s, x, Inches(1.4), Inches(4.0), Inches(4.8),
             fill=RGBColor(0xFD, 0xEA, 0xE7), line=color)
    add_text(s, x + Inches(0.2), Inches(1.55), Inches(3.8), Inches(0.4),
             title, size=13, bold=True, color=color)
    add_text(s, x + Inches(0.2), Inches(2.0), Inches(3.8), Inches(0.4),
             err, size=11, color=C_TEXT, font="Consolas")
    add_text(s, x + Inches(0.2), Inches(2.55), Inches(3.8), Inches(3.5),
             desc, size=11, color=C_TEXT)

add_rect(s, Inches(0.5), Inches(6.4), Inches(12.3), Inches(0.7),
         fill=RGBColor(0xE3, 0xF1, 0xE7), line=C_OK)
add_text(s, Inches(0.7), Inches(6.5), Inches(12), Inches(0.5),
         "✓ 批次操作時,一台失敗不會影響其他台;每台的成功/失敗獨立顯示",
         size=12, bold=True, color=C_OK)

add_footer(s)


# ============================================================
# Slide 10 — Summary + next steps
# ============================================================

s = pres.slides.add_slide(BLANK)
add_header_band(s, "總結 + 後續發展", "本次交付內容 + 可再擴充的方向", 10, TOTAL_PAGES)

# Delivered
add_rect(s, Inches(0.5), Inches(1.4), Inches(6.0), Inches(3.4),
         fill=RGBColor(0xE3, 0xF1, 0xE7), line=C_OK)
add_text(s, Inches(0.7), Inches(1.55), Inches(5.6), Inches(0.4),
         "本次已交付", size=14, bold=True, color=C_OK)
add_bullet_list(s, Inches(0.7), Inches(1.95), Inches(5.6), Inches(2.8), [
    "17 台 AMR 一鍵批次撈取 routemap.json",
    "測試連線功能 (5 秒內回應)",
    "DB + 磁碟雙儲存,含撈取時間戳",
    "下載 zip / 單筆下載 / 刪除",
    "分析頁:摘要、type 分佈、座標散布圖",
    "檔案遺失自動偵測 (orphan detection)",
], size=12)

# Next steps
add_rect(s, Inches(6.8), Inches(1.4), Inches(6.0), Inches(3.4), line=C_BORDER)
add_text(s, Inches(7.0), Inches(1.55), Inches(5.6), Inches(0.4),
         "後續可擴充", size=14, bold=True, color=C_INK)
add_bullet_list(s, Inches(7.0), Inches(1.95), Inches(5.6), Inches(2.8), [
    "兩快照 diff:哪個 station 變了 / 新增 / 消失",
    "跨 vehicle 比對:同型號的車 routemap 是否一致",
    "排程自動撈:每天固定時間備份",
    "回滾功能:發現改壞時,推快照回 AMR",
    "版本對照到 project/,綁定專案版本",
], size=12)

# Key numbers
add_rect(s, Inches(0.5), Inches(5.0), Inches(12.3), Inches(2.0),
         fill=C_DEEP, line=None)
add_text(s, Inches(0.7), Inches(5.15), Inches(12), Inches(0.4),
         "關鍵數字", size=14, bold=True, color=C_BG)

# 3 stat columns
def stat(x, big, unit, desc):
    add_text(s, x, Inches(5.55), Inches(4.0), Inches(0.7),
             big, size=32, bold=True, color=C_YELLOW, align=PP_ALIGN.CENTER)
    add_text(s, x, Inches(6.15), Inches(4.0), Inches(0.35),
             unit, size=11, color=C_BG, align=PP_ALIGN.CENTER)
    add_text(s, x, Inches(6.5), Inches(4.0), Inches(0.4),
             desc, size=10, color=RGBColor(0xB5, 0xD9, 0xFD), align=PP_ALIGN.CENTER)

stat(Inches(0.5), "50×", "加速倍數", "17 台備份時間 50 分 → 1 分")
stat(Inches(4.65), "0.5~1", "MB / 台", "每台 routemap.json 大小")
stat(Inches(8.8), "17", "台 AMR", "自動從 vehicles.csv 讀取")

add_footer(s)


# ---------- save ----------
out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "doc")
os.makedirs(out_dir, exist_ok=True)
out_path = os.path.join(out_dir, "AMR_RouteMap_Remote_Fetch.pptx")
pres.save(out_path)
print(f"[OK] wrote {out_path}")
print(f"     slides: {len(pres.slides)}")
print(f"     size:   {os.path.getsize(out_path):,} bytes")
