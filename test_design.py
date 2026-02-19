import os
import io
from PIL import Image, ImageDraw, ImageFont, ImageStat

# --- 設定 ---
INPUT_DIR = "test_inputs"
OUTPUT_DIR = "test_outputs"
FONT_PATH = "Roboto-Bold.ttf"

# しきい値（前回の調整値を採用）
VARIANCE_THRESHOLD = 4000

def calculate_corner_variance(image, corner_box):
    """指定された領域の色のばらつき（分散）を計算する"""
    crop = image.crop(corner_box).convert('L')
    stat = ImageStat.Stat(crop)
    return stat.var[0]

def create_overlay_box(font_size):
    """フチ取り付きの告知ボックスを作成する"""
    try:
        font = ImageFont.truetype(FONT_PATH, font_size)
    except:
        print("⚠️ フォントが見つからないためデフォルトを使用します")
        font = ImageFont.load_default()

    text_next = "NEXT "
    text_on_air = "ON AIR"
    
    # デザイン設定
    padding_x = int(font_size * 0.6)
    padding_y = int(font_size * 0.4)
    # NEXT用の黒フチの太さ
    stroke_w = max(1, int(font_size * 0.1))

    # テキストサイズ計算
    bbox_next = font.getbbox(text_next)
    width_next = bbox_next[2]
    height_text = bbox_next[3] - bbox_next[1]
    width_on_air = font.getbbox(text_on_air)[2]
    
    # ボックスサイズ計算（NEXTにはフチがあるがON AIRにはないので調整）
    box_width = width_next + width_on_air + (padding_x * 2) + (stroke_w * 2)
    box_height = height_text + (padding_y * 2) + (stroke_w * 2)

    # 背景ボックス (黒, 不透明度240)
    overlay = Image.new('RGBA', (box_width, box_height), (0, 0, 0, 240)) 
    draw = ImageDraw.Draw(overlay)

    # 描画位置調整
    text_x = padding_x + stroke_w
    text_y = padding_y - bbox_next[1] + stroke_w
    
    # NEXT (白文字 + 黒フチ) ※視認性のためこれは維持
    draw.text((text_x, text_y), text_next, font=font, 
              fill=(255, 255, 255, 255), stroke_width=stroke_w, stroke_fill=(0, 0, 0, 255))
    
    # 【修正1】ON AIR (赤文字のみ、フチなし)
    draw.text((text_x + width_next, text_y), text_on_air, font=font, 
              fill=(230, 0, 0, 255))

    return overlay

def process_image(file_path, output_path):
    """画像を解析し、条件に合えば告知を合成して保存する"""
    filename = os.path.basename(file_path)
    img = Image.open(file_path).convert("RGBA")
    img_w, img_h = img.size
    
    # フォントサイズ (幅1280pxの画面で20px程度になるよう、幅の1.5%に設定)
    # 以前は min(w, h) * 0.03 でしたが、4K分割画面(幅1280px)で大きすぎたため調整
    font_size = int(img_w * 0.015)
    overlay = create_overlay_box(font_size)
    over_w, over_h = overlay.size
    
    # 端までの余白 (フォントサイズの0.4倍)
    margin = int(font_size * 0.4)

    # 四隅の座標
    corners = {
        "左上": (margin, margin, margin + over_w, margin + over_h),
        "右上": (img_w - over_w - margin, margin, img_w - margin, margin + over_h),
        "左下": (margin, img_h - over_h - margin, margin + over_w, img_h - margin),
        "右下": (img_w - over_w - margin, img_h - over_h - margin, img_w - margin, img_h - margin)
    }

    # 各隅の解析
    variances = {}
    for name, box in corners.items():
        safe_box = (max(0, box[0]), max(0, box[1]), min(img_w, box[2]), min(img_h, box[3]))
        variances[name] = calculate_corner_variance(img, safe_box)

    # 判定
    best_corner = min(variances, key=variances.get)
    min_var = variances[best_corner]

    if min_var > VARIANCE_THRESHOLD:
        print(f"⏩ スキップ: {filename} (最小分散: {min_var:.1f})")
        img.convert("RGB").save(output_path, quality=95)
        return False

    # 合成
    print(f"🎯 描画成功: {filename} -> 位置: {best_corner} (分散: {min_var:.1f})")
    pos = (corners[best_corner][0], corners[best_corner][1])
    img.alpha_composite(overlay, dest=pos)
    img.convert("RGB").save(output_path, quality=95)
    return True

if __name__ == "__main__":
    if not os.path.exists(OUTPUT_DIR): os.makedirs(OUTPUT_DIR)
    count = 0
    success = 0
    print("--- 画像処理テスト開始 (設定: ON AIRフチなし、余白狭め) ---")
    for filename in os.listdir(INPUT_DIR):
        if filename.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')):
            if process_image(os.path.join(INPUT_DIR, filename), os.path.join(OUTPUT_DIR, filename)):
                success += 1
            count += 1
    print(f"\n--- 完了 ({count}枚中{success}枚に描画) ---")