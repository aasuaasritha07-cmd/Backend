# ====================== CONFIG ======================

# rack_unit_second_best_report_v2.py
import os, cv2, base64, io, pickle, re, argparse
from pathlib import Path
from datetime import datetime
from typing import List, Tuple
import numpy as np
from PIL import Image, UnidentifiedImageError


import tensorflow as tf
from tensorflow.keras.models import load_model
from tensorflow.keras.applications import EfficientNetB3
from tensorflow.keras.applications.efficientnet import preprocess_input
from ultralytics import YOLO
import easyocr
from fuzzywuzzy import fuzz

# Load environment variables


# ---------------- OCR Vendor List ----------------
VENDORS = [
    "MTS Infonet", "SRG International", "Netrack1", "LYNN Broadband", "IOGear",
    "Alpine Racks", "Amco Enclosure", "ATEn International", "B&R Enclosure",
    "Bch India", "Belden", "Black Box", "Cannon Technologies", "Canovate",
    "Centerpeer Corporation", "Chatsworth Products", "Conteg",
    "CPI (Chatsworth Products)", "Data Rack Technologies", "Deckro",
    "Didgitage Infocom Private Limited", "EA-HWA", "Eaton Corporation",
    "Electron Metal", "Elixir Network", "Finen", "Flexsol",
    "Great Lakes Data Rack & Cabinets", "Hammond", "Hanut India", "Hardy",
    "Hewlett Packard Enterprise (HPE)", "ITRack", "Jyotitech Industries",
    "Kendell Howard", "Legrand", "Martin International Enclosures",
    "Metworks System", "Middle Atlantic Products", "Modular Rack Systems",
    "Netrack", "Netshell", "nVent Hoffman", "nVent Schroff", "Panduit", "R&M",
    "Rackmount Solutions", "Rackom Systems", "Rack Solutions",
    "Rxube Infotech", "Rittal", "RXL", "Schneider", "Startech", "Suntec",
    "Sysrack", "Trend Tech Industries", "Vertiv", "WQIndia", "NavePoint",
    "Pulsar", "INTELLINET", "TECMOJO", "YIPU Communication", "HTYZ", "TECHLY",
    "LINKRacks", "GIGANET", "Lanberg", "Rackmatic", "BlueStrome", "CERTECH",
    "Gcabling", "FS", "Aeons Technologies", "Catvscope", "EXTELL", "Skeletek",
    "ECHOGEAR", "Rackpath", "Prorack", "Wavenet", "Cmple", "Linkbasic",
    "Toten", "ARMADI", "Lande", "19InchRacks", "Link-X", "MASAR",
    "Triton Systems", "Samson"
]


def clean_text(text):
    return re.sub(r'[^a-zA-Z0-9\s]', '', text).lower().strip()


def best_fuzzy_match(text, vendors):
    text = clean_text(text)
    best_vendor, best_score = None, 0
    for vendor in vendors:
        v_clean = clean_text(vendor)
        score = max(fuzz.partial_ratio(text, v_clean),
                    fuzz.token_set_ratio(text, v_clean),
                    fuzz.token_sort_ratio(text, v_clean))
        if score > best_score:
            best_vendor, best_score = vendor, score
    return best_vendor, best_score


# ---------------- OCR Vendor List ----------------
def detect_vendor_ocr(image_path):
    image = cv2.imread(str(image_path))
    if image is None:
        return None

    h, w, _ = image.shape
    top_crop = image[0:int(h * 0.25), 0:w]

    reader = easyocr.Reader(['en'], gpu=False)
    ocr_texts = reader.readtext(top_crop, detail=0)
    if not ocr_texts:
        return None

    extracted_text = " ".join(ocr_texts)
    cleaned = clean_text(extracted_text)

    # Direct match
    for vendor in VENDORS:
        if clean_text(vendor) in cleaned:
            return vendor

    # Fuzzy match with threshold 70
    best_vendor, score = best_fuzzy_match(cleaned, VENDORS)
    if score >= 70:
        return best_vendor

    # Below threshold → OCR fails
    return None


# ====================== RACK CONFIG ======================

IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"}
PAD_PCT = 0.02
RU_CONF = 0.4
CLS_CONF = 0.25

CLASS_NAMES = ["enclosed", "openframe", "wall mounted"]
SWITCH_PATCH_NAMES = ["patch_panel", "switch"]

# ====================== HELPERS ======================


def _clip(v, lo, hi):
    return int(max(lo, min(hi, v)))


def ordinal(n: int) -> str:
    return f"{n}{'st' if n%10==1 and n%100!=11 else 'nd' if n%10==2 and n%100!=12 else 'rd' if n%10==3 and n%100!=13 else 'th'}"


def read_to_data_uri(path):
    img = cv2.imread(str(path))
    return "" if img is None else "data:image/png;base64," + base64.b64encode(
        cv2.imencode(".png", img)[1]).decode("ascii")


def color_for(label: str):
    return {
        "switch": (0, 170, 0),
        "patch panel": (0, 140, 255),
        "empty": (170, 170, 170)
    }.get(label, (170, 170, 170))


def draw_ru_label(frame, box, ru_idx, label, thick):
    x1, y1, x2, y2 = map(int, box)
    col = color_for(label)
    cv2.rectangle(frame, (x1, y1), (x2, y2), col, thick, lineType=cv2.LINE_AA)
    tag = f"{ru_idx}U - {label}"
    (tw, th), base = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)
    pad_x, pad_y = 6, 4
    bx1 = x2 + 5
    by1 = max(0, y1)
    bx2 = bx1 + tw + pad_x * 2
    by2 = by1 + th + pad_y * 2
    cv2.rectangle(frame, (bx1, by1), (bx2, by2), col, -1)
    cv2.putText(frame, tag, (bx1 + pad_x, by2 - pad_y),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)


def sort_boxes_top_to_bottom(boxes):
    centers = [((x1 + x2) / 2, (y1 + y2) / 2) for (x1, y1, x2, y2) in boxes]
    order = sorted(range(len(boxes)),
                   key=lambda i: (centers[i][1], centers[i][0]))
    return [boxes[i] for i in order]


def find_images(root: Path) -> List[Path]:
    return sorted([
        p for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in IMG_EXTS
    ])


# ====================== MODELS ======================

def load_models(rack_type_keras, rack_unit_model, switch_patch_model):
    print(f"[load_models] Loading rack type model from: {rack_type_keras}")
    
    # Try to load the rack type model, but skip if incompatible
    rack_type_model = None
    RT_H, RT_W = 301, 301
    
    try:
        rack_type_model = load_model(rack_type_keras, safe_mode=False)
        print(f"[load_models] ✓ Rack type model loaded successfully")
    except ValueError as e:
        error_msg = str(e)
        if "expected axis -1 of input shape to have value 3" in error_msg:
            print(f"[load_models] ⚠ Model has incompatible input shape (expects 3-channel)")
            print(f"[load_models] ⚠ Using fallback: models will still work without rack type detection")
            rack_type_model = None
        else:
            print(f"[load_models] ✗ Failed to load model: {e}")
            raise

    print("[load_models] Loading YOLO models...")
    ru_model = YOLO(rack_unit_model)
    sp_model = YOLO(switch_patch_model)
    
    print("[load_models] Loading feature extractor (EfficientNetB3)...")
    try:
        feat_extractor = EfficientNetB3(weights="imagenet",
                                        include_top=False,
                                        pooling="avg")
    except Exception as e:
        print(f"[load_models] ⚠ Could not load pretrained weights: {e}")
        print(f"[load_models] ⚠ Loading EfficientNetB3 without pretrained weights")
        feat_extractor = EfficientNetB3(weights=None,
                                        include_top=False,
                                        pooling="avg")
    
    print(f"[load_models] ✓ Core models loaded. Input size: {RT_H}x{RT_W}")
    return rack_type_model, ru_model, sp_model, feat_extractor, RT_H, RT_W

# ====================== REFERENCE FEATURES ======================


def extract_feature(img_path: Path, feat_extractor, RT_W, RT_H) -> Tuple[np.ndarray, str]:
    with Image.open(img_path) as im:
        im = im.convert("RGB")
        thumb = im.copy()
        thumb.thumbnail((320, 320))
        buf = io.BytesIO()
        thumb.save(buf, format="JPEG", quality=85)
        thumb_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        arr = np.array(im.resize((RT_W, RT_H)), dtype=np.float32)
        arr = preprocess_input(arr)
        arr = np.expand_dims(arr, 0)
        feat = feat_extractor.predict(arr, verbose=0)[0]
        feat = feat / np.linalg.norm(feat)
    return feat, thumb_b64


def load_reference_features(cache_file, ref_dirs, feat_extractor, RT_W, RT_H):
    if Path(cache_file).exists():
        with open(cache_file, "rb") as f:
            return pickle.load(f)
    ref_data = {}
    for cname, folder in ref_dirs.items():
        imgs = find_images(folder)
        feats_list = []
        for p in imgs:
            try:
                feat, _ = extract_feature(p, feat_extractor, RT_W, RT_H)
                feats_list.append({"feat": feat, "path": p})
            except:
                pass
        ref_data[cname] = feats_list
    with open(cache_file, "wb") as f:
        pickle.dump(ref_data, f)
    return ref_data


def find_second_best_similar(feat, rack_type, ref_data):
    refs = ref_data.get(rack_type, [])
    sims = [(np.dot(feat, r["feat"]), r) for r in refs]
    sims.sort(key=lambda x: x[0], reverse=True)
    if len(sims) < 2: return None
    return sims[1]


# ====================== INFERENCE ======================


def infer_rack_type(img_bgr, rack_type_model, RT_W, RT_H):
    # If model is None (incompatible), return default fallback
    if rack_type_model is None:
        return "enclosed"  # Default fallback type
    
    # Ensure image is BGR (3-channel)
    if len(img_bgr.shape) == 2:  # Grayscale
        img_bgr = cv2.cvtColor(img_bgr, cv2.COLOR_GRAY2BGR)
    elif img_bgr.shape[2] == 1:  # Single channel
        img_bgr = cv2.cvtColor(img_bgr, cv2.COLOR_GRAY2BGR)
    
    # Convert to RGB
    rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    resized = cv2.resize(rgb, (RT_W, RT_H))
    
    # Prepare input
    x = resized.astype("float32")
    x = preprocess_input(x)
    x = np.expand_dims(x, 0)
    
    # Predict
    try:
        logits = rack_type_model.predict(x, verbose=0)
        probs = tf.nn.softmax(logits).numpy().squeeze()
        idx = int(np.argmax(probs))
        return CLASS_NAMES[idx] if 0 <= idx < len(CLASS_NAMES) else "unknown"
    except Exception as e:
        print(f"[infer_rack_type] Error during prediction: {e}")
        return "enclosed"  # Fallback


def classify_ru_crop(crop_bgr, sp_model):
    res = sp_model.predict(source=crop_bgr, conf=CLS_CONF, verbose=False)[0]
    if not res.boxes or len(res.boxes) == 0: return "empty"
    confs = res.boxes.conf.cpu().numpy()
    cls_ids = res.boxes.cls.cpu().numpy().astype(int)
    best_i = int(np.argmax(confs))
    best_id = int(cls_ids[best_i])
    if 0 <= best_id < len(SWITCH_PATCH_NAMES):
        label = SWITCH_PATCH_NAMES[best_id]
        return "patch panel" if label.replace(
            "_", "").lower() == "patchpanel" else "switch"
    return "empty"


# ====================== PROCESS IMAGE ======================


def process_image(img_path: Path, ref_data, ann_dir, rack_type_model, ru_model, sp_model, feat_extractor, RT_W, RT_H):
    img = cv2.imread(str(img_path))
    if img is None: return None
    H, W = img.shape[:2]
    thick = max(2, int(round(min(H, W) * 0.003)))
    rack_type = infer_rack_type(img, rack_type_model, RT_W, RT_H)

    ru_res = ru_model.predict(source=img, conf=RU_CONF, verbose=False)[0]
    boxes = []
    if ru_res.boxes is not None and len(ru_res.boxes) > 0:
        boxes = [tuple(map(float, b)) for b in ru_res.boxes.xyxy.cpu().numpy()]
    boxes = sort_boxes_top_to_bottom(boxes)

    annotated = img.copy()
    unit_labels = []
    for i, (x1, y1, x2, y2) in enumerate(boxes, start=1):
        pad_x = PAD_PCT * (x2 - x1)
        pad_y = PAD_PCT * (y2 - y1)
        cx1 = _clip(x1 - pad_x, 0, W - 1)
        cy1 = _clip(y1 - pad_y, 0, H - 1)
        cx2 = _clip(x2 + pad_x, 0, W - 1)
        cy2 = _clip(y2 + pad_y, 0, H - 1)
        crop = img[int(cy1):int(cy2), int(cx1):int(cx2)]
        label = classify_ru_crop(crop, sp_model)
        unit_labels.append((i, label))
        draw_ru_label(annotated, (x1, y1, x2, y2), i, label, thick)

    ann_path = os.path.join(ann_dir, img_path.stem + "_annotated.png")
    cv2.imwrite(ann_path, annotated)

    # --- Extract features ---
    feat, _ = extract_feature(img_path, feat_extractor, RT_W, RT_H)

    # --- OCR vendor detection first ---
    vendor_ocr = detect_vendor_ocr(img_path)
    if vendor_ocr:
        second_name = vendor_ocr
        second_sim = "OCR"
    else:
        # Fallback: second-best reference match
        second_match = find_second_best_similar(feat, rack_type, ref_data)
        if second_match is not None:
            sim, r = second_match
            second_name = Path(r['path']).stem
            second_sim = sim
        else:
            second_name = None
            second_sim = None

    summary_lines = [f"{ordinal(i)} unit – {lbl}" for i, lbl in unit_labels
                     ] if unit_labels else ["no rack units detected"]

    return {
        "image_name": img_path.name,
        "rack_type": rack_type,
        "orig_uri": read_to_data_uri(img_path),
        "ann_uri": read_to_data_uri(ann_path),
        "summary_lines": summary_lines,
        "second_name": second_name,
        "second_sim": second_sim
    }


# ====================== HTML REPORT ======================


def build_html(sections):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    html = [
        "<html>", "<head>", "<meta charset='utf-8'>",
        "<title>Rack Units Report</title>",
        "<style>body{font-family:Arial,sans-serif;margin:24px;background:#f4f4f4;color:#222;}"
        + "h1{margin-bottom:16px;}" +
        "table{width:100%;border-collapse:collapse;}" +
        "th, td{border:1px solid #ccc;padding:12px;vertical-align:middle;text-align:center;}"
        + "th{background:#eee;}" +
        "td img{max-width:100%;max-height:200px;object-fit:contain;display:block;margin:auto;}"
        +
        "td .rack-type{font-weight:bold;font-size:16px;margin-bottom:8px;display:block;}"
        + "td .vendor{font-size:14px;color:#333;margin-top:4px;}" +
        "td.second-col{vertical-align:middle;text-align:center;}" +
        "ul{margin:0;padding-left:18px;text-align:left;}" +
        "</style></head><body>", f"<h1>Rack Units & Vendor Report</h1>",
        f"<p>Generated: {ts}</p>",
        "<table><tr><th>Original Image</th><th>Rack Type / Vendor Match</th><th>Annotated Units</th><th>Summary</th></tr>"
    ]

    for sec in sections:
        html.append("<tr>")
        # Original Image
        html.append(f"<td><img src='{sec['orig_uri']}' alt='original'></td>")

        # Rack type + vendor name only (no similarity score)
        second_name = sec["second_name"] if sec["second_name"] else "No match"
        html.append(
            f"<td class='second-col'>"
            f"<span class='rack-type'>{sec['rack_type'].upper()}</span>"
            f"<div class='vendor'>{second_name}</div>"
            f"</td>")

        # Annotated Units
        html.append(f"<td><img src='{sec['ann_uri']}' alt='annotated'></td>")

        # Summary
        html.append("<td><ul>")
        for line in sec["summary_lines"]:
            html.append(f"<li>{line}</li>")
        html.append("</ul></td></tr>")

    html.append("</table></body></html>")
    return "\n".join(html)


# ====================== MAIN ======================


def main():
    # Parse arguments
    parser = argparse.ArgumentParser(description="Rack Unit Classification and Report Generator")
    parser.add_argument("--input", "-i", type=str, default=None, help="Input folder containing rack images")
    parser.add_argument("--output", "-o", type=str, default=None, help="Output folder for results")
    args = parser.parse_args()
    
    # Configuration with defaults (matching other scripts' pattern)
    input_folder = Path(args.input) if args.input else Path("segmented_output/rack")
    output_folder = Path(args.output) if args.output else Path("Results")
    
    # Model paths (relative defaults)
    rack_type_keras = "Trained_Models/rack_classify.keras"
    rack_unit_model = "Trained_Models/rack_unit.pt"
    switch_patch_model = "Trained_Models/switch_patch.pt"
    
    # Reference directories
    ref_dirs = {
        "enclosed": Path("Refers_images/refer_rack/Enclosed_Rack"),
        "openframe": Path("Refers_images/refer_rack/OpenFrame_Rack"),
        "wall mounted": Path("Refers_images/refer_rack/WallMount_Rack"),
    }
    
    # Create output directories
    os.makedirs(output_folder, exist_ok=True)
    ann_dir = output_folder / "annotated"
    os.makedirs(ann_dir, exist_ok=True)
    
    html_path = output_folder / "1_rack_classification.html"
    cache_file = str(output_folder / "ref_features_cache.pkl")
    
    print(f"[1_rack_match] input_folder={input_folder}")
    print(f"[1_rack_match] output_folder={output_folder}")
    
    # Check if input directory exists
    if not input_folder.exists():
        print(f"[1_rack_match] Input directory does not exist: {input_folder}")
        print(f"[1_rack_match] Skipping rack classification - no images to process")
        # Create empty HTML report
        os.makedirs(output_folder, exist_ok=True)
        with open(html_path, 'w', encoding='utf-8') as f:
            f.write('<html><head><title>Rack Units Report</title></head><body>')
            f.write('<h1>Rack Units & Vendor Report</h1>')
            f.write('<p>No rack images found to process.</p>')
            f.write('</body></html>')
        print(f"Empty report saved to {html_path}")
        return
    
    # Load models
    print("Loading models...")
    rack_type_model, ru_model, sp_model, feat_extractor, RT_H, RT_W = load_models(
        rack_type_keras, rack_unit_model, switch_patch_model
    )
    
    # Load reference features
    print("Loading reference features...")
    ref_data = load_reference_features(cache_file, ref_dirs, feat_extractor, RT_W, RT_H)
    
    # Find input images
    images = [
        p for p in input_folder.glob("*") if p.suffix.lower() in IMG_EXTS
    ]
    if not images:
        print("No input images found.")
        return

    sections = []
    for img_path in images:
        sec = process_image(img_path, ref_data, str(ann_dir), rack_type_model, ru_model, sp_model, feat_extractor, RT_W, RT_H)
        if sec:
            sections.append(sec)
            print(f"{img_path.name} → type={sec['rack_type']} | " +
                  ", ".join(sec['summary_lines']))

    html = build_html(sections)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"\n✅ Done. Annotated images → {ann_dir}, HTML report → {html_path}")


if __name__ == "__main__":
    main()
