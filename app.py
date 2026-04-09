import os
import fitz  # PyMuPDF
from flask import Flask, render_template, request, redirect, url_for, send_from_directory
from werkzeug.utils import secure_filename
import html
import uuid
import sqlite3

DATABASE = 'fingerprints.db'

def get_db():
    conn = sqlite3.connect(DATABASE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_db() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS signatures (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                raw_xml TEXT,
                text_signature TEXT,
                struct_signature TEXT,
                visual_signature TEXT,
                page_number INTEGER DEFAULT 1,
                x0 REAL,
                y0 REAL,
                x1 REAL,
                y1 REAL
            )
        ''')
        
        # Safely upgrade existing schema for new columns
        for col_sql in [
            "ALTER TABLE signatures ADD COLUMN visual_signature TEXT",
            "ALTER TABLE signatures ADD COLUMN raw_xml TEXT",
            "ALTER TABLE signatures ADD COLUMN page_number INTEGER DEFAULT 1",
        ]:
            try:
                conn.execute(col_sql)
            except sqlite3.OperationalError:
                pass  # Column likely already exists
            
init_db()

app = Flask(__name__)
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 100MB max limit

# Ensure upload dir exists
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() == 'pdf'

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/upload', methods=['POST'])
def upload_file():
    if 'file' not in request.files:
        return redirect(request.url)
    file = request.files['file']
    if file.filename == '':
        return redirect(request.url)
    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
        return redirect(url_for('view_file', filename=filename))
    return "Invalid file type. Please upload a PDF.", 400

@app.route('/view/<filename>')
def view_file(filename):
    return render_template('viewer.html', filename=filename)

@app.route('/uploads/<filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

@app.route('/api/extract_xml', methods=['POST'])
def extract_xml():
    filename = request.form.get('filename')
    page_number = int(request.form.get('page_number', 1))
    include_vectors = request.form.get('include_vectors') == 'true'
    
    # Coordinates in PDF points (pt)
    try:
        x0 = float(request.form.get('x0', 0))
        y0 = float(request.form.get('y0', 0))
        x1 = float(request.form.get('x1', 0))
        y1 = float(request.form.get('y1', 0))
    except ValueError:
        return "Invalid coordinates", 400

    filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    if not os.path.exists(filepath):
        return "File not found", 404

    try:
        doc = fitz.open(filepath)
        page = doc[page_number - 1]  # PyMuPDF is 0-indexed
        
        import xml.etree.ElementTree as ET
        
        # Invert Y-axis since PDF.js has bottom-left origin and PyMuPDF has top-left origin
        page_height = page.rect.height
        py_y0 = page_height - y1
        py_y1 = page_height - y0
        
        user_bbox_rect = fitz.Rect(x0, py_y0, x1, py_y1)
        
        box_w = max(0.1, x1 - x0)
        box_h = max(0.1, py_y1 - py_y0)
        
        root = ET.Element('selection', {'width': str(round(box_w, 1)), 'height': str(round(box_h, 1))})
        
        # Helper for scale normalization: map onto a 50x50 grid (2% intervals) for precise yet jitter-tolerant fingerprinting
        GRID_PCT = 2.0
        
        def norm_x(val):
            pct = ((val - user_bbox_rect.x0) / box_w) * 100
            pct = max(0, min(100, pct))
            return str(int(round(pct / GRID_PCT) * GRID_PCT))
        
        def norm_y(val):
            pct = ((val - user_bbox_rect.y0) / box_h) * 100
            pct = max(0, min(100, pct))
            return str(int(round(pct / GRID_PCT) * GRID_PCT))

        # Get text using dict clip
        text_data = page.get_text("dict", clip=user_bbox_rect)
        for block in text_data.get('blocks', []):
            if block['type'] == 0:
                for line in block['lines']:
                    for span in line['spans']:
                        text = span['text'].strip()
                        if text:
                            b = span['bbox']
                            nx0, ny0 = norm_x(b[0]), norm_y(b[1])
                            nx1, ny1 = norm_x(b[2]), norm_y(b[3])
                            
                            t_el = ET.SubElement(root, 'text')
                            t_el.set('bbox', f"{nx0} {ny0} {nx1} {ny1}")
                            t_el.set('font', span['font'])
                            # Keep font size roughly grouped
                            pct_size = (span['size'] / box_h) * 100
                            t_el.set('size', str(int(round(pct_size / GRID_PCT) * GRID_PCT)))
                            t_el.text = text

        if include_vectors:
            for path in page.get_drawings():
                pr = fitz.Rect(path["rect"]) # Copy to avoid mutating original if needed
                intersect = pr.intersect(user_bbox_rect)
                if not intersect.is_empty:
                    nx0, ny0 = norm_x(intersect.x0), norm_y(intersect.y0)
                    nx1, ny1 = norm_x(intersect.x1), norm_y(intersect.y1)
                    
                    v_el = ET.SubElement(root, 'vector_path')
                    v_el.set('bbox', f"{nx0} {ny0} {nx1} {ny1}")
                    if path.get('color'): v_el.set('stroke', str(path['color']))
                    if path.get('fill'): v_el.set('fill', str(path['fill']))
                    if path.get('width'):
                        pct_width = (path['width'] / box_w) * 100
                        v_el.set('width', str(int(round(pct_width / GRID_PCT) * GRID_PCT)))
                    
                    for item in path['items']:
                        op_el = ET.SubElement(v_el, 'op')
                        op_el.set('type', item[0])
                        coords = []
                        for pt in item[1:]:
                            if hasattr(pt, 'x') and hasattr(pt, 'y') and not hasattr(pt, 'x1'):
                                coords.append(f"{norm_x(pt.x)},{norm_y(pt.y)}")
                            elif hasattr(pt, 'x0'): # Rect
                                coords.append(f"{norm_x(pt.x0)},{norm_y(pt.y0)},{norm_x(pt.x1)},{norm_y(pt.y1)}")
                            else:
                                coords.append(str(pt))
                        op_el.set('coords', " ".join(coords))

        filtered_xml = ET.tostring(root, encoding='unicode')
        
        # Pretty print with minidom
        import xml.dom.minidom
        dom = xml.dom.minidom.parseString(filtered_xml)
        raw_pretty_xml = dom.toprettyxml(indent='  ')
        # Filter out completely blank lines
        pretty_lines = [line for line in raw_pretty_xml.split('\n') if line.strip()]
        pretty_xml = '\n'.join(pretty_lines)
        
        # Remove the XML declaration from the top
        if pretty_xml.startswith('<?xml version="1.0" ?>\n'):
            pretty_xml = pretty_xml[len('<?xml version="1.0" ?>\n'):]
        
        return render_template('xml_partial.html', xml_data=filtered_xml, x0=x0, y0=y0, x1=x1, y1=y1, file_name=filename, page_number=page_number)
    except Exception as e:
        return str(e), 500

@app.route('/api/save_source', methods=['POST'])
def save_source():
    name = request.form.get('name')
    xml_data = request.form.get('xml_data')
    page_number = request.form.get('page_number', 1, type=int)
    x0 = request.form.get('x0', type=float)
    y0 = request.form.get('y0', type=float)
    x1 = request.form.get('x1', type=float)
    y1 = request.form.get('y1', type=float)
    
    if not name or not xml_data:
        return "Missing data", 400
        
    source_id = str(uuid.uuid4())
    
    import xml.etree.ElementTree as ET
    import copy
    
    try:
        root = ET.fromstring(xml_data)
        
        # Text Signature: spatially-aware positioned tokens
        # Each token is "bbox:word" so identical text at different positions
        # is treated as a distinct feature.
        text_features = set()
        for t_el in root.findall('.//text'):
            if t_el.text:
                bbox = t_el.get('bbox', '')
                words = t_el.text.lower().strip().split()
                for w in words:
                    text_features.add(f"{bbox}:{w}")
                    # Also add the bare word (position-independent) for partial credit
                    text_features.add(f"w:{w}")
                
        text_signature = "\n".join(sorted(text_features))
        
        # Structural Signature: The XML tree structure but without actual text content
        struct_root = copy.deepcopy(root)
        for el in struct_root.iter():
            el.text = ''
            # Strip stylistic CAD differences that don't affect geometry
            for attr in ['stroke', 'fill', 'width', 'font', 'size']:
                if attr in el.attrib:
                    del el.attrib[attr]
        
        # Sort children deterministically so that CAD rendering orders (bottom to top vs top to bottom)
        # do not penalize the sequence matcher.
        def recursively_sort_children(node):
            # Sort by the serialized XML of the child (canonical representation)
            node[:] = sorted(node, key=lambda child: ET.tostring(child, encoding='unicode'))
            for child in node:
                recursively_sort_children(child)
                
        recursively_sort_children(struct_root)
        
        struct_signature = ET.tostring(struct_root, encoding='unicode')
        
    except Exception:
        text_signature = ""
        struct_signature = ""

    # Generate ImageHash
    visual_signature = ""
    file_name = request.form.get('file_name')
    if file_name and x0 is not None and y0 is not None and x1 is not None and y1 is not None:
        try:
            import fitz
            import io
            from PIL import Image
            import imagehash
            
            pdf_path = os.path.join(app.config['UPLOAD_FOLDER'], secure_filename(file_name))
            if os.path.exists(pdf_path):
                doc = fitz.open(pdf_path)
                page = doc[page_number - 1]
                
                # We need proper py_y0 for get_pixmap clip
                page_height = page.rect.height
                py_y0 = page_height - y1
                py_y1 = page_height - y0
                
                user_bbox_rect = fitz.Rect(x0, py_y0, x1, py_y1)
                
                # Render to PNG
                pix = page.get_pixmap(clip=user_bbox_rect, dpi=72)
                img_data = pix.tobytes("png")
                pil_img = Image.open(io.BytesIO(img_data))
                
                # Generate perceptual hash
                visual_signature = str(imagehash.phash(pil_img))
        except Exception as e:
            app.logger.error(f"Failed to generate pHash: {e}")

    try:
        with get_db() as conn:
            conn.execute('''
                INSERT INTO signatures (id, name, raw_xml, text_signature, struct_signature, visual_signature, page_number, x0, y0, x1, y1)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (source_id, name, xml_data, text_signature, struct_signature, visual_signature, page_number, x0, y0, x1, y1))
            
            sources = conn.execute('SELECT * FROM signatures').fetchall()
            return render_template('sources_list.html', sources=sources)
    except Exception as e:
        return str(e), 500

@app.route('/api/sources', methods=['GET'])
def get_sources():
    with get_db() as conn:
        sources = conn.execute('SELECT * FROM signatures').fetchall()
    return render_template('sources_list.html', sources=sources)

@app.route('/api/delete_source/<source_id>', methods=['DELETE'])
def delete_source(source_id):
    with get_db() as conn:
        conn.execute('DELETE FROM signatures WHERE id = ?', (source_id,))
        sources = conn.execute('SELECT * FROM signatures').fetchall()
    return render_template('sources_list.html', sources=sources)

@app.route('/api/compare_sources', methods=['GET'])
def compare_sources():
    source_ids = request.args.getlist('source_ids')
    
    if len(source_ids) != 2:
        return "<div style='padding:1rem; background:rgba(239,68,68,0.2); color:#fca5a5; border:1px solid #ef4444; border-radius:6px;'>Please select exactly two signatures to compare.</div>", 400
        
    source_a_id = source_ids[0]
    source_b_id = source_ids[1]
        
    with get_db() as conn:
        src_a = conn.execute('SELECT * FROM signatures WHERE id = ?', (source_a_id,)).fetchone()
        src_b = conn.execute('SELECT * FROM signatures WHERE id = ?', (source_b_id,)).fetchone()
    
    if not src_a or not src_b:
        return "<div style='padding:1rem; background:rgba(239,68,68,0.2); color:#fca5a5; border:1px solid #ef4444; border-radius:6px;'>Invalid source selected.</div>", 400
    
    with open('/tmp/src_a.xml', 'w') as f:
        f.write(src_a['struct_signature'])
    with open('/tmp/src_b.xml', 'w') as f:
        f.write(src_b['struct_signature'])
    
    import xml.etree.ElementTree as ET
    from collections import Counter
    
    def parse_structural_features(xml_string):
        """Parse structural XML into typed feature lists for comparison.
        
        Returns dict with:
        - 'occupancy': set of (grid_x, grid_y) cells that contain geometry
        - 'bboxes': list of (tag, x0, y0, x1, y1) tuples
        - 'element_counts': Counter of tag types
        - 'op_types': Counter of operation types
        """
        result = {
            'occupancy': set(),
            'bboxes': [],
            'element_counts': Counter(),
            'op_types': Counter(),
        }
        try:
            root = ET.fromstring(xml_string)
            GRID = 10  # 10x10 occupancy grid
            
            for el in root.iter():
                result['element_counts'][el.tag] += 1
                
                if el.tag == 'op':
                    result['op_types'][el.get('type', 'unknown')] += 1
                    # Mark grid cells that this op passes through
                    coords_str = el.get('coords', '')
                    for part in coords_str.split():
                        vals = part.split(',')
                        try:
                            if len(vals) >= 2:
                                gx = min(GRID-1, max(0, int(vals[0]) * GRID // 101))
                                gy = min(GRID-1, max(0, int(vals[1]) * GRID // 101))
                                result['occupancy'].add((gx, gy))
                            if len(vals) >= 4:
                                gx2 = min(GRID-1, max(0, int(vals[2]) * GRID // 101))
                                gy2 = min(GRID-1, max(0, int(vals[3]) * GRID // 101))
                                result['occupancy'].add((gx2, gy2))
                                # Also fill cells on the line between endpoints
                                for t in range(1, 5):
                                    mx = gx + (gx2 - gx) * t // 5
                                    my = gy + (gy2 - gy) * t // 5
                                    result['occupancy'].add((mx, my))
                        except (ValueError, IndexError):
                            pass
                
                # All elements with bboxes contribute to occupancy
                bbox_str = el.get('bbox', '')
                if bbox_str:
                    try:
                        parts = [int(v) for v in bbox_str.split()]
                        if len(parts) == 4:
                            bx0, by0, bx1, by1 = parts
                            result['bboxes'].append((el.tag, bx0, by0, bx1, by1))
                            # Mark grid cells covered by this bbox
                            gx0 = min(GRID-1, max(0, bx0 * GRID // 101))
                            gy0 = min(GRID-1, max(0, by0 * GRID // 101))
                            gx1 = min(GRID-1, max(0, bx1 * GRID // 101))
                            gy1 = min(GRID-1, max(0, by1 * GRID // 101))
                            for gx in range(gx0, gx1+1):
                                for gy in range(gy0, gy1+1):
                                    result['occupancy'].add((gx, gy))
                    except (ValueError, IndexError):
                        pass
                        
        except Exception:
            pass
        return result
    
    feat_a = parse_structural_features(src_a['struct_signature'])
    feat_b = parse_structural_features(src_b['struct_signature'])
    
    # --- Pillar 1: Spatial Occupancy Grid (Jaccard) ---
    # Which 10x10 grid cells have geometry? Robust to path decomposition differences.
    occ_a = feat_a['occupancy']
    occ_b = feat_b['occupancy']
    if occ_a or occ_b:
        occ_score = len(occ_a & occ_b) / max(1, len(occ_a | occ_b))
    else:
        occ_score = 1.0
    
    # --- Pillar 2: Element Count Similarity ---
    # Do they have similar numbers of paths, ops, text elements?
    ec_a = feat_a['element_counts']
    ec_b = feat_b['element_counts']
    all_tags = set(ec_a.keys()) | set(ec_b.keys())
    if all_tags:
        count_diffs = []
        for tag in all_tags:
            ca, cb = ec_a.get(tag, 0), ec_b.get(tag, 0)
            max_c = max(ca, cb)
            if max_c > 0:
                count_diffs.append(min(ca, cb) / max_c)
        count_score = sum(count_diffs) / len(count_diffs) if count_diffs else 0.0
    else:
        count_score = 1.0
    
    # --- Pillar 3: Fuzzy Bbox Matching ---
    # Match bboxes across the two signatures with ±4 coordinate tolerance.
    TOLERANCE = 4
    bboxes_a = feat_a['bboxes']
    bboxes_b = list(feat_b['bboxes'])  # mutable copy
    matched = 0
    used_b = set()
    
    for tag_a, ax0, ay0, ax1, ay1 in bboxes_a:
        best_j = -1
        best_dist = float('inf')
        for j, (tag_b, bx0, by0, bx1, by1) in enumerate(bboxes_b):
            if j in used_b or tag_a != tag_b:
                continue
            # Chebyshev distance across all 4 coords
            dist = max(abs(ax0-bx0), abs(ay0-by0), abs(ax1-bx1), abs(ay1-by1))
            if dist <= TOLERANCE and dist < best_dist:
                best_dist = dist
                best_j = j
        if best_j >= 0:
            matched += 1
            used_b.add(best_j)
    
    total_bboxes = max(len(bboxes_a), len(bboxes_b))
    bbox_score = matched / total_bboxes if total_bboxes > 0 else 1.0
    
    # --- Pillar 4: Op-type Distribution ---
    op_a = feat_a['op_types']
    op_b = feat_b['op_types']
    all_ops = set(op_a.keys()) | set(op_b.keys())
    if all_ops:
        op_diffs = []
        for op in all_ops:
            oa, ob = op_a.get(op, 0), op_b.get(op, 0)
            max_o = max(oa, ob)
            if max_o > 0:
                op_diffs.append(min(oa, ob) / max_o)
        op_score = sum(op_diffs) / len(op_diffs) if op_diffs else 0.0
    else:
        op_score = 1.0
    
    # Blend structural sub-scores
    struct_ratio = (0.35 * occ_score + 0.30 * bbox_score + 0.20 * count_score + 0.15 * op_score)
    best_skel_dice = occ_score   # Report occupancy grid as "Shape"
    best_det_dice = bbox_score   # Report fuzzy bbox matching as "Detail"
    
    # Text comparison: Jaccard similarity on positioned-token sets
    text_set_a = set(src_a['text_signature'].split('\n')) if src_a['text_signature'] else set()
    text_set_b = set(src_b['text_signature'].split('\n')) if src_b['text_signature'] else set()
    text_set_a.discard('')
    text_set_b.discard('')
    
    if text_set_a or text_set_b:
        text_ratio = len(text_set_a & text_set_b) / max(1, len(text_set_a | text_set_b))
    else:
        text_ratio = 1.0  # Both empty = trivially identical
    
    vis_a = src_a['visual_signature']
    vis_b = src_b['visual_signature']
    visual_ratio = 0.0
    has_visual = False
    
    if vis_a and vis_b:
        try:
            import imagehash
            hash_a = imagehash.hex_to_hash(vis_a).hash.flatten()
            hash_b = imagehash.hex_to_hash(vis_b).hash.flatten()
            diff = sum(hash_a != hash_b)
            # 64 bits max. If difference is >32, it's basically completely different visually.
            visual_ratio = max(0.0, 1.0 - (diff / 48.0))
            has_visual = True
        except Exception:
            pass
    
    # Weighted scoring: structural and visual carry more signal than text for CAD blueprints
    if has_visual:
        overall_ratio = 0.2 * text_ratio + 0.4 * struct_ratio + 0.4 * visual_ratio
    else:
        overall_ratio = 0.3 * text_ratio + 0.7 * struct_ratio
    
    return render_template('comparison_result.html', src_a=src_a, src_b=src_b, 
                           text_score=round(text_ratio * 100, 1), 
                           struct_score=round(struct_ratio * 100, 1),
                           skel_score=round(best_skel_dice * 100, 1),
                           det_score=round(best_det_dice * 100, 1),
                           vis_score=round(visual_ratio * 100, 1) if has_visual else None,
                           overall_score=round(overall_ratio * 100, 1))

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5555, debug=True)
