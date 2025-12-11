import os
import re
import json
import shutil
import torch
import torch.nn as nn
from torchvision import transforms, models
from PIL import Image
import base64
from io import BytesIO
import torch.nn.functional as F
import pandas as pd
import difflib
import argparse

# Small helper to check bbox overlap (IoU-based). This mirrors logic in the segmentation script.
def boxes_overlap(port_box, parent_box):
    """
    Check if a port is properly contained within a parent device.
    A port must be fully or almost fully inside its parent device.
    """
    port_area = (port_box[2] - port_box[0]) * (port_box[3] - port_box[1])

    xi1 = max(port_box[0], parent_box[0])
    yi1 = max(port_box[1], parent_box[1])
    xi2 = min(port_box[2], parent_box[2])
    yi2 = min(port_box[3], parent_box[3])

    if xi2 <= xi1 or yi2 <= yi1:
        return "Invalid Parent"

    inter_area = (xi2 - xi1) * (yi2 - yi1)
    port_coverage = inter_area / port_area

    if port_coverage < 0.85:
        return "Port not contained within any device"

    port_center_x = (port_box[0] + port_box[2]) / 2
    port_center_y = (port_box[1] + port_box[3]) / 2
    if not (parent_box[0] <= port_center_x <= parent_box[2] and 
            parent_box[1] <= port_center_y <= parent_box[3]):
        return "Port not contained within any device"

    parent_height = parent_box[3] - parent_box[1]
    rel_y = (port_box[3] - parent_box[1]) / parent_height
    if rel_y > 0.95:
        return "Port not contained within any device"

    return "Valid"

def normalize_key(s):
    s = s.replace("_", " ").replace("-", " ")
    s = re.sub(r'\s+', ' ', s)
    return s.strip().lower()

def find_port_info(norm_label, ports_lookup, cutoff=0.6):
    if norm_label in ports_lookup:
        return ports_lookup[norm_label], norm_label, False
    keys = list(ports_lookup.keys())
    matches = difflib.get_close_matches(norm_label, keys, n=1, cutoff=cutoff)
    if matches:
        matched = matches[0]
        return ports_lookup[matched], matched, True
    return {"Port 1": "N/A", "Port 2": "N/A", "Port Description": "N/A"}, None, False

def image_to_base64(img_path, bbox=None, max_size=(128, 128), draw_bbox=False):
    img = Image.open(img_path).convert("RGB")
    img.thumbnail(max_size)

    if bbox is not None and draw_bbox:
        orig_size = Image.open(img_path).size
        scale_x = img.size[0] / orig_size[0]
        scale_y = img.size[1] / orig_size[1]
        scaled_bbox = [
            int(bbox[0] * scale_x), 
            int(bbox[1] * scale_y),
            int(bbox[2] * scale_x), 
            int(bbox[3] * scale_y)
        ]
        from PIL import ImageDraw
        draw = ImageDraw.Draw(img)
        draw.rectangle(scaled_bbox, outline="red", width=2)

    buffered = BytesIO()
    img.save(buffered, format="JPEG")
    img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{img_str}"

def main():
    parser = argparse.ArgumentParser(description="Connected port classification")
    parser.add_argument("--input", type=str, default=None, help="Input folder with connected port images")
    parser.add_argument("--output", type=str, default=None, help="Output folder for results")
    parser.add_argument("--segmented-output", type=str, default=None, help="Segmented output folder (parent of connected_port)")
    args = parser.parse_args()

    # Configuration with defaults
    image_folder = args.input if args.input else 'segmented_output/connected_port'
    results_folder = args.output if args.output else 'Results'
    html_out = os.path.join(results_folder, "5_connected_port_classification.html")
    
    # Determine segmented_output: if provided use it, else derive from input or use default
    if args.segmented_output:
        segmented_output = args.segmented_output
    elif args.input:
        # If input is like "jobs_output/job_xxx/output/connected_port", derive parent path
        segmented_output = os.path.dirname(args.input)
    else:
        segmented_output = 'segmented_output'

    print(f"[4_1_conneted_port_match] image_folder={image_folder}")
    print(f"[4_1_conneted_port_match] html_out={html_out}")

    # Check if input directory exists
    if not os.path.exists(image_folder):
        print(f"[4_1_conneted_port_match] Input directory does not exist: {image_folder}")
        print(f"[4_1_conneted_port_match] Skipping connected port classification - no images to process")
        os.makedirs(os.path.dirname(html_out), exist_ok=True)
        with open(html_out, 'w', encoding='utf-8') as f:
            f.write('<html><head><title>Connected Port Classification</title></head><body>')
            f.write('<h1>Connected Port Classification Results</h1>')
            f.write('<p>No connected port images found to process.</p>')
            f.write('</body></html>')
        print(f"Empty report saved to {html_out}")
        return

    # Load models
    print("Loading models...")
    checkpoint1 = torch.load(r"Trained_Models/cable_prior.pth", map_location="cpu")
    state_dict1 = checkpoint1["model_state_dict"]
    class_names_model1 = checkpoint1["class_names"]

    num_classes_model1 = len(class_names_model1)
    model1 = models.resnet50(weights=None)
    model1.fc = nn.Linear(model1.fc.in_features, num_classes_model1)
    model1.load_state_dict(state_dict1)
    model1.eval()

    checkpoint2 = torch.load(r"Trained_Models/cable_medium.pth", map_location="cpu")
    state_dict2 = checkpoint2["model_state_dict"]
    class_names_model2 = checkpoint2["class_names"]

    num_classes_model2 = state_dict2["fc.weight"].shape[0]
    base_model2 = models.resnet50(weights=None)
    base_model2.fc = nn.Linear(base_model2.fc.in_features, num_classes_model2)
    base_model2.load_state_dict(state_dict2)
    model2 = base_model2
    model2.eval()

    transform = transforms.Compose([
        transforms.Resize((224, 224)),
        transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])
    ])

    def preprocess(img_path):
        img = Image.open(img_path).convert("RGB")
        return transform(img).unsqueeze(0)

    def predict(img_path):
        input_tensor = preprocess(img_path)
        with torch.no_grad():
            outputs1 = model1(input_tensor)
            probs1 = F.softmax(outputs1, dim=1)
            conf1, pred1 = torch.max(probs1, 1)
            label1 = class_names_model1[pred1.item()]
            score1 = conf1.item()

            outputs2 = model2(input_tensor)
            probs2 = F.softmax(outputs2, dim=1)
            conf2, pred2 = torch.max(probs2, 1)
            label2 = class_names_model2[pred2.item()]
            score2 = conf2.item()

        final = label2 if score2 > score1 else label1
        return final, label1, score1, label2, score2

    # Load Excel files
    cable_info_df = pd.read_excel(r"Description_excel/Cable_Description.xlsx")
    cable_info_dict = cable_info_df.set_index("Cable_Name").to_dict(orient="index")

    ports_df = pd.read_excel(r"Description_excel/cables-ports.xlsx")
    ports_df.columns = ports_df.columns.str.strip()
    ports_dict = ports_df.set_index("Cable").to_dict(orient="index")
    ports_dict_norm = {normalize_key(k): v for k, v in ports_dict.items()}

    # Load rack hierarchy
    try:
        with open(os.path.join(segmented_output, "rack_hierarchy.json"), 'r') as f:
            rack_hierarchy = json.load(f)
    except:
        rack_hierarchy = {}

    def load_structured_json(image_name, output_dir):
        """Load the structured JSON for validation"""
        try:
            base_name = image_name.split('_connected_port_')[0]
            # Look for JSON in the output directory (parent of connected_port folder)
            parent_dir = os.path.dirname(output_dir)
            json_path = os.path.join(parent_dir, f"{base_name}_structured.json")
            
            # If not found, search for any matching structured JSON in parent directory
            if not os.path.exists(json_path):
                for f in os.listdir(parent_dir):
                    if f.endswith("_structured.json") and base_name in f:
                        json_path = os.path.join(parent_dir, f)
                        break
            
            with open(json_path, 'r') as f:
                return json.load(f)
        except Exception as e:
            print(f"Error loading structured JSON for {image_name}: {e}")
            return None

    def get_switch_info(img_file):
        match = re.match(r'(\d+-\d+-[\w-]+)_connected_port_(\d+)', img_file)
        if not match:
            return "Orphaned Port", "No parent component found", "", None, None

        img_id = match.group(1)
        # Look for JSON in the output directory (parent of image_folder)
        output_dir = os.path.dirname(image_folder)
        json_path = os.path.join(output_dir, f"{img_id}_structured.json")
        
        # If not found, search for any matching structured JSON
        if not os.path.exists(json_path):
            try:
                for f in os.listdir(output_dir):
                    if f.endswith("_structured.json") and img_id in f:
                        json_path = os.path.join(output_dir, f)
                        break
            except:
                pass
        
        try:
            with open(json_path, 'r') as f:
                data = json.load(f)

                port_file = img_file
                port_bbox = None
                found_port = False

                for port in data.get('connected_ports', []) + data.get('empty_ports', []):
                    if port.get('segmented_filename') == port_file:
                        port_bbox = port.get('bbox')
                        parent_type = port.get('parent_type')
                        parent_id = port.get('parent_id')
                        found_port = True
                        break

                if not found_port:
                    return "Orphaned Port", "Port not found in structured data", "", None, None

                if port_bbox:
                    def build_return(parent, ptype, idx):
                        label = f"{('Switch' if ptype=='switch' else 'Patch Panel')} {idx+1}"
                        name = parent.get('name') or parent.get('segmented_filename') or parent.get('id')
                        seg_fname = parent.get('segmented_filename')
                        folder = 'switch' if ptype == 'switch' else 'patch_panel'
                        seg_path = os.path.join(segmented_output, folder, seg_fname) if seg_fname else ''
                        parent_bbox = parent.get('bbox', [0,0,0,0])
                        relative_bbox = [
                            port_bbox[0] - parent_bbox[0],
                            port_bbox[1] - parent_bbox[1],
                            port_bbox[2] - parent_bbox[0],
                            port_bbox[3] - parent_bbox[1]
                        ]
                        return label, name, seg_path, relative_bbox

                    if parent_type and parent_id:
                        parent_list = 'switches' if parent_type == 'switch' else 'patch_panels'
                        parent_found = False
                        for idx, parent in enumerate(data.get(parent_list, [])):
                            if parent.get('id') == parent_id:
                                parent_found = True
                                lbl, name, seg_path, rel = build_return(parent, parent_type, idx)
                                return lbl, name, seg_path, rel, parent_type

                        if not parent_found:
                            return "Invalid Parent", f"Parent {parent_type} {parent_id} not found", "", None, None

                    validation_result = "Orphaned Port"

                    for switch_idx, switch in enumerate(data.get('switches', [])):
                        switch_bbox = switch.get('bbox')
                        validation = boxes_overlap(port_bbox, switch_bbox)
                        if validation == "Valid":
                            lbl, name, seg_path, rel = build_return(switch, 'switch', switch_idx)
                            return lbl, name, seg_path, rel, 'switch'
                        elif validation != "Invalid Parent":
                            validation_result = validation

                    for panel_idx, panel in enumerate(data.get('patch_panels', [])):
                        panel_bbox = panel.get('bbox')
                        validation = boxes_overlap(port_bbox, panel_bbox)
                        if validation == "Valid":
                            lbl, name, seg_path, rel = build_return(panel, 'patch_panel', panel_idx)
                            return lbl, name, seg_path, rel, 'patch_panel'
                        elif validation != "Invalid Parent":
                            validation_result = validation

                    return validation_result, "Port not contained within any device", "", None, None

        except Exception as e:
            print(f"Error loading structured JSON for {img_file}: {e}")
            return "Error", f"Failed to process port: {str(e)}", "", None, None

        return "Orphaned Port", "Missing structured data", "", None, None

    def get_switch_meta_from_report(seg_path):
        try:
            rpt_path = os.path.join(results_folder, "2_switch_match.html")
            if not os.path.exists(rpt_path):
                return "", "", ""

            fname = os.path.basename(seg_path)
            with open(rpt_path, "r", encoding="utf-8") as f:
                html_text = f.read()

            pattern = re.compile(r"<tr>.*?" + re.escape(fname) + r".*?</tr>", re.DOTALL)
            m = pattern.search(html_text)
            if not m:
                return "", "", ""

            tr = m.group(0)

            def extract_td(classname):
                p = re.compile(rf"<td[^>]*class=\"{classname}\"[^>]*>(.*?)</td>", re.DOTALL)
                mm = p.search(tr)
                if not mm:
                    return ""
                txt = mm.group(1)
                txt = re.sub(r"<[^>]+>", "", txt)
                return txt.strip()

            vendor = extract_td('vendor')
            model = extract_td('model')
            desc = extract_td('desc')
            return vendor, model, desc
        except Exception:
            return "", "", ""

    def get_panel_meta_from_report(seg_path):
        try:
            rpt_path = os.path.join(results_folder, "3_patchpanel_results.html")
            if not os.path.exists(rpt_path):
                return "", ""

            fname = os.path.basename(seg_path)
            with open(rpt_path, "r", encoding="utf-8") as f:
                html_text = f.read()

            pattern = re.compile(r"<tr>.*?" + re.escape(fname) + r".*?</tr>", re.DOTALL)
            m = pattern.search(html_text)
            if not m:
                return "", ""

            tr = m.group(0)

            def extract_nth_td(n):
                p = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL)
                all_td = p.findall(tr)
                if len(all_td) >= n:
                    txt = re.sub(r"<[^>]+>", "", all_td[n-1])
                    return txt.strip()
                return ""

            predicted = extract_nth_td(2)
            desc = extract_nth_td(3)
            return predicted, desc
        except Exception:
            return "", ""

    # Process images
    rows = []
    unmatched = set()
    excluded_ports = []
    excluded_folder = os.path.join(segmented_output, "excluded_ports")
    os.makedirs(excluded_folder, exist_ok=True)
    
    image_files = [os.path.join(image_folder, f) for f in os.listdir(image_folder) if f.lower().endswith((".png", ".jpg", ".jpeg"))]

    print("Processing connected port images and validating parent components...")
    for img_file in image_files:
        img_name = os.path.basename(img_file)

        # Load structured JSON to validate parent component
        structured_data = load_structured_json(img_name, image_folder)
        
        if structured_data is None:
            excluded_ports.append({
                'filename': img_name,
                'reason': "Failed to load structured JSON"
            })
            src_path = img_file
            dst_path = os.path.join(excluded_folder, img_name)
            shutil.copy2(src_path, dst_path)
            continue

        parent_label, parent_name, parent_seg_path, port_rel_bbox, parent_type = get_switch_info(img_name)

        if not parent_type or parent_label.startswith("Port not contained") or parent_label == "Invalid Parent" or parent_label == "Orphaned Port":
            excluded_ports.append({
                'filename': img_name,
                'reason': parent_label
            })
            src_path = img_file
            dst_path = os.path.join(excluded_folder, img_name)
            shutil.copy2(src_path, dst_path)
            continue

        img_path = img_file
        final, label1, score1, label2, score2 = predict(img_path)
        img_b64 = image_to_base64(img_path)

        info = cable_info_dict.get(final, {
            "Cable_Type": "N/A",
            "Usage": "N/A",
            "Key_Features": "N/A",
            "Description": "N/A"
        })

        norm_final = normalize_key(final)
        port_info, matched_key, used_fuzzy = find_port_info(norm_final, ports_dict_norm)
        if matched_key is None:
            unmatched.add(final)

        switch_label, switch_name, switch_seg_path, port_relative_bbox, parent_type = get_switch_info(img_name)
        port_thumb = image_to_base64(img_path, max_size=(64, 64))

        switch_image = ""
        if switch_seg_path and port_relative_bbox:
            try:
                switch_image = image_to_base64(switch_seg_path, bbox=port_relative_bbox, max_size=(256, 128), draw_bbox=False)
            except Exception as e:
                print(f"Error creating switch thumbnail: {e}")
                switch_image = ""

        sw_vendor, sw_model, sw_desc = "", "", ""
        panel_pred, panel_desc = "", ""
        if switch_seg_path and parent_type == 'switch':
            try:
                sw_vendor, sw_model, sw_desc = get_switch_meta_from_report(switch_seg_path)
            except Exception:
                sw_vendor, sw_model, sw_desc = "", "", ""
        elif switch_seg_path and parent_type == 'patch_panel':
            try:
                panel_pred, panel_desc = get_panel_meta_from_report(switch_seg_path)
            except Exception:
                panel_pred, panel_desc = "", ""

        rows.append((
            img_file, final,
            f"{info.get('Cable_Type','N/A')} | {info.get('Key_Features','N/A')}",
            info.get('Description','N/A'),
            info.get('Usage','N/A'),
            port_info.get("Port 1","N/A"),
            (port_info.get("Port Description","N/A") + (f" (matched to: {matched_key})" if used_fuzzy and matched_key else "")),
            port_info.get("Port 2","N/A"),
            switch_label,
            switch_name,
            switch_image,
            sw_vendor, sw_model, sw_desc,
            panel_pred, panel_desc,
            parent_type,
            port_thumb
        ))

    if excluded_ports:
        excluded_info_path = os.path.join(excluded_folder, "excluded_ports_info.json")
        with open(excluded_info_path, 'w') as f:
            json.dump(excluded_ports, f, indent=2)

    # Generate HTML
    os.makedirs(os.path.dirname(html_out), exist_ok=True)

    html = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Connected Port Classification</title>
    <style>
        body { font-family: "Times New Roman", Times, serif; margin: 0; padding: 20px; }
        .container { width: 95%; margin: 0 auto; overflow-x: auto; }
        table { border-collapse: collapse; width: 100%; table-layout: fixed; min-width: 800px; margin-bottom: 20px; }
        th, td { border: 1px solid black; padding: 8px; text-align: center; vertical-align: middle; word-wrap: break-word; max-width: 200px; }
        th { background-color: #f2f2f2; position: sticky; top: 0; z-index: 1; }
        img { max-width: 128px; max-height: 128px; object-fit: contain; }
        .cable { color: green; font-style: italic; font-weight: bold; font-size: 16px; }
        .info { max-width: 200px; white-space: normal; word-wrap: break-word; text-align: left; font-size: 14px; }
        .switch { color: blue; font-weight: bold; }
        h2 { text-align: center; color: #333; margin-bottom: 20px; }
    </style>
</head>
<body>
<div class="container">
<h2>Connected Port Classification Results</h2>
<table>
<tr>
    <th>Port</th>
    <th>Cable</th>
    <th>Cable Features</th>
    <th>Cable Description</th>
    <th>Usage</th>
    <th>Port</th>
    <th>Port Description</th>
    <th>Another Port Expected</th>
    <th>Parent Device</th>
</tr>
"""

    for row in rows:
        (img_file, final, cable_features, cable_desc, usage, port1, port_desc, port2,
         switch_label, switch_name, switch_image, sw_vendor, sw_model, sw_desc,
         panel_pred, panel_desc, parent_type, port_thumb) = row

        switch_html = ""
        if switch_image:
            switch_html = f'<img src="{switch_image}" style="max-width:140px;max-height:96px;">'
        if switch_label:
            switch_html += f'<br><span class="switch">{switch_label}</span>'

        html += f"""
<tr>
    <td><img src="{port_thumb}" style="max-width:64px;max-height:64px;"></td>
    <td class="cable">{final}</td>
    <td class="info">{cable_features}</td>
    <td class="info">{cable_desc}</td>
    <td class="info">{usage}</td>
    <td>{port1}</td>
    <td class="info">{port_desc}</td>
    <td>{port2}</td>
    <td class="switch">{switch_html}</td>
</tr>
"""

    html += "</table></div></body></html>"

    with open(html_out, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"Report generated: {html_out}")

if __name__ == "__main__":
    main()