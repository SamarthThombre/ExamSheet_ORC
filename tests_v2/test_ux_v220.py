"""
tests_v2.test_ux_v220: Automated verification for v2.2.0 UX roadmap upgrades:
  1. /v2/predict normalized field_boxes + suggestion / char_confidences fields
  2. /v2/convert-pdf multi-page PDF splitting & validation
  3. /v2/history search (?q=), rename (PATCH), and preview pruning (POST /prune-previews)
  4. Flexible Q->CO mapping, unequal T1..T5, XLSX <cols> widths & AVERAGE formulas
  5. Desktop launcher headless stdio guard & Win32 tray bindings
"""

import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_predict_returns_field_boxes():
    sample = PROJECT_ROOT / "data" / "page_000004.png"
    if not sample.exists():
        pytest.skip("data/ benchmark sheets unavailable in CI")
    client = TestClient(app)
    with sample.open("rb") as fp:
        resp = client.post(
            "/v2/predict?extract_total_marks=true&extract_question_marks=true",
            files={"file": ("page_000004.png", fp, "image/png")},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "field_boxes" in data
    fboxes = data["field_boxes"]
    for required_key in ("enrolment", "total_marks", "q1", "q2", "q3", "q4", "q5"):
        assert required_key in fboxes, f"Missing bbox for {required_key}"
        box = fboxes[required_key]
        assert len(box) == 4
        x1, y1, x2, y2 = box
        assert 0.0 <= x1 < x2 <= 1.0, f"Invalid X box for {required_key}: {box}"
        assert 0.0 <= y1 < y2 <= 1.0, f"Invalid Y box for {required_key}: {box}"
    assert isinstance(data["enrolment"].get("char_confidences"), list)


def test_convert_pdf_splits_pages_and_validates():
    client = TestClient(app)

    # Reject non-PDF payload with .pdf filename
    bad = client.post(
        "/v2/convert-pdf",
        files={"file": ("not_a_pdf.pdf", io.BytesIO(b"hello world random bytes"), "application/pdf")},
    )
    assert bad.status_code == 400

    # Valid 2-page PDF via Pillow
    p1 = Image.new("RGB", (300, 400), color=(240, 240, 255))
    p2 = Image.new("RGB", (300, 400), color=(255, 240, 240))
    pdf_buf = io.BytesIO()
    p1.save(pdf_buf, format="PDF", save_all=True, append_images=[p2])
    pdf_buf.seek(0)

    resp = client.post(
        "/v2/convert-pdf",
        files={"file": ("midsem_bundle.pdf", pdf_buf, "application/pdf")},
        data={"scale": "1.5"},
    )
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert out["success"] is True
    assert out["total_pages"] == 2
    assert len(out["pages"]) == 2
    assert out["pages"][0]["page_number"] == 1
    assert out["pages"][1]["page_number"] == 2
    assert len(out["pages"][0]["base64_data"]) > 100


def test_history_search_rename_and_prune_previews():
    admin = TestClient(app)
    b1_id = f"batch_ux_{uuid.uuid4().hex[:8]}"
    b2_id = f"batch_ux_{uuid.uuid4().hex[:8]}"
    fake_preview = "data:image/jpeg;base64," + ("A" * 512)

    try:
        for b_id, name, subj, marks in [
            (b1_id, "Alpha MidSem 2026", "CS101", 44),
            (b2_id, "Beta Quiz One", "EC204", 31),
        ]:
            r = admin.post(
                "/v2/history",
                json={
                    "batch_id": b_id,
                    "exam_name": name,
                    "subject_code": subj,
                    "co_config": {"maxMarks": 14, "l3Pct": 65, "l2Pct": 50},
                    "sheets": [
                        {
                            "id": 1,
                            "filename": "s1.png",
                            "thumbUrl": fake_preview,
                            "final_enrolment": "0801CA251001",
                            "final_total_marks": marks,
                            "q1": 10,
                            "q2": 11,
                        }
                    ],
                },
            )
            assert r.status_code == 200

        # Search query ?q=
        sr = admin.get("/v2/history", params={"q": "Alpha"})
        assert sr.status_code == 200
        ids = {b["batch_id"] for b in sr.json()["batches"]}
        assert b1_id in ids and b2_id not in ids

        # Rename (empty rejected, valid succeeds)
        bad_ren = admin.patch(f"/v2/history/{b1_id}", json={"exam_name": "   "})
        assert bad_ren.status_code == 400
        ren = admin.patch(f"/v2/history/{b1_id}", json={"exam_name": "Alpha Renamed Final"})
        assert ren.status_code == 200
        assert ren.json()["exam_name"] == "Alpha Renamed Final"
        loaded = admin.get(f"/v2/history/{b1_id}").json()
        assert loaded["exam_name"] == "Alpha Renamed Final"

        # Prune previews (older_than_days=0 strips all previews while keeping marks/CO)
        pr = admin.post("/v2/history/prune-previews", json={"older_than_days": 0})
        assert pr.status_code == 200
        p_out = pr.json()
        assert p_out["pruned_batches"] >= 2
        assert p_out["stripped_previews"] >= 2
        assert p_out["reclaimed_kb"] > 0

        loaded_after = admin.get(f"/v2/history/{b1_id}").json()
        assert loaded_after["sheets"][0]["thumbUrl"] == ""
        assert loaded_after["sheets"][0]["final_total_marks"] == 44
        assert loaded_after["sheets"][0]["q1"] == 10
    finally:
        admin.delete(f"/v2/history/{b1_id}")
        admin.delete(f"/v2/history/{b2_id}")


def test_flexible_co_mapping_and_xlsx_cols_formulas(tmp_path):
    node_exe = shutil.which("node")
    assert node_exe, "Node.js is required for frontend module tests"

    app_js = (PROJECT_ROOT / "frontend" / "app.js").as_posix()
    xlsx_path = (tmp_path / "flex_co.xlsx").as_posix()

    js_script = f"""
    const fs = require('fs');
    const {{ computeCoAttainment, buildCOWorkbookXlsx }} = require({json.dumps(app_js)});

    const sheets = [
      {{ filename: 's1.png', final_enrolment: '0801CA251001', final_total_marks: 38, q1: 8, q2: 14, q3: 10, q4: '', q5: 6 }}
    ];
    // Map Q1 (T=10) and Q2 (T=20) both to CO1 (combined T=30, OB=22 -> 73.33% -> AT=3)
    // Q3 -> CO2 (T=15, OB=10 -> 66.67% -> AT=3)
    // Q4 blank -> null, Q5 -> CO4 (T=10, OB=6 -> 60% -> AT=2), nothing mapped to CO5
    const coCfg = {{
      maxMarks: 14,
      l3Pct: 65,
      l2Pct: 50,
      questions: [
        {{ q: 1, co: 'CO1', maxMarks: 10 }},
        {{ q: 2, co: 'CO1', maxMarks: 20 }},
        {{ q: 3, co: 'CO2', maxMarks: 15 }},
        {{ q: 4, co: 'CO3', maxMarks: 14 }},
        {{ q: 5, co: 'CO4', maxMarks: 10 }}
      ]
    }};

    const res = computeCoAttainment(sheets, {{ '0801CA251001': {{ roll: '0801CA251001', name: 'Asha' }} }}, coCfg);
    if (res.coStats[0].question !== 'Q1, Q2' || res.coStats[0].maxMarks !== 30) {{
      throw new Error('Unexpected CO1 question mapping: ' + JSON.stringify(res.coStats[0]));
    }}
    if (res.studentRows[0].coCells[0].ob !== 22 || res.studentRows[0].coCells[0].t !== 30 || res.studentRows[0].coCells[0].at !== 3) {{
      throw new Error('Unexpected aggregated CO1 cell: ' + JSON.stringify(res.studentRows[0].coCells[0]));
    }}
    if (res.studentRows[0].coCells[3].at !== 2 || res.studentRows[0].coCells[4].at !== null) {{
      throw new Error('Unexpected CO4/CO5 cells: ' + JSON.stringify(res.studentRows[0].coCells));
    }}

    const bytes = buildCOWorkbookXlsx(sheets, 'CT10718', {{ '0801CA251001': {{ roll: '0801CA251001', name: 'Asha', email: 'asha@example.edu' }} }}, coCfg, 'EndSem 2026');
    fs.writeFileSync({json.dumps(xlsx_path)}, Buffer.from(bytes));
    """

    proc = subprocess.run([node_exe, "-e", js_script], capture_output=True, text=True)
    assert proc.returncode == 0, f"Node test failed:\n{proc.stdout}\n{proc.stderr}"

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        assert zf.testzip() is None
        for name in zf.namelist():
            ET.fromstring(zf.read(name))
        s1_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        s2_xml = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
        assert "<cols>" in s1_xml and "<cols>" in s2_xml
        assert "EndSem 2026" in s1_xml and "EndSem 2026" in s2_xml
        assert "AVERAGE(D4:D4)" in s2_xml


def test_win_tray_and_launcher_stdio():
    import ctypes
    import sys

    tray_mod = _load_module("win_tray_test", PROJECT_ROOT / "packaging" / "win_tray.py")
    launcher_mod = _load_module("desktop_launcher_test", PROJECT_ROOT / "packaging" / "desktop_launcher.py")

    if hasattr(tray_mod, "WNDCLASSEXW"):
        assert ctypes.sizeof(tray_mod.WNDCLASSEXW) >= 48
        assert ctypes.sizeof(tray_mod.NOTIFYICONDATAW) > 128

    tmp_dir = Path(tempfile.mkdtemp(prefix="examscan_stdio_"))
    try:
        log_file = tmp_dir / "desktop_server.log"
        orig_out, orig_err = sys.stdout, sys.stderr
        try:
            sys.stdout = None
            sys.stderr = None
            launcher_mod._configure_headless_stdio(log_file)
            assert sys.stdout is not None and sys.stderr is not None
            print("stdio-check-ok", flush=True)
            sys.stdout.close()
        finally:
            sys.stdout = orig_out
            sys.stderr = orig_err
        assert "stdio-check-ok" in log_file.read_text(encoding="utf-8")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_frontend_mern_co_boxes_and_layout():
    html = (PROJECT_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    css = (PROJECT_ROOT / "frontend" / "styles.css").read_text(encoding="utf-8")
    ver = (PROJECT_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    for marker in [
        f'href="styles.css?v={ver}"',
        f'src="app.js?v={ver}"',
        "metric-cards-4",
        "metric-cards-5",
        "countVerified",
        "countAlright",
        "chipVerifiedCount",
        "chipAlrightCount",
        "exportDropdownWrap",
        "btnExportDropdownToggle",
        "exportDropdownMenu",
        "btnExportMarksXlsx",
        "btnExportMarksPdf",
        "btnExportSheetsPdf",
        "btnExportCoCsv",
        "btnExportCoPdf",
        "inspectorSumStatusBadge",
        "nobtnStatus",
        "inspectorStatusHint",
        "btnHomeNav",
        "btnExitAppNav",
        "editStudentName",
        "studentListModal",
        "sugQ1",
        "sugQ5",
        "coCardGrid",
        "coOverallLevelBadge",
        "coPoSummaryStrip",
        "coSettingsModal",
        "poMatrixTable",
        "coTabIndirect",
        "btnOpenCoSettings",
        "btnStudentListInfo",
        "inputNewCoMaxMarks",
        "coModalQuestionsGrid",
    ]:
        assert marker in html, f"frontend/index.html missing UX element: {marker}"

    for removed in ["countAvgTotal", "countAvgConf", "inspectorSumBox", "inspectorFormatBadge", "countOk", "chipOkCount"]:
        assert removed not in html, f"frontend/index.html still contains removed element: {removed}"

    for css_cls in [
        ".co-boxes-grid",
        ".co-box-card",
        ".metric-cards-4",
        ".metric-cards-5",
        ".qmarks-inline-grid",
        ".status-chip",
        ".status-chip-verified",
        ".status-chip-alright",
        ".export-dropdown-menu",
        ".sum-header-badge",
        ".status-display-box",
        ".status-display-ok",
        ".status-display-danger",
        ".reason-verified",
        ".reason-alright",
        ".po-matrix-table",
        ".q-input-invalid",
    ]:
        assert css_cls in css, f"frontend/styles.css missing style: {css_cls}"


def test_v230_export_builders_and_q_validation():
    import io
    import shutil
    import subprocess
    import zipfile
    import cv2
    import numpy as np

    if shutil.which("node") is None:
        pytest.skip("Node.js unavailable in environment")

    # Build tiny valid JPEG bytes to test cover sheet binder PDF offline
    img = np.full((120, 90, 3), 240, dtype=np.uint8)
    ok, enc = cv2.imencode(".jpg", img)
    assert ok
    jpg_b64 = __import__("base64").b64encode(enc.tobytes()).decode("ascii")

    app_js = (PROJECT_ROOT / "frontend" / "app.js").as_posix()
    node_script = f"""
const app = require({json.dumps(app_js)});
const assert = require('assert');

assert.strictEqual(app.sanitizeAndValidateQMark('14').valid, true);
assert.strictEqual(app.sanitizeAndValidateQMark('').valid, true);
assert.strictEqual(app.sanitizeAndValidateQMark('14.5').valid, false);
assert.strictEqual(app.sanitizeAndValidateQMark('-0.5').valid, false);

const sheets = [
  {{
    id: 1,
    filename: 'p1.jpg',
    final_enrolment: '0801CA251001',
    final_total_marks: 54,
    q1: 12, q2: 11.5, q3: 11.5, q4: 13, q5: 5.5,
    is_confirmed: true, verified_by_user: true, needs_review: false, rescan_recommended: false
  }},
  {{
    id: 2,
    filename: 'p2.jpg',
    final_enrolment: '0801CA251002',
    final_total_marks: 50,
    q1: 10, q2: 10, q3: 10, q4: 10, q5: 10,
    is_confirmed: false, verified_by_user: false, needs_review: false, rescan_recommended: false
  }}
];
const roster = {{
  '0801CA251001': {{ roll: '0801CA251001', name: 'Test Student', email: 't@example.edu' }},
  '0801CA251002': {{ roll: '0801CA251002', name: 'Auto Clean', email: 'a@example.edu' }}
}};
const cfg = app.normalizeCoConfig({{}});

const marksXlsx = app.buildMarksWorkbookXlsx(sheets, 'CT10718', roster, 'MidSem');
const coCsv = app.buildCoAttainmentCsv(sheets, 'CT10718', roster, cfg, 'MidSem');
const marksPdf = app.buildMarksReportPdf(sheets, 'CT10718', roster, 'MidSem');
const coPdf = app.buildCoReportPdf(sheets, 'CT10718', roster, cfg, 'MidSem');
const jpgBytes = Uint8Array.from(Buffer.from({json.dumps(jpg_b64)}, 'base64'));
const binderPdf = app.buildCoverSheetBinderPdf([{{ filename: 'p1.jpg', roll: '0801CA251001', total: 54, jpegBytes: jpgBytes }}], 'MidSem', 'CT10718');

process.stdout.write(JSON.stringify({{
  marksXlsxB64: Buffer.from(marksXlsx).toString('base64'),
  coCsv,
  marksPdfB64: Buffer.from(marksPdf).toString('base64'),
  coPdfB64: Buffer.from(coPdf).toString('base64'),
  binderPdfB64: Buffer.from(binderPdf).toString('base64')
}}));
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert res.returncode == 0, f"Node script failed: {res.stderr}"
    out = json.loads(res.stdout)

    xlsx_bytes = __import__("base64").b64decode(out["marksXlsxB64"])
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        assert "xl/worksheets/sheet1.xml" in zf.namelist()
        xml_text = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "0801CA251001" in xml_text and "Test Student" in xml_text

    assert "CO1" in out["coCsv"] and "0801CA251001" in out["coCsv"]

    for key in ("marksPdfB64", "coPdfB64", "binderPdfB64"):
        pdf_raw = __import__("base64").b64decode(out[key])
        assert pdf_raw.startswith(b"%PDF-1.4")
        assert b"xref" in pdf_raw
        assert pdf_raw.rstrip().endswith(b"%%EOF")

    # Verify structured absolute Tm column coordinates & pypdfium2 text extraction on Marks/CO PDFs
    import pypdfium2 as pdfium

    marks_pdf_raw = __import__("base64").b64decode(out["marksPdfB64"])
    co_pdf_raw = __import__("base64").b64decode(out["coPdfB64"])
    assert b"1 0 0 1 144 " in marks_pdf_raw and b" Tm " in marks_pdf_raw
    assert b"1 0 0 1 128 " in co_pdf_raw and b" Tm " in co_pdf_raw

    for pdf_bytes, expected_tokens in (
        (marks_pdf_raw, ["0801CA251001", "Test Student", "VERIFIED", "0801CA251002", "Auto Clean", "ALRIGHT"]),
        (co_pdf_raw, ["0801CA251001", "Test Student", "CO1"]),
    ):
        doc = pdfium.PdfDocument(pdf_bytes)
        try:
            page = doc[0]
            txt = page.get_textpage().get_text_range()
            for tok in expected_tokens:
                assert tok in txt, f"PDF missing expected token {tok!r}"
        finally:
            doc.close()

    binder_raw = __import__("base64").b64decode(out["binderPdfB64"])
    assert b"/DCTDecode" in binder_raw


def test_v240_nobtnstatus_strict_health_rules():
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("Node.js unavailable in environment")

    app_js = (PROJECT_ROOT / "frontend" / "app.js").as_posix()
    node_script = f"""
const app = require({json.dumps(app_js)});
const assert = require('assert');

// 1. Clean unrostered sheet passes OK even when studentName is blank
assert.strictEqual(app.evaluateInspectorSheetHealth({{
  roll: '0801CA251001', studentName: '', qRawValues: [10, 10, 10, 10, 10], totalRaw: 50, rosterList: []
}}).isOk, true);

// 2. Rostered sheet fails Not OK when studentName is empty
const rBlankName = app.evaluateInspectorSheetHealth({{
  roll: '0801CA251001', studentName: '', qRawValues: [10, 10, 10, 10, 10], totalRaw: 50, rosterList: ['0801CA251001']
}});
assert.strictEqual(rBlankName.isOk, false);
assert.ok(rBlankName.reasons.some(x => x.includes('student name')));

// 3. Empty Q5 fails Not OK
assert.strictEqual(app.evaluateInspectorSheetHealth({{
  roll: '0801CA251001', studentName: 'A', qRawValues: [10, 10, 10, 10, ''], totalRaw: 40, rosterList: ['0801CA251001']
}}).isOk, false);

// 4. Non-.5 step or Q > 14 or Total > 70 fails Not OK
assert.strictEqual(app.evaluateInspectorSheetHealth({{
  roll: '0801CA251001', studentName: 'A', qRawValues: [10.3, 10, 10, 10, 10], totalRaw: 50, rosterList: ['0801CA251001']
}}).isOk, false);
assert.strictEqual(app.evaluateInspectorSheetHealth({{
  roll: '0801CA251001', studentName: 'A', qRawValues: [14.5, 10, 10, 10, 10], totalRaw: 54.5, rosterList: ['0801CA251001']
}}).isOk, false);
assert.strictEqual(app.evaluateInspectorSheetHealth({{
  roll: '0801CA251001', studentName: 'A', qRawValues: [14, 14, 14, 14, 14], totalRaw: 71, rosterList: ['0801CA251001']
}}).isOk, false);

// 5. Duplicate enrolment or short invalid roll fails Not OK
assert.strictEqual(app.evaluateInspectorSheetHealth({{
  roll: '0801CA251001', studentName: 'A', qRawValues: [10, 10, 10, 10, 10], totalRaw: 50, otherRolls: ['0801CA251001']
}}).isOk, false);
assert.strictEqual(app.evaluateInspectorSheetHealth({{
  roll: '123', studentName: 'A', qRawValues: [10, 10, 10, 10, 10], totalRaw: 50
}}).isOk, false);

// 6. Full valid rostered sheet passes OK (including .5 rounded agreement)
assert.strictEqual(app.evaluateInspectorSheetHealth({{
  roll: '0801CA251001', studentName: 'Alice', qRawValues: [12, 11.5, 11.5, 13, 5.5], totalRaw: 54, rosterList: ['0801CA251001']
}}).isOk, true);
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert res.returncode == 0, f"Node validation script failed: {res.stderr}"


def test_v240_pdf_width_guard_and_modal_filter_scoping():
    import shutil
    import subprocess
    import pypdfium2 as pdfium

    app_js = (PROJECT_ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
    # Ensure Review Table chip listener is scoped to [data-filter] and does not collide with modal data-sfilter chips
    assert ".chip-btn[data-filter]" in app_js
    assert "document.querySelectorAll('.metric-card, .chip-btn')" not in app_js
    # Ensure deleting/missing roster entries clears stale student_name on save
    assert "else {\n          s.student_name = '';" in app_js or "else {\r\n          s.student_name = '';" in app_js

    if shutil.which("node") is None:
        pytest.skip("Node.js unavailable in environment")

    js_path = (PROJECT_ROOT / "frontend" / "app.js").as_posix()
    node_script = f"""
const app = require({json.dumps(js_path)});
const sheets = [
  {{
    id: 1,
    final_enrolment: '0801CA251077',
    final_total_marks: 60,
    q1: 14, q2: 12, q3: 12, q4: 11, q5: 11,
    is_confirmed: true, needs_review: false, rescan_recommended: false
  }}
];
const roster = {{
  '0801CA251077': {{ roll: '0801CA251077', name: 'MOHAMMAD HASSAN KHAN WWWWWWWWW', email: '' }}
}};
const cfg = app.normalizeCoConfig({{}});
const marksPdf = app.buildMarksReportPdf(sheets, 'CT10718', roster, 'MidSem');
const coPdf = app.buildCoReportPdf(sheets, 'CT10718', roster, cfg, 'MidSem');
process.stdout.write(JSON.stringify({{
  marksPdfB64: Buffer.from(marksPdf).toString('base64'),
  coPdfB64: Buffer.from(coPdf).toString('base64')
}}));
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert res.returncode == 0, f"Node script failed: {res.stderr}"
    out = json.loads(res.stdout)

    marks_pdf_raw = __import__("base64").b64decode(out["marksPdfB64"])
    co_pdf_raw = __import__("base64").b64decode(out["coPdfB64"])

    doc = pdfium.PdfDocument(marks_pdf_raw)
    try:
        txt = doc[0].get_textpage().get_text_range()
        assert "WWWW14" not in txt
        assert "MOHAMMAD HASSAN" in txt and "..." in txt
    finally:
        doc.close()

    doc = pdfium.PdfDocument(co_pdf_raw)
    try:
        txt = doc[0].get_textpage().get_text_range()
        assert "WWWW60" not in txt
        assert "MOHAMMAD HASSAN" in txt and "..." in txt
    finally:
        doc.close()


def test_v283_js_batch_triage_outliers_and_agree_promotion():
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("Node.js unavailable in environment")

    app_js = (PROJECT_ROOT / "frontend" / "app.js").as_posix()
    node_script = f"""
const app = require({json.dumps(app_js)});
const assert = require('assert');

function mkSheet(id, roll, conf, tot = 50, qs = [10, 10, 10, 10, 10], sumSt = 'AGREE') {{
  const reasons = conf < 0.85 ? [`LOW_CONFIDENCE_${{conf.toFixed(2)}}`] : [];
  return {{
    id,
    filename: `p${{id}}.jpg`,
    final_enrolment: roll,
    final_total_marks: tot,
    q1: qs[0], q2: qs[1], q3: qs[2], q4: qs[3], q5: qs[4],
    enrolment: {{ value: roll, confidence: conf, needs_review: conf < 0.85, review_reasons: [...reasons] }},
    alignment: {{ needs_review: false, review_reasons: [] }},
    subject_code: {{ value: 'CT20302', matched_code: null }},
    total_marks: {{ value: tot, flags: [] }},
    marks_sum: {{ status: sumSt }},
    needs_review: conf < 0.85,
    rescan_recommended: false,
    is_confirmed: false,
    verified_by_user: false,
    review_reasons: [...reasons],
  }};
}}

const batch = [
  mkSheet(1, '0801CA241048', 0.94), // legitimate senior carry-over '24'
  mkSheet(2, '0801CA251010', 0.80), // clean AGREE + conf>=0.72 -> promoted ALRIGHT
  mkSheet(3, '0801CA251020', 0.72), // boundary clean AGREE -> promoted ALRIGHT
  mkSheet(4, '0801CA251030', 0.69), // below 0.72 -> CHECK
  mkSheet(5, '0801CA051102', 0.88), // cohort outlier '05' -> CHECK (even at conf 0.88)
  mkSheet(6, '0801CA251666', 0.87), // serial cluster outlier 1666 -> CHECK
  mkSheet(7, '0801CA251040', 0.92),
];

app.evaluateBatchSheetTriage(batch, {{ declaredSubjectCode: 'CT20302' }});
assert.strictEqual(app.getSheetDisplayStatus(batch[0], {{ declaredSubjectCode: 'CT20302' }}), 'ALRIGHT');
assert.strictEqual(app.getSheetDisplayStatus(batch[1], {{ declaredSubjectCode: 'CT20302' }}), 'ALRIGHT');
assert.strictEqual(app.getSheetDisplayStatus(batch[2], {{ declaredSubjectCode: 'CT20302' }}), 'ALRIGHT');
assert.strictEqual(app.getSheetDisplayStatus(batch[3], {{ declaredSubjectCode: 'CT20302' }}), 'CHECK');
assert.strictEqual(app.getSheetDisplayStatus(batch[4], {{ declaredSubjectCode: 'CT20302' }}), 'CHECK');
assert.ok(batch[4].review_reasons.includes('COHORT_OUTLIER'));
assert.strictEqual(app.getSheetDisplayStatus(batch[5], {{ declaredSubjectCode: 'CT20302' }}), 'CHECK');
assert.ok(batch[5].review_reasons.includes('ROLL_OUTLIER'));
assert.strictEqual(app.getSheetDisplayStatus(batch[6], {{ declaredSubjectCode: 'CT20302' }}), 'ALRIGHT');
assert.ok(app.ReasonMapper.toPlainLanguage('COHORT_OUTLIER').includes('Admission year'));
"""
    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert res.returncode == 0, f"Node v2.8.3 triage test failed: {res.stderr}"



