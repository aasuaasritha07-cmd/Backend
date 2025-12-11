import os
import re
import json
import shutil
import pandas as pd
from PIL import Image, ImageDraw
import torch
from torchvision import transforms, models
import torch.nn.functional as F
import base64
from io import BytesIO
import argparse

def boxes_overlap(port_box, parent_box):
    """
    Check if a port is properly contained within a parent device.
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
        draw = ImageDraw.Draw(img)
        draw.rectangle(scaled_bbox, outline="red", width=2)
    
    buffered = BytesIO()
    img.save(buffered, format="JPEG")
    img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{img_str}"

def main():
    parser = argparse.ArgumentParser(description="Port classification")
    parser.add_argument("--input", type=str, default=None, help="Input folder with empty port images")
    parser.add_argument("--output", type=str, default=None, help="Output folder for results")
    parser.add_argument("--segmented-output", type=str, default=None, help="Segmented output folder (parent of empty_port)")
    args = parser.parse_args()
    
    # Configuration with defaults
    image_folder = args.input if args.input else "segmented_output/empty_port"
    results_folder = args.output if args.output else "Results"
    html_path_simple = os.path.join(results_folder, "5_Ports_Results.html")
    
    # Determine segmented_output: if provided use it, else derive from input or use default
    if args.segmented_output:
        segmented_output = args.segmented_output
    elif args.input:
        # If input is like "jobs_output/job_xxx/output/empty_port", derive parent path
        segmented_output = os.path.dirname(args.input)
    else:
        segmented_output = "segmented_output"
    
    print(f"[4_port_match] image_folder={image_folder}")
    print(f"[4_port_match] html_path_simple={html_path_simple}")
    
    # Check if input directory exists
    if not os.path.exists(image_folder):
        print(f"[4_port_match] Input directory does not exist: {image_folder}")
        print(f"[4_port_match] Skipping port classification - no images to process")
        os.makedirs(os.path.dirname(html_path_simple), exist_ok=True)
        with open(html_path_simple, 'w', encoding='utf-8') as f:
            f.write('<html><head><title>Empty Port Classification</title></head><body>')
            f.write('<h1>Empty Port Classification Results</h1>')
            f.write('<p>No empty port images found to process.</p>')
            f.write('</body></html>')
        print(f"Empty report saved to {html_path_simple}")
        return

    # Define device and load model
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    class_names = [
        'BNC_Female', 'CX4', 'DC_BARREL', 'DISPLAYPORT', 'DVI', 'Ethernet', 'FC_APC_UPC', 'F_Type',
        'FireWire', 'GPON_OLT', 'GPON_SC_APC', 'HDMI_A', 'IEC_C13_C14', 'IEC_C15_C16',
        'IEC_C19_C20', 'IEC_C5_C6', 'IEC_C7_C8', 'LC_APC', 'LC_UPC', 'LSH_APC',
        'MICRO_HDMI_D', 'MINI_DISPLAY', 'MINI_HDMI_C', 'MTP_APC', 'MTP_UPC',
        'NEMA_5_15', 'NEMA_l6_30R', 'OSFP', 'PPS', 'PS_2', 'QSFP', 'QSFP_DD',
        'RF_Coax', 'RS_232', 'SC_APC', 'SC_UPC', 'SFP', 'SFP_DD', 'ST',
        'Stacking_ports', 'USB_2_B', 'USB_2_B_MICRO', 'USB_3_A', 'USB_3_B',
        'USB_3_B_MICRO', 'USB_A', 'USB_C', 'USB_MINI_B', 'VGA', 'XFP'
    ]
    num_classes = len(class_names)

    model = models.resnet50(weights=None)
    model.fc = torch.nn.Linear(model.fc.in_features, num_classes)
    model.load_state_dict(torch.load("Trained_Models/port_identify.pth", map_location=torch.device('cpu')))
    model = model.to(device)
    model.eval()

    transform = transforms.Compose([
        transforms.Resize((224, 224)),
        transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])

    def get_top_class(softmax_output):
        probabilities = F.softmax(softmax_output, dim=1).cpu().detach().numpy().flatten()
        top_idx = probabilities.argmax()
        return class_names[top_idx], probabilities[top_idx]

    def get_similarity(confidence):
        if confidence >= 0.75:
            return "High"
        elif confidence >= 0.5:
            return "Medium"
        else:
            return "Low"

    def get_parent_info(img_file):
        match = re.match(r'(\d+-\d+-[\w-]+)_empty_port_(\d+)', img_file)
        if not match:
            return "Unknown", "", "", None, None

        img_id = match.group(1)
        # Look for JSON in the output directory (parent of empty_port folder)
        output_dir = os.path.dirname(image_folder)
        json_path = os.path.join(output_dir, f"{img_id}_structured.json")
        
        # If not found there, search in the output directory for any matching structured JSON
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
                parent_type = None
                parent_id = None

                for port in data.get('empty_ports', []):
                    if port.get('segmented_filename') == port_file:
                        port_bbox = port.get('bbox')
                        parent_type = port.get('parent_type')
                        parent_id = port.get('parent_id')
                        break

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
                        for idx, parent in enumerate(data.get(parent_list, [])):
                            if parent.get('id') == parent_id:
                                lbl, name, seg_path, rel = build_return(parent, parent_type, idx)
                                return lbl, name, seg_path, rel, parent_type

                    validation_result = "Orphaned Port"

                    for switch_idx, switch in enumerate(data.get('switches', [])):
                        switch_bbox = switch.get('bbox')
                        if switch_bbox:
                            validation = boxes_overlap(port_bbox, switch_bbox)
                            if validation == "Valid":
                                lbl, name, seg_path, rel = build_return(switch, 'switch', switch_idx)
                                return lbl, name, seg_path, rel, 'switch'
                            elif validation != "Invalid Parent":
                                validation_result = validation

                    for panel_idx, panel in enumerate(data.get('patch_panels', [])):
                        panel_bbox = panel.get('bbox')
                        if panel_bbox:
                            validation = boxes_overlap(port_bbox, panel_bbox)
                            if validation == "Valid":
                                lbl, name, seg_path, rel = build_return(panel, 'patch_panel', panel_idx)
                                return lbl, name, seg_path, rel, 'patch_panel'
                            elif validation != "Invalid Parent":
                                validation_result = validation

                    return validation_result, "", "", None, None

        except Exception as e:
            print(f"Error loading structured JSON for {img_file}: {e}")
            return "Unknown", "", "", None, None

        return "Unknown", "", "", None, None

    # Load port descriptions
    description_excel_path = "Description_excel/Port_Descriptions.xlsx"
    df_descriptions = pd.read_excel(description_excel_path)
    description_map = dict(zip(df_descriptions['Port'], df_descriptions['Description']))

    # Load port->cable mapping
    port_cable_path = "Description_excel/Port-cable.xlsx"
    port_cable_map = {}
    try:
        df_cables = pd.read_excel(port_cable_path)
        col_port = None
        col_cable = None
        for c in df_cables.columns:
            low = c.strip().lower()
            if low in ("port", "port name", "port_name"):
                col_port = c
            if low in ("cable type", "cable", "cable_type", "type"):
                col_cable = c
        if col_port is None or col_cable is None:
            if len(df_cables.columns) >= 2:
                col_port = df_cables.columns[0]
                col_cable = df_cables.columns[1]
        if col_port and col_cable:
            port_cable_map = dict(zip(df_cables[col_port].astype(str).str.strip(), df_cables[col_cable].astype(str).str.strip()))
    except Exception as e:
        print(f"Warning: could not load port-cable mapping from {port_cable_path}: {e}")

    # Process images
    print("Processing port images and validating parent components...")
    results = []

    for filename in os.listdir(image_folder):
        if filename.lower().endswith(('.jpg', '.jpeg', '.png')):
            parent_label, parent_name, parent_seg_path, port_rel_bbox, parent_type = get_parent_info(filename)
            
            if not parent_type or parent_label.startswith("Port not contained") or parent_label == "Invalid Parent" or parent_label == "Orphaned Port":
                excluded_dir = os.path.join(segmented_output, "excluded_ports")
                os.makedirs(excluded_dir, exist_ok=True)
                try:
                    src_path = os.path.join(image_folder, filename)
                    dst_path = os.path.join(excluded_dir, filename)
                    shutil.copy2(src_path, dst_path)
                    print(f"Excluded port saved: {filename} - Reason: {parent_label}")
                except Exception as e:
                    print(f"Error saving excluded port {filename}: {e}")
                continue
                
            image_path = os.path.join(image_folder, filename)
            image = Image.open(image_path).convert('RGB')
            image_tensor = transform(image).unsqueeze(0).to(device)

            with torch.no_grad():
                logits = model(image_tensor)
                pred_class, confidence = get_top_class(logits)

            description = description_map.get(pred_class, "No description available")
            similarity = get_similarity(confidence)

            port_thumb = image_to_base64(image_path, max_size=(64, 64))

            parent_image = ""
            if parent_seg_path and port_rel_bbox:
                try:
                    parent_image = image_to_base64(parent_seg_path, bbox=port_rel_bbox, max_size=(256, 128), draw_bbox=False)
                except Exception as e:
                    print(f"Error creating parent thumbnail: {e}")

            parent_vendor, parent_model, parent_desc = "", "", ""
            panel_pred, panel_desc = "", ""
            if parent_seg_path and parent_type == 'switch':
                try:
                    rpt = os.path.join(results_folder, "2_switch_match.html")
                    if os.path.exists(rpt):
                        with open(rpt, 'r', encoding='utf-8') as f:
                            html_text = f.read()
                        fname = os.path.basename(parent_seg_path)
                        pattern = re.compile(r"<tr>.*?" + re.escape(fname) + r".*?</tr>", re.DOTALL)
                        m = pattern.search(html_text)
                        if m:
                            tr = m.group(0)
                            def extract_td_class(cname):
                                p = re.compile(rf"<td[^>]*class=\"{cname}\"[^>]*>(.*?)</td>", re.DOTALL)
                                mm = p.search(tr)
                                if mm:
                                    return re.sub(r"<[^>]+>", "", mm.group(1)).strip()
                                return ""
                            parent_vendor = extract_td_class('vendor')
                            parent_model = extract_td_class('model')
                            parent_desc = extract_td_class('desc')
                except Exception:
                    parent_vendor, parent_model, parent_desc = "", "", ""
            elif parent_seg_path and parent_type == 'patch_panel':
                try:
                    rpt = os.path.join(results_folder, "3_patchpanel_results.html")
                    if os.path.exists(rpt):
                        with open(rpt, 'r', encoding='utf-8') as f:
                            html_text = f.read()
                        fname = os.path.basename(parent_seg_path)
                        pattern = re.compile(r"<tr>.*?" + re.escape(fname) + r".*?</tr>", re.DOTALL)
                        m = pattern.search(html_text)
                        if m:
                            tr = m.group(0)
                            p = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL)
                            all_td = p.findall(tr)
                            if len(all_td) >= 3:
                                panel_pred = re.sub(r"<[^>]+>", "", all_td[1]).strip()
                                panel_desc = re.sub(r"<[^>]+>", "", all_td[2]).strip()
                except Exception:
                    panel_pred, panel_desc = "", ""

            results.append({
                'image_name': filename,
                'port_thumbnail': port_thumb,
                'predicted_class': pred_class,
                'description': description,
                'similarity': similarity,
                'parent_label': parent_label,
                'parent_name': parent_name,
                'parent_image': parent_image,
                'parent_vendor': parent_vendor,
                'parent_model': parent_model,
                'parent_desc': parent_desc,
                'panel_pred': panel_pred,
                'panel_desc': panel_desc,
                'parent_type': parent_type
            })

    # Generate HTML output
    os.makedirs(os.path.dirname(html_path_simple), exist_ok=True)

    simple_html = """
<html>
<head>
    <title>Empty Port Classification Summary</title>
    <style>
        body { font-family: Arial, sans-serif; margin: 20px; background: #f8f9fa; }
        h2 { text-align: center; color: #343a40; margin-bottom: 30px; }
        table { border-collapse: collapse; margin: auto; width: 95%; background: #fff; box-shadow: 0 2px 8px rgba(0,0,0,0.1); }
        th { background: #343a40; color: #fff; padding: 12px; text-align: center; }
        td { border: 1px solid #ddd; padding: 12px; vertical-align: middle; text-align: center; }
        tr:nth-child(even) { background: #f8f9fa; }
        tr:hover { background: #e9ecef; }
        .port-thumb { max-width: 64px; max-height: 64px; border-radius: 4px; }
        .parent-device { max-width: 256px; max-height: 128px; border-radius: 4px; margin-bottom: 4px; }
        td.parent-col { box-shadow: none; background: transparent; border: 1px solid #ddd !important; }
        .High { color: #28a745; }
        .Medium { color: #ffc107; }
        .Low { color: #dc3545; }
    </style>
</head>
<body>
<h2>EMPTY PORT IDENTIFICATION AND LOCATION</h2>
<table>
<tr>
    <th style="width:100px;">Port Image</th>
    <th>Predicted Class</th>
    <th>Expected Cable</th>
    <th>Description</th>
    <th style="width:300px;">Parent Device</th>
    <th>Device Vendor / Model</th>
    <th>Component Description</th>
</tr>
"""

    for result in results:
        pred_class = result['predicted_class']
        description = result['description']
        
        parent_html = ""
        if result['parent_image']:
            parent_html = f'<div style="display:flex;justify-content:center;align-items:center;"><img src="{result["parent_image"]}" class="parent-device" alt="Parent device"></div>'
        else:
            parent_html = "<div></div>"

        expected_cable = port_cable_map.get(pred_class, "")

        simple_html += f"""
<tr>
    <td><img src="{result['port_thumbnail']}" class="port-thumb" alt="Port"></td>
    <td>{pred_class}</td>
    <td>{expected_cable}</td>
    <td>{description}</td>
    <td class="parent-col">{parent_html}</td>
    <td>{('<b>SWITCH</b><br>' + result['parent_vendor'] + ' - ' + result['parent_model'] if result['parent_type']=='switch' else '<b>PATCH PANEL</b><br>containing ' + result['panel_pred'] + ' Ports') if result['parent_type'] else 'N/A'}</td>
    <td>{result['parent_desc'] if result['parent_type']=='switch' else result['panel_desc'] if result['parent_type']=='patch_panel' else 'N/A'}</td>
</tr>
"""

    simple_html += "</table></body></html>"

    with open(html_path_simple, "w", encoding="utf-8") as f:
        f.write(simple_html)

    print(f"HTML file saved to: {html_path_simple}")

if __name__ == "__main__":
    main()
