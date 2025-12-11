import os
import torch
import torch.nn as nn
from torchvision import transforms, models
from PIL import Image
import base64
from io import BytesIO
import torch.nn.functional as F
import pandas as pd
import argparse

def image_to_base64(img_path, max_size=(128, 128)):
    img = Image.open(img_path).convert("RGB")
    img.thumbnail(max_size)
    buffered = BytesIO()
    img.save(buffered, format="JPEG")
    img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{img_str}"

def main():
    parser = argparse.ArgumentParser(description="Cable classification")
    parser.add_argument("--input", type=str, default=None, help="Input folder with cable images")
    parser.add_argument("--output", type=str, default=None, help="Output folder for results")
    args = parser.parse_args()
    
    # Configuration with defaults
    image_folder = args.input if args.input else r"segmented_output/cables"
    html_out = os.path.join(args.output, "4_cable_classification.html") if args.output else r"Results/4_cable_classification.html"
    
    print(f"[5_cable_match] image_folder={image_folder}")
    print(f"[5_cable_match] html_out={html_out}")
    
    # Check if input directory exists
    if not os.path.exists(image_folder):
        print(f"[5_cable_match] Input directory does not exist: {image_folder}")
        print(f"[5_cable_match] Skipping cable classification - no images to process")
        os.makedirs(os.path.dirname(html_out), exist_ok=True)
        with open(html_out, 'w', encoding='utf-8') as f:
            f.write('<html><head><title>Cable Classification Report</title></head><body>')
            f.write('<h2>Cable Classification Report</h2>')
            f.write('<p>No cable images found to process.</p>')
            f.write('</body></html>')
        print(f"Empty report saved to {html_out}")
        return

    # Load Model 1
    checkpoint1 = torch.load(r"Trained_Models/cable_prior.pth", map_location="cpu")
    state_dict1 = checkpoint1["model_state_dict"]
    class_names_model1 = checkpoint1["class_names"]

    num_classes_model1 = len(class_names_model1)
    model1 = models.resnet50(weights=None)
    model1.fc = nn.Linear(model1.fc.in_features, num_classes_model1)
    model1.load_state_dict(state_dict1)
    model1.eval()

    # Load Model 2
    checkpoint2 = torch.load(r"Trained_Models/cable_medium.pth", map_location="cpu")
    state_dict2 = checkpoint2["model_state_dict"]
    class_names_model2 = checkpoint2["class_names"]

    num_classes_model2 = state_dict2["fc.weight"].shape[0]
    base_model2 = models.resnet50(weights=None)
    base_model2.fc = nn.Linear(base_model2.fc.in_features, num_classes_model2)
    base_model2.load_state_dict(state_dict2)
    model2 = base_model2
    model2.eval()

    # Preprocess function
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

        with torch.no_grad():
            outputs2 = model2(input_tensor)
            probs2 = F.softmax(outputs2, dim=1)
            conf2, pred2 = torch.max(probs2, 1)
            label2 = class_names_model2[pred2.item()]
            score2 = conf2.item()

        final = label1 if label1 == label2 else label1
        return final, label1, score1, label2, score2

    # Load Excel with cable info
    cable_info_df = pd.read_excel(r"Description_excel/Cable_Description.xlsx")
    cable_info_dict = cable_info_df.set_index("Cable_Name").to_dict(orient="index")

    # Run Batch
    rows = []
    for img_file in os.listdir(image_folder):
        if img_file.lower().endswith((".png", ".jpg", ".jpeg")):
            img_path = os.path.join(image_folder, img_file)
            final, label1, score1, label2, score2 = predict(img_path)
            img_b64 = image_to_base64(img_path)

            info = cable_info_dict.get(final, {
                "Cable_Type": "N/A",
                "Usage": "N/A",
                "Key_Features": "N/A",
                "Description": "N/A"
            })

            rows.append((img_file, img_b64, final, info["Cable_Type"], info["Usage"], info["Key_Features"], info["Description"]))

    # Generate HTML Report
    os.makedirs(os.path.dirname(html_out), exist_ok=True)
    
    html = """
<html>
<head>
    <style>
body { font-family: "Times New Roman", Times, serif; }
table { border-collapse: collapse; width: 100%; }
th, td { 
    border: 1px solid black; 
    padding: 8px; 
    text-align: center;
    vertical-align: middle;
}
th { background-color: #f2f2f2; }
img { max-width: 128px; max-height: 128px; }
.final { 
    color: green; 
    font-style: italic; 
    font-weight: bold; 
    font-size: 18px; 
}
.info { 
    max-width: 250px;
    white-space: normal;
    word-wrap: break-word;
    text-align: center;
}
    </style>
</head>
<body>
    <h2>Cable Classification Report</h2>
    <table>
        <tr>
            <th>Image</th>
            <th>Final Prediction</th>
            <th>Cable Type</th>
            <th>Usage</th>
            <th>Key Features</th>
            <th>Description</th>
        </tr>
"""
    for img_file, img_b64, final, ctype, usage, features, desc in rows:
        html += f"""
        <tr>
            <td><img src="{img_b64}" alt="{img_file}"></td>
            <td class="final">{final}</td>
            <td>{ctype}</td>
            <td>{usage}</td>
            <td>{features}</td>
            <td class="info">{desc}</td>
        </tr>
    """
    html += """
    </table>
</body>
</html>
"""

    with open(html_out, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"Report generated: {html_out}")

if __name__ == "__main__":
    main()
