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
    client = TestClient(app)
    sample = PROJECT_ROOT / "data" / "page_000004.png"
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
    for marker in [
        'href="styles.css?v=2.2.0"',
        'src="app.js?v=2.2.0"',
        "coCardGrid",
        "coOverallLevelBadge",
        "coSettingsModal",
        "btnOpenCoSettings",
        "btnStudentListInfo",
        "countAvgTotal",
        "countAvgConf",
        "inputNewCoMaxMarks",
        "coModalQuestionsGrid",
    ]:
        assert marker in html, f"frontend/index.html missing MERN UI element: {marker}"

    for css_cls in [".co-boxes-grid", ".co-box-card", ".metric-cards-6", ".qmarks-inline-grid", ".status-chip"]:
        assert css_cls in css, f"frontend/styles.css missing MERN style: {css_cls}"
