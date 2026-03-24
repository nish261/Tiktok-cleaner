#!/usr/bin/env python3
"""
Text Detection + Targeted Cleaning Tool (v1 — darks only)

Crazy mode: lightens dark/letter pixels only, background untouched.
Bypasses 4/5 keywords. Cleanest visual output.

Usage:
  python detect_text_v1.py detect img.png
  python detect_text_v1.py crazy img.png --words "earn" "money" "Balance" "earned:" "$529.67"
"""

import sys, os, argparse
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytesseract


def detect(image_path, output_path=None):
    if not os.path.exists(image_path):
        print(f"ERROR: {image_path} not found")
        sys.exit(1)
    img = Image.open(image_path)
    W, H = img.size
    print(f"Image: {W}x{H}")
    data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
    viz = img.copy()
    draw = ImageDraw.Draw(viz)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 14)
    except:
        font = ImageFont.load_default()
    n = len(data['text'])
    word_count = 0
    for i in range(n):
        text = data['text'][i].strip()
        conf = int(data['conf'][i])
        if text and conf > 20:
            x, y, w, h = data['left'][i], data['top'][i], data['width'][i], data['height'][i]
            if conf > 70: color = (0, 255, 0)
            elif conf > 40: color = (255, 255, 0)
            else: color = (255, 0, 0)
            draw.rectangle([x, y, x+w, y+h], outline=color, width=2)
            draw.text((x, y-16), f"{text} ({conf}%)", fill=color, font=font)
            word_count += 1
            print(f"  [{conf:3d}%] ({x:4d},{y:4d}) {w:3d}x{h:3d}  '{text}'")
    print(f"\nTotal words detected: {word_count}")
    if not output_path:
        name, ext = os.path.splitext(image_path)
        output_path = f"{name}_detected.jpg"
    viz.save(output_path, quality=95)
    print(f"Saved: {output_path}")


def find_regions(img, targets):
    data = pytesseract.image_to_data(img.convert("RGB"), output_type=pytesseract.Output.DICT)
    regions = []
    target_lower = [w.lower().rstrip(':.') for w in targets]
    for i in range(len(data['text'])):
        text = data['text'][i].strip()
        conf = int(data['conf'][i])
        if text and conf > 10 and text.lower().rstrip(':.') in target_lower:
            regions.append({'text': text, 'conf': conf,
                'x': data['left'][i], 'y': data['top'][i],
                'w': data['width'][i], 'h': data['height'][i]})
    return regions


def crazy(image_path, target_words, passes=2, output_path=None, padding=3):
    if not os.path.exists(image_path):
        print(f"ERROR: {image_path} not found")
        sys.exit(1)
    img = Image.open(image_path).convert("RGBA")
    W, H = img.size
    print(f"Image: {W}x{H}")
    print(f"Target words: {target_words}")
    print(f"Mode: darks only (no background noise)")
    print(f"Running {passes} passes...\n")

    initial_regions = find_regions(img, target_words)
    target_bounds = []
    for r in initial_regions:
        target_bounds.append((
            max(0, r['x'] - padding), max(0, r['y'] - padding),
            min(W, r['x'] + r['w'] + padding), min(H, r['y'] + r['h'] + padding)
        ))

    for pass_num in range(1, passes + 1):
        regions = find_regions(img, target_words)
        if regions:
            names = [r['text'] + "(" + str(r['conf']) + "%)" for r in regions]
            print("  Pass %d: %s" % (pass_num, names))
        elif not regions and pass_num > 1:
            print("  Pass %d: All targets gone!" % pass_num)
            break

        for b in target_bounds:
            x1, y1, x2, y2 = b
            crop = img.crop((x1, y1, x2, y2)).convert("RGB")
            arr = np.array(crop, dtype=np.float32)
            h, w, c = arr.shape
            gray = np.mean(arr, axis=2)
            rng = np.random.default_rng()
            dark_mask = gray < 150

            for ch in range(3):
                random_light = rng.uniform(150, 230, size=(h, w)).astype(np.float32)
                arr[:, :, ch] = np.where(dark_mask,
                    arr[:, :, ch] * 0.6 + random_light * 0.4,
                    arr[:, :, ch])

            arr = np.clip(arr, 0, 255).astype(np.uint8)
            img.paste(Image.fromarray(arr).convert("RGBA"), (x1, y1))

    print(f"\n--- Final OCR check ---")
    text = pytesseract.image_to_string(img.convert("RGB")).strip()
    print(text[:300])
    print()
    target_lower = [w.lower().rstrip(':.') for w in target_words]
    for word in target_lower:
        s = "DETECTED" if word in text.lower() else "BYPASSED"
        print("  [%s] %s" % (s, word))

    if not output_path:
        name, ext = os.path.splitext(image_path)
        output_path = f"{name}_crazy{ext}"
    img.convert("RGB").save(output_path, quality=95)
    print(f"\nSaved: {output_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Text Detection + Cleaning (v1 — darks only)")
    parser.add_argument("mode", choices=["detect", "crazy"])
    parser.add_argument("image")
    parser.add_argument("--words", "-w", nargs="+")
    parser.add_argument("--passes", "-p", type=int, default=2)
    parser.add_argument("--output", "-o")
    parser.add_argument("--padding", type=int, default=3)
    args = parser.parse_args()

    if args.mode == "detect":
        detect(args.image, args.output)
    elif args.mode == "crazy":
        if not args.words:
            print("ERROR: --words required")
            sys.exit(1)
        crazy(args.image, args.words, args.passes, args.output, args.padding)
