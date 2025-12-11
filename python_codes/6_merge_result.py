import os
import sys
import argparse
from io import BytesIO
from playwright.sync_api import sync_playwright
from PyPDF2 import PdfMerger

def main():
    # Parse command-line arguments
    parser = argparse.ArgumentParser(description="Merge HTML reports to PDF")
    parser.add_argument("--input", type=str, default=None, help="Input folder with HTML files")
    parser.add_argument("--output", type=str, default=None, help="Output PDF path")
    args, _ = parser.parse_known_args()

    # Default paths
    html_folder = r"Results"
    final_pdf_path = r"Results/Merged_Result.pdf"

    # Override if arguments provided
    if args.input:
        html_folder = args.input
    if args.output:
        final_pdf_path = args.output

    print(f"[6_merge_result] html_folder={html_folder}")
    print(f"[6_merge_result] final_pdf_path={final_pdf_path}")

    # Check if input folder exists
    if not os.path.exists(html_folder):
        print(f"[6_merge_result] Input folder does not exist: {html_folder}")
        print(f"[6_merge_result] No HTML files to merge")
        return

    # Create output directory if it doesn't exist
    os.makedirs(os.path.dirname(final_pdf_path), exist_ok=True)

    # Get all HTML files
    html_files = [f for f in os.listdir(html_folder) if f.endswith(".html")]
    html_files.sort()

    if not html_files:
        print(f"[6_merge_result] No HTML files found in {html_folder}")
        return

    pdf_streams = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2000, "height": 1200})

        for html_file in html_files:
            html_path = os.path.join(html_folder, html_file)
            file_url = f"file:///{html_path.replace(os.sep, '/')}"
            page.goto(file_url, wait_until="networkidle")
            page.emulate_media(media="print")
            try:
                page.evaluate("""
                () => {
                    document.documentElement.style.width = '2000px';
                    document.body.style.width = '2000px';
                    const containers = document.getElementsByClassName('container');
                    for (const c of containers) { c.style.overflow = 'visible'; c.style.width='2000px'; }
                    const tables = document.getElementsByTagName('table');
                    for (const t of tables) { t.style.tableLayout = 'auto'; t.style.width='2000px'; }
                }
                """)
            except Exception:
                pass

            pdf_bytes = page.pdf(width="420mm", height="297mm", print_background=True, prefer_css_page_size=False)
            pdf_streams.append(BytesIO(pdf_bytes))
            print(f"Converted {html_file} to PDF in memory")

        browser.close()

    # Merge PDFs in memory
    merger = PdfMerger()
    for pdf_stream in pdf_streams:
        merger.append(pdf_stream)

    with open(final_pdf_path, "wb") as f_out:
        merger.write(f_out)

    merger.close()
    print(f"All PDFs merged into {final_pdf_path}")

if __name__ == "__main__":
    main()
