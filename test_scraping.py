import asyncio
from playwright.async_api import async_playwright
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse, RedirectResponse
import httpx
from urllib.parse import urljoin
import datetime
import io
import os
from PIL import Image, ImageDraw, ImageFont, ImageStat

app = FastAPI()

# --- 設定項目 ---
BASE_URL = "https://haircamp.jp"
LIST_PAGE_URL = f"{BASE_URL}/seminars/lives"
UPDATE_INTERVAL = 3600  # 1時間に1回更新
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FONT_PATH = os.path.join(BASE_DIR, "Roboto-Bold.ttf")
VARIANCE_THRESHOLD = 4000  # テストで決定した閾値

# --- グローバル変数 ---
cached_image_url = None

async def scrape_task():
    """バックグラウンドで定期的に最新画像URLを取得する"""
    global cached_image_url
    while True:
        print(f"[{datetime.datetime.now()}] スクレイピング開始...")
        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
                page = await context.new_page()

                # 一覧ページから最新セミナーのリンクを取得
                await page.goto(LIST_PAGE_URL, wait_until="networkidle", timeout=60000)
                await page.wait_for_selector('main a[href*="/seminars/"]', timeout=30000)
                first_link = await page.eval_on_selector('main a[href*="/seminars/"]', "el => el.href")
                
                # 詳細ページからOGP画像を特定
                await page.goto(first_link, wait_until="networkidle", timeout=60000)
                og_image = await page.query_selector('meta[property="og:image"]')
                
                if og_image:
                    new_url = await page.eval_on_selector('meta[property="og:image"]', "el => el.content")
                    cached_image_url = new_url
                    print(f"🎯 最新画像URLをキャッシュしました: {cached_image_url}")
                
                await browser.close()
            except Exception as e:
                print(f"❌ スクレイピングエラー: {e}")
        
        await asyncio.sleep(UPDATE_INTERVAL)

# --- 画像処理ロジック ---

def calculate_corner_variance(image, corner_box):
    """領域の『ごちゃつき度』を計算"""
    crop = image.crop(corner_box).convert('L')
    stat = ImageStat.Stat(crop)
    return stat.var[0]

def create_overlay_box(font_size):
    """NEXT ON AIRの告知ボックス（デザイン調整済み）"""
    try:
        font = ImageFont.truetype(FONT_PATH, font_size)
    except:
        font = ImageFont.load_default()

    text_next = "NEXT "
    text_on_air = "ON AIR"
    
    padding_x = int(font_size * 0.6)
    padding_y = int(font_size * 0.4)
    stroke_w = max(1, int(font_size * 0.1)) # 白文字用の黒フチ

    bbox_next = font.getbbox(text_next)
    width_next = bbox_next[2]
    height_text = bbox_next[3] - bbox_next[1]
    width_on_air = font.getbbox(text_on_air)[2]
    
    box_width = width_next + width_on_air + (padding_x * 2) + (stroke_w * 2)
    box_height = height_text + (padding_y * 2) + (stroke_w * 2)

    overlay = Image.new('RGBA', (box_width, box_height), (0, 0, 0, 240)) 
    draw = ImageDraw.Draw(overlay)

    text_x = padding_x + stroke_w
    text_y = padding_y - bbox_next[1] + stroke_w
    
    # NEXT (白文字 + 黒フチ)
    draw.text((text_x, text_y), text_next, font=font, 
              fill=(255, 255, 255, 255), stroke_width=stroke_w, stroke_fill=(0, 0, 0, 255))
    
    # ON AIR (赤文字単色、フチなし)
    draw.text((text_x + width_next, text_y), text_on_air, font=font, fill=(230, 0, 0, 255))

    return overlay

# NEXT ON AIR フォントサイズ: 元画像の幅の何%にするか（サイネージ651px基準で調整）
# 例: 元画像のOGPが1200px幅の場合 → 1200 * 0.015 ≈ 18px
FONT_SIZE_RATIO = 0.03

def process_image_add_text(image_bytes):
    try:
        img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
        img_w, img_h = img.size

        # フォントサイズを元画像幅の一定%で計算（画質を落とさず比率を固定）
        font_size = max(8, int(img_w * FONT_SIZE_RATIO))
        margin = max(2, int(font_size * 0.4))

        overlay = create_overlay_box(font_size)
        over_w, over_h = overlay.size

        corners = {
            "top_left":     (margin, margin, margin + over_w, margin + over_h),
            "top_right":    (img_w - over_w - margin, margin, img_w - margin, margin + over_h),
            "bottom_left":  (margin, img_h - over_h - margin, margin + over_w, img_h - margin),
            "bottom_right": (img_w - over_w - margin, img_h - over_h - margin, img_w - margin, img_h - margin)
        }

        variances = {name: calculate_corner_variance(img, (max(0, b[0]), max(0, b[1]), min(img_w, b[2]), min(img_h, b[3])))
                     for name, b in corners.items()}

        best_corner = min(variances, key=variances.get)
        if variances[best_corner] > VARIANCE_THRESHOLD:
            print(f"⏩ スキップ: 全方位が閾値を超えています ({variances[best_corner]:.1f})")
            return image_bytes, "image/jpeg"

        print(f"🔲 配置決定: {best_corner} (分散: {variances[best_corner]:.1f}) font_size={font_size}px")
        pos = (corners[best_corner][0], corners[best_corner][1])
        img.alpha_composite(overlay, dest=pos)

        output = io.BytesIO()
        img.convert("RGB").save(output, format="JPEG", quality=95)
        return output.getvalue(), "image/jpeg"
    except Exception as e:
        print(f"⚠️ 画像処理エラー: {e}")
        return image_bytes, "image/jpeg"

# --- FastAPI ルーティング ---

@app.on_event("startup")
async def startup_event():
    asyncio.create_task(scrape_task())

@app.get("/")
async def root():
    return RedirectResponse(url="/signage")

@app.get("/signage", response_class=HTMLResponse)
async def signage_viewer():
    if not cached_image_url:
        return "<html><body style='background:black;color:white;display:flex;justify-content:center;align-items:center;height:100vh;'>Loading Seminar Data...</body></html>"
    
    # 30分おきにリフレッシュ、キャッシュ回避のクエリ付与
    proxy_url = f"/proxy-image?url={cached_image_url}&t={int(datetime.datetime.now().timestamp())}"
    return f"""
    <html>
    <head>
        <meta charset="utf-8"><meta http-equiv="refresh" content="1800">
        <style>
            body{{margin:0;background:black;overflow:hidden;display:flex;justify-content:center;align-items:center;height:100vh;}}
            img{{width:100vw;height:100vh;object-fit:contain;animation:fadeIn 2s;}}
            @keyframes fadeIn{{from{{opacity:0;}}to{{opacity:1;}}}}
        </style>
    </head>
    <body><img src="{proxy_url}"></body>
    </html>
    """

@app.get("/proxy-image")
async def proxy_image(url: str):
    async with httpx.AsyncClient() as client:
        try:
            res = await client.get(url, timeout=20.0)
            if res.status_code != 200: return Response(status_code=404)

            # --- NEXT ON AIR 表示無効化 ---
            media_type = res.headers.get("content-type", "image/jpeg")
            return Response(content=res.content, media_type=media_type)

            # 画像処理（NEXT ON AIR合成）を有効にする場合はこちらを使う
            # processed_data, media_type = await asyncio.to_thread(process_image_add_text, res.content)
            # return Response(content=processed_data, media_type=media_type)
        except Exception:
            return Response(status_code=500)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)