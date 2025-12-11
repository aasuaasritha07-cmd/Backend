#!/usr/bin/env python3
"""
2_switch_match.py - Network Switch Identification

Features:
✅ Uses Gemini API for vendor/model extraction (if available)
✅ Falls back to YOLO + embeddings if Gemini unavailable
✅ Intelligent vendor refinement using model names
✅ Description lookup from Excel files
✅ Generates HTML and CSV reports
✅ CLI arguments: --input, --output

Output: image | vendor | model | description | source | confidence
"""

import os
import cv2
import json
import argparse
import pandas as pd
from pathlib import Path
from datetime import datetime
import numpy as np
from typing import Dict, Any, Optional
from ultralytics import YOLO

# Try to import Gemini, but make it optional
try:
    import google.generativeai as genai
    GEMINI_AVAILABLE = True
except ImportError:
    GEMINI_AVAILABLE = False

# Try to load .env file
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ============================================================
# CONFIGURATION
# ============================================================

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp"}
MAX_PORTS = 64
CONF = 0.25
IOU = 0.45
GEMINI_CONFIDENCE_THRESHOLD = 0.75

# Model paths
DEFAULT_PORTS_MODEL = "Trained_Models/switch_patch.pt"
DEFAULT_EXCEL_DIR = "Description_excel"
DEFAULT_VENDOR_EMB_DIR = "Description_excel/emb_all_switch_vendors"

# ============================================================
# GEMINI SETUP
# ============================================================

# ============================================================
# GEMINI HELPERS
# ============================================================

GEMINI_IMAGE_PROMPT = """
You are an expert in identifying network switches from front-panel photos.
Extract ONLY:
- vendor/brand name printed on the device
- model name/code printed (e.g., "C2960X-24PS-L")
- a short product description

Return STRICT JSON ONLY:
{"vendor":"Cisco","model":"C2960X-24PS-L","description":"A 24-port Gigabit Layer 2 switch.","confidence":0.93}
"""

GEMINI_MODEL_PROMPT = """
You are a networking hardware expert.
Given only a model name of a network switch, determine:
- its likely vendor/manufacturer
- a one-line product description.

Return STRICT JSON ONLY:
{"vendor":"Huawei","description":"High-performance 24-port data center switch."}
"""

def init_gemini():
    """Initialize Gemini API if available"""
    if not GEMINI_AVAILABLE:
        print("[Gemini] ⚠ google.generativeai not installed")
        return None
    
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("[Gemini] ⚠ GEMINI_API_KEY not set in environment")
        return None
    
    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel("gemini-2.5-flash")
        print("[Gemini] ✓ API initialized")
        return model
    except Exception as e:
        print(f"[Gemini] ✗ Failed to initialize: {e}")
        return None

gemini_model = init_gemini()


def ask_gemini_image(image_path: Path, gemini_model) -> Dict[str, Any]:
    """Ask Gemini to identify vendor/model from image"""
    if gemini_model is None:
        return {"vendor": "UNKNOWN", "model": "UNKNOWN", "description": "", "confidence": 0.0, "source": "gemini"}
    
    try:
        with open(image_path, "rb") as f:
            img_data = f.read()
        resp = gemini_model.generate_content(contents=[
            GEMINI_IMAGE_PROMPT,
            {"mime_type": "image/jpeg", "data": img_data}
        ])
        text = (resp.text or "").strip()
        s, e = text.find("{"), text.rfind("}")
        if s == -1 or e == -1:
            raise ValueError("No JSON found in response")
        data = json.loads(text[s:e+1])
        return {
            "vendor": (data.get("vendor") or "UNKNOWN").strip(),
            "model": (data.get("model") or "UNKNOWN").strip(),
            "description": (data.get("description") or "").strip(),
            "confidence": float(data.get("confidence", 0.0)),
            "source": "gemini"
        }
    except Exception as e:
        print(f"[Gemini Image] error: {e}")
        return {"vendor": "UNKNOWN", "model": "UNKNOWN", "description": "", "confidence": 0.0, "source": "gemini"}

def ask_gemini_model_only(model_text: str, gemini_model) -> Dict[str, Any]:
    """Ask Gemini to refine vendor using model name"""
    if gemini_model is None:
        return {"vendor": "UNKNOWN", "description": "", "source": "gemini_model_refine"}
    
    try:
        prompt = GEMINI_MODEL_PROMPT + f"\nModel: {model_text}"
        resp = gemini_model.generate_content(prompt)
        text = (resp.text or "").strip()
        s, e = text.find("{"), text.rfind("}")
        if s == -1 or e == -1:
            raise ValueError("No JSON found in response")
        data = json.loads(text[s:e+1])
        return {
            "vendor": (data.get("vendor") or "UNKNOWN").strip(),
            "description": (data.get("description") or "").strip(),
            "source": "gemini_model_refine"
        }
    except Exception as e:
        print(f"[Gemini Model] error: {e}")
        return {"vendor": "UNKNOWN", "description": "", "source": "gemini_model_refine"}


def ask_gemini_model_only(model_text: str, gemini_model) -> Dict[str, Any]:
    """Ask Gemini again using model text if vendor UNKNOWN"""
    if gemini_model is None:
        return {"vendor": "UNKNOWN", "description": "", "source": "gemini_model_refine"}
    
    try:
        prompt = GEMINI_MODEL_PROMPT + f"\nModel: {model_text}"
        resp = gemini_model.generate_content(prompt)
        text = (resp.text or "").strip()
        s, e = text.find("{"), text.rfind("}")
        if s == -1 or e == -1:
            raise ValueError("No JSON found in Gemini response.")
        data = json.loads(text[s:e + 1])
        return {
            "vendor": (data.get("vendor") or "UNKNOWN").strip(),
            "description": (data.get("description") or "").strip(),
            "source": "gemini_model_refine"
        }
    except Exception as e:
        print(f"[Gemini Model] refine error for model '{model_text}': {e}")
        return {
            "vendor": "UNKNOWN",
            "description": "",
            "source": "gemini_model_refine"
        }


# ============================================================
# FALLBACK YOLO + EMBEDDINGS
# ============================================================


def _detect_color_bw(img: np.ndarray) -> int:
    """Detect if image is mostly black (0) or white (1)"""
    if img is None or img.size == 0:
        return 0
    resized = cv2.resize(img, (50, 50))
    b, g, r = resized.mean(axis=0).mean(axis=0)
    return 1 if (r + g + b) / 3 > 140 else 0


def _emb_from_image(img: np.ndarray, yolo_model) -> np.ndarray:
    """Extract port-based embedding from image"""
    if yolo_model is None or img is None:
        return np.zeros(MAX_PORTS + 2)
    
    h, w = img.shape[:2]
    try:
        res = yolo_model.predict(img, conf=CONF, iou=IOU, max_det=300, verbose=False)[0]
        xc = []
        if getattr(res, "boxes", None):
            for b in res.boxes:
                x1, y1, x2, y2 = b.xyxy[0].tolist()
                xc.append((x1 + x2) / 2)
        port_count = len(xc)
        color = _detect_color_bw(img)
        p = np.pad(np.array(xc, dtype=np.float32),
                   (0, max(0, MAX_PORTS - len(xc))))[:MAX_PORTS]
        return np.concatenate([[port_count, color], p])
    except Exception as e:
        print(f"[YOLO] embedding error: {e}")
        return np.zeros(MAX_PORTS + 2)


def _cosine(a, b):
    mn = min(len(a), len(b))
    if mn == 0: return 0.0
    a, b = a[:mn], b[:mn]
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    return 0.0 if denom == 0 else float(np.dot(a, b) / denom)


def load_vendor_embeddings(vendor_emb_folder: Path) -> list:
    """Load vendor embeddings from folder"""
    vendor_embeddings = []
    if not vendor_emb_folder.exists():
        return vendor_embeddings
    
    for root, _, files in os.walk(vendor_emb_folder):
        for f in files:
            if not f.endswith((".npy", ".npz")): continue
            path = os.path.join(root, f)
            try:
                data = np.load(path, allow_pickle=True)
                emb = data["emb"] if "emb" in data else data
                base = os.path.splitext(f)[0]
                vendor_embeddings.append((base, emb))
            except:
                continue
    return vendor_embeddings


def fallback_vendor_model(image_path: Path, yolo_model, vendor_embeddings) -> Dict[str, Any]:
    img = cv2.imread(str(image_path))
    if img is None:
        return {
            "vendor": "UNKNOWN",
            "model": "UNKNOWN",
            "confidence": 0.0,
            "source": "fallback"
        }
    test_emb = _emb_from_image(img, yolo_model)
    best = ("UNKNOWN", 0.0)
    for base, emb in vendor_embeddings:
        score = _cosine(test_emb, emb)
        if score > best[1]: best = (base, score)
    base = best[0]
    conf = best[1]
    vendor, model = "UNKNOWN", base
    if "__" in base: vendor, model = base.split("__", 1)
    return {
        "vendor": vendor,
        "model": model,
        "confidence": conf,
        "source": "fallback"
    }


# ============================================================
# DESCRIPTION LOOKUP
# ============================================================
def _normalize(s: str) -> str:
    return "".join(ch.lower() for ch in s if ch.isalnum())


def _simple_match(cell: str, target: str) -> bool:
    if not cell or not target: return False
    c, t = _normalize(str(cell)), _normalize(str(target))
    return t in c or c in t


def find_description_in_excels(vendor: str, model: str, excel_sheets_dir: Path) -> str:
    if not excel_sheets_dir or not excel_sheets_dir.exists(): return ""
    for xl in excel_sheets_dir.rglob("*.xlsx"):
        try:
            xls = pd.ExcelFile(xl)
            for sh in xls.sheet_names:
                df = pd.read_excel(xls, sh)
                if df.empty: continue
                desc_col = [c for c in df.columns if "desc" in c.lower()]
                model_col = [c for c in df.columns if "model" in c.lower()]
                vendor_col = [c for c in df.columns if "vendor" in c.lower()]
                if not desc_col: continue
                desc_col = desc_col[0]
                hits = df
                if model_col:
                    hits = hits[hits[model_col[0]].astype(str).apply(
                        lambda x: _simple_match(x, model))]
                if vendor_col:
                    hits = hits[hits[vendor_col[0]].astype(str).apply(
                        lambda x: _simple_match(x, vendor))]
                if not hits.empty:
                    for v in hits[desc_col].astype(str):
                        if v.strip() and v.strip().lower() != "nan":
                            return v.strip()
        except:
            continue
    return ""


# ============================================================
# MAIN
# ============================================================
def main():
    global gemini_model
    
    # Parse arguments
    parser = argparse.ArgumentParser(description="Switch Detection and Vendor/Model Classification")
    parser.add_argument("--input", "-i", type=str, default=None, help="Input folder containing switch images")
    parser.add_argument("--output", "-o", type=str, default=None, help="Output folder for results")
    args = parser.parse_args()
    
    # Configuration with defaults (matching other scripts' pattern)
    input_folder = Path(args.input) if args.input else Path("files/switch")
    output_folder = Path(args.output) if args.output else Path("Results/switch")
    
    print(f"[2_switch_match] input_folder={input_folder}")
    print(f"[2_switch_match] output_folder={output_folder}")
    
    output_folder.mkdir(parents=True, exist_ok=True)
    
    report_html = output_folder / "2_switch_classification.html"
    report_csv = output_folder / "2_switch_classification.csv"
    
    # Check if input directory exists
    if not input_folder.exists():
        print(f"[2_switch_match] Input directory does not exist: {input_folder}")
        print(f"[2_switch_match] Skipping switch classification - no images to process")
        # Create empty HTML report
        with open(report_html, 'w', encoding='utf-8') as f:
            f.write('<html><head><title>Switch Report</title></head><body>')
            f.write('<h1>Switch Report</h1>')
            f.write('<p>No switch images found to process.</p>')
            f.write('</body></html>')
        print(f"Empty report saved to {report_html}")
        return
    
    # Load YOLO model
    print("[2_switch_match] Loading YOLO model...")
    yolo_model = None
    if Path(DEFAULT_PORTS_MODEL).exists():
        try:
            yolo_model = YOLO(DEFAULT_PORTS_MODEL)
            print("[2_switch_match] ✓ YOLO model loaded")
        except Exception as e:
            print(f"[2_switch_match] ✗ YOLO failed: {e}")
    
    # Load vendor embeddings
    print("[2_switch_match] Loading vendor embeddings...")
    vendor_embeddings = load_vendor_embeddings(Path(DEFAULT_VENDOR_EMB_DIR))
    print(f"[2_switch_match] ✓ Loaded {len(vendor_embeddings)} vendor embeddings")
    
    # Find images
    images = [p for p in input_folder.glob("*") if p.suffix.lower() in IMAGE_EXTS]
    if not images:
        print(f"[2_switch_match] No images found in {input_folder}")
        return
    
    print(f"[2_switch_match] Processing {len(images)} images...")
    
    rows = []
    html_items = []

    for img_path in sorted(images):
        print(f"  → {img_path.name}")

        g = ask_gemini_image(img_path, gemini_model)
        vendor, model, conf = g["vendor"], g["model"], g["confidence"]
        desc_gem = g.get("description", "")
        source = "gemini"

        # Refine: if vendor UNKNOWN but model found -> ask Gemini again using model name
        if vendor == "UNKNOWN" and model not in ("UNKNOWN", ""):
            print(f"    Refining vendor from model: {model}")
            model_info = ask_gemini_model_only(model, gemini_model)
            if model_info["vendor"] != "UNKNOWN":
                vendor = model_info["vendor"]
            if not desc_gem:
                desc_gem = model_info.get("description", "")
            source = "gemini_model_refine"

        # Fallback if still uncertain
        if vendor == "UNKNOWN" or conf < GEMINI_CONFIDENCE_THRESHOLD:
            f = fallback_vendor_model(img_path, yolo_model, vendor_embeddings)
            if f["vendor"] != "UNKNOWN":
                vendor = f["vendor"]
            if f["model"] != "UNKNOWN":
                model = f["model"]
            conf = max(conf, f["confidence"])
            source = f["source"]

        # Description from Excel if missing
        description = desc_gem or find_description_in_excels(vendor, model, Path(DEFAULT_EXCEL_DIR))

        row = {
            "image": img_path.name,
            "vendor": vendor,
            "model": model,
            "description": description or "N/A",
            "source": source,
            "confidence": round(conf, 4)
        }
        rows.append(row)

        html_items.append(f"""
        <div style='border:1px solid #ccc;padding:10px;margin:5px;display:inline-block;width:280px;'>
            <img src='file:///{img_path}' width='260' style='border:1px solid #ddd;'><br>
            <b>Vendor:</b> {vendor}<br>
            <b>Model:</b> {model}<br>
            <b>Description:</b> {description or "<i>Not found</i>"}<br>
            <b>Source:</b> {source}<br>
            <b>Confidence:</b> {conf:.4f}
        </div>
        """)
    
    # Save reports
    print(f"[2_switch_match] Saving reports...")
    
    # CSV report
    pd.DataFrame(rows).to_csv(report_csv, index=False, encoding="utf-8-sig")
    print(f"[2_switch_match] ✓ CSV report: {report_csv}")
    
    # HTML report
    html_content = f"""
    <html>
    <head>
        <meta charset='utf-8'>
        <title>Switch Classification Report</title>
        <style>
            body {{ font-family: Arial, sans-serif; margin: 20px; background: #f5f5f5; }}
            h1 {{ color: #333; }}
            .timestamp {{ color: #666; font-size: 14px; }}
            .container {{ display: flex; flex-wrap: wrap; }}
        </style>
    </head>
    <body>
        <h1>Switch Classification Report</h1>
        <p class='timestamp'>Generated: {datetime.now().isoformat()}</p>
        <hr>
        <div class='container'>
            {"".join(html_items)}
        </div>
    </body>
    </html>
    """
    
    with open(report_html, "w", encoding="utf-8") as f:
        f.write(html_content)
    print(f"[2_switch_match] ✓ HTML report: {report_html}")
    
    print(f"\n✅ Done. Processed {len(images)} images.")


if __name__ == "__main__":
    main()

