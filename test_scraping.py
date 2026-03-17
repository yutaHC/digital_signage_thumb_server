import asyncio
from playwright.async_api import async_playwright
from fastapi import FastAPI, Response, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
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
show_next_on_air = True
clients = set()

async def notify_clients():
    for q in clients:
        await q.put(True)

async def scrape_task():
    """バックグラウンドで定期的に最新画像URLを取得する"""
    global cached_image_url, show_next_on_air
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
                    if cached_image_url != new_url:
                        cached_image_url = new_url
                        show_next_on_air = True
                        print(f"🎯 最新画像URLをキャッシュしました: {cached_image_url}")
                        await notify_clients()
                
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
    global show_next_on_air
    if not show_next_on_air:
        return image_bytes, "image/jpeg"
        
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

@app.get("/stream")
async def sse_stream(request: Request):
    async def event_generator():
        q = asyncio.Queue()
        clients.add(q)
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    await asyncio.wait_for(q.get(), timeout=2.0)
                    yield "data: update\n\n"
                except asyncio.TimeoutError:
                    pass
        finally:
            clients.remove(q)
    return StreamingResponse(event_generator(), media_type="text/event-stream")

@app.get("/")
async def root():
    return RedirectResponse(url="/signage")

@app.get("/signage", response_class=HTMLResponse)
async def signage_viewer():
    if not cached_image_url:
        return "<html><body style='background:black;color:white;display:flex;justify-content:center;align-items:center;height:100vh;'>Loading Seminar Data...</body></html>"
    
    # キャッシュ回避のクエリ付与
    proxy_url = f"/proxy-image?url={cached_image_url}&t={int(datetime.datetime.now().timestamp())}"
    return f"""
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body{{margin:0;background:black;overflow:hidden;display:flex;justify-content:center;align-items:center;height:100vh;}}
            img{{width:100vw;height:100vh;object-fit:contain;animation:fadeIn 1s;}}
            @keyframes fadeIn{{from{{opacity:0;}}to{{opacity:1;}}}}
            .fade-in {{ animation: fadeIn 1s; }}
        </style>
    </head>
    <body>
        <img id="signage-img" src="{proxy_url}">
        <script>
            const evtSource = new EventSource('/stream');
            evtSource.onmessage = function(event) {{
                if (event.data === 'update') {{
                    const img = document.getElementById('signage-img');
                    img.classList.remove('fade-in');
                    void img.offsetWidth; // リフローを強制してアニメーションをリセット
                    
                    const currentSrc = new URL(img.src, window.location.origin);
                    currentSrc.searchParams.set('t', new Date().getTime());
                    img.src = currentSrc.toString();
                    
                    img.classList.add('fade-in');
                }}
            }};
            
            // フェールセーフ用の定期リロード (30分ごと)
            setTimeout(() => window.location.reload(), 1800000);
        </script>
    </body>
    </html>
    """

@app.get("/proxy-image")
async def proxy_image(url: str):
    async with httpx.AsyncClient() as client:
        try:
            res = await client.get(url, timeout=20.0)
            if res.status_code != 200: return Response(status_code=404)
            
            # 画像処理を別スレッドで実行してレスポンスを返す
            processed_data, media_type = await asyncio.to_thread(process_image_add_text, res.content)
            return Response(content=processed_data, media_type=media_type)
        except Exception:
            return Response(status_code=500)

@app.get("/admin", response_class=HTMLResponse)
async def admin_page():
    global show_next_on_air, cached_image_url
    
    status_text = "表示中 (ON)" if show_next_on_air else "非表示 (OFF)"
    status_color = "#4CAF50" if show_next_on_air else "#F44336"
    toggle_action = "非表示にする" if show_next_on_air else "表示する"
    
    timestamp = int(datetime.datetime.now().timestamp())
    
    html = f"""
    <html>
    <head>
        <meta charset="utf-8">
        <title>サイネージ管理設定</title>
        <style>
            body {{ font-family: 'Helvetica Neue', Arial, sans-serif; background: #121212; color: #e0e0e0; margin: 0; padding: 20px; display: flex; justify-content: center; }}
            .container {{ width: 100%; max-width: 800px; background: #1e1e1e; padding: 30px; border-radius: 12px; box-shadow: 0 8px 16px rgba(0,0,0,0.5); }}
            h1 {{ border-bottom: 2px solid #333; padding-bottom: 10px; margin-top: 0; text-align: center; font-size: 1.8rem; letter-spacing: 1px; }}
            .status-box {{ display: flex; align-items: center; justify-content: space-between; background: #2a2a2a; padding: 20px 25px; border-radius: 8px; margin-bottom: 30px; border-left: 5px solid {status_color}; }}
            .status-label {{ font-size: 1.1rem; font-weight: bold; color: #aaa; }}
            .status-value {{ font-size: 1.4rem; font-weight: bold; color: {status_color}; padding: 5px 15px; border: 1px solid {status_color}; border-radius: 6px; background: rgba(0,0,0,0.2); }}
            form {{ margin: 0; }}
            button {{ background: #444; color: white; border: 1px solid #555; padding: 12px 24px; font-size: 1.1rem; border-radius: 6px; cursor: pointer; transition: all 0.2s; font-weight: bold; }}
            button:hover {{ background: #555; transform: translateY(-1px); box-shadow: 0 4px 8px rgba(0,0,0,0.3); }}
            .preview-box {{ text-align: center; background: #1a1a1a; padding: 20px; border-radius: 8px; border: 1px solid #333; }}
            .preview-box h2 {{ font-size: 1.1rem; color: #888; margin-top: 0; margin-bottom: 15px; text-transform: uppercase; letter-spacing: 1px; }}
            .preview-img {{ max-width: 100%; border: 1px solid #444; border-radius: 4px; box-shadow: 0 4px 12px rgba(0,0,0,0.6); }}
            .no-image {{ padding: 60px; background: #111; color: #555; border-radius: 4px; border: 1px dashed #333; }}
        </style>
    </head>
    <body>
        <div class="container">
            <h1>サインボード管理ダッシュボード</h1>
            
            <div class="status-box">
                <div class="status-label">NEXT ON AIR の表示状態:</div>
                <div class="status-value">{status_text}</div>
                <form action="/admin/toggle" method="post">
                    <button type="submit">{toggle_action}</button>
                </form>
            </div>
            
            <div class="preview-box">
                <h2>現在のサイネージプレビュー表示</h2>
                """
    
    if cached_image_url:
        html += f'<img class="preview-img" src="/proxy-image?url={cached_image_url}&t={timestamp}" alt="Preview">'
    else:
        html += '<div class="no-image">現在スクレイピング中のため、表示可能なセミナー画像がありません。<br>しばらく待ってからリロードしてください。</div>'
        
    html += """
            </div>
        </div>
    </body>
    </html>
    """
    return HTMLResponse(content=html)

@app.post("/admin/toggle")
async def toggle_next_on_air():
    global show_next_on_air
    show_next_on_air = not show_next_on_air
    
    # 変更を全クライアントに通知してサイネージを即時更新させる
    await notify_clients()

    # 設定を切り替えたら /admin にリダイレクト (status_code=303 を指定して GET メソッドで遷移させる)
    return RedirectResponse(url="/admin", status_code=303)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)