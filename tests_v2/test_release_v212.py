"""
tests_v2.test_release_v212: Automated tests for v2.1.1 / v2.1.2 features:
- Batch History API (/v2/history) CRUD + 404 + cross-key 403 isolation
- W3 Q-cell parser rules ('14.', '+0.', '+0', '02.5+', '.8', lookalikes, 0.04*w border scan)
- Desktop launcher port guard (_find_port_or_running_instance)
- Frontend CSV schema, CO Attainment formula boundary oracle, and pure-JS OOXML .xlsx validity
"""

import importlib.util
import json
import shutil
import subprocess
import tempfile
import uuid
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import cv2
import numpy as np
import pytest
from starlette.testclient import TestClient

from app.auth import KeyCreateRequest, create_new_key, init_auth_db
from app.main import app
from ocr_v2.cell_reader import apply_crop_remedy, parse_question_cell_m7

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_dl_spec = importlib.util.spec_from_file_location(
    "desktop_launcher", PROJECT_ROOT / "packaging" / "desktop_launcher.py"
)
desktop_launcher = importlib.util.module_from_spec(_dl_spec)
assert _dl_spec.loader is not None
_dl_spec.loader.exec_module(desktop_launcher)


# ==============================================================================
# 1. Batch History API (/v2/history)
# ==============================================================================

def test_batch_history_crud_and_cross_key_isolation():
    init_auth_db()
    key_alice = create_new_key(KeyCreateRequest(name="hist_alice", role="user")).api_key
    key_bob = create_new_key(KeyCreateRequest(name="hist_bob", role="user")).api_key

    hdr_alice = {"X-API-Key": key_alice}
    hdr_bob = {"X-API-Key": key_bob}

    payload = {
        "exam_name": "Unit Test Exam",
        "subject_code": "CT10212",
        "roster_list": ["0801CA251001"],
        "roster_details": {"0801CA251001": {"roll": "0801CA251001", "name": "Alice", "email": "alice@example.edu"}},
        "co_config": {"maxMarks": 14, "l3Pct": 65, "l2Pct": 50},
        "sheets": [
            {
                "id": 1,
                "filename": "page_000001.png",
                "final_enrolment": "0801CA251001",
                "final_total_marks": 48,
                "q1": 10,
                "q2": 9,
                "q3": 10,
                "q4": 11,
                "q5": 8,
                "is_confirmed": True,
                "needs_review": False,
                "rescan_recommended": False,
            }
        ],
    }

    with TestClient(app, headers={}) as client:
        # Unauthenticated request rejected
        assert client.get("/v2/history").status_code == 401

        # Create
        r_post = client.post("/v2/history", headers=hdr_alice, json=payload)
        assert r_post.status_code == 200, r_post.text
        created = r_post.json()
        bid = created["batch_id"]
        assert created["sheet_count"] == 1
        assert created["ok_count"] == 1

        # List visible to Alice, hidden from Bob (non-admin)
        r_list_a = client.get("/v2/history", headers=hdr_alice)
        assert r_list_a.status_code == 200
        assert any(b["batch_id"] == bid for b in r_list_a.json()["batches"])

        r_list_b = client.get("/v2/history", headers=hdr_bob)
        assert r_list_b.status_code == 200
        assert all(b["batch_id"] != bid for b in r_list_b.json()["batches"])

        # Cross-key GET & DELETE -> 403 Forbidden
        assert client.get(f"/v2/history/{bid}", headers=hdr_bob).status_code == 403
        assert client.delete(f"/v2/history/{bid}", headers=hdr_bob).status_code == 403

        # Non-existent -> 404 Not Found
        missing_id = f"batch_{uuid.uuid4().hex[:10]}"
        assert client.get(f"/v2/history/{missing_id}", headers=hdr_alice).status_code == 404
        assert client.delete(f"/v2/history/{missing_id}", headers=hdr_alice).status_code == 404

        # Owner GET -> 200 & full payload intact
        r_get = client.get(f"/v2/history/{bid}", headers=hdr_alice)
        assert r_get.status_code == 200
        got = r_get.json()
        assert got["exam_name"] == "Unit Test Exam"
        assert got["subject_code"] == "CT10212"
        assert got["sheets"][0]["final_enrolment"] == "0801CA251001"

        # Owner DELETE -> 200 & removed
        r_del = client.delete(f"/v2/history/{bid}", headers=hdr_alice)
        assert r_del.status_code == 200 and r_del.json()["deleted"] is True
        assert client.get(f"/v2/history/{bid}", headers=hdr_alice).status_code == 404


# ==============================================================================
# 2. W3 Q-Cell Parser Rules & 0.04*w Border Erase
# ==============================================================================

@pytest.mark.parametrize(
    "raw_text,vis_det,exp_val,exp_flag,banned_flag",
    [
        ("14.", False, 14.0, None, "OUT_OF_RANGE"),
        ("8.", False, 8.5, None, "OUT_OF_RANGE"),
        ("06.S+0:", False, 7.0, "SUGGESTED_FRACTION", None),
        ("06.5+0", False, 6.5, "INCOMPLETE_EXPRESSION", None),
        ("02.5+", True, 3.0, "SUGGESTED_FRACTION", None),
        ("11.8", False, 11.5, None, None),
        ("8.8", False, 8.5, None, None),
        ("11.8-", False, 11.5, None, None),
        ("SS", False, 5.5, "SUGGESTED_FRACTION", "NON_NUMERIC"),
        ("OS", False, 5.0, None, "NON_NUMERIC"),
        ("LO", False, 10.0, None, "NON_NUMERIC"),
        ("og", False, 9.0, None, "NON_NUMERIC"),
        ("oo", False, 0.0, None, "NON_NUMERIC"),
        ("on", False, None, "NON_NUMERIC", None),
        ("AB", False, None, "NON_NUMERIC", None),
    ],
)
def test_w3_qcell_parser_rules(raw_text, vis_det, exp_val, exp_flag, banned_flag):
    val, _, flags, _ = parse_question_cell_m7(
        raw_text, conf=0.95, max_marks=14.0, visual_fraction_detected=vis_det
    )
    assert val == exp_val
    if exp_flag is not None:
        assert exp_flag in flags
    if banned_flag is not None:
        assert banned_flag not in flags


def test_apply_crop_remedy_preserves_inner_leading_stroke():
    # Crop 100x60: border line at x=1 (< 0.04*w = 4px) vs digit stroke at x=7 (in 0.04*w..0.10*w)
    crop = np.full((60, 100, 3), 250, dtype=np.uint8)
    crop[5:55, 1:3] = 20  # Left cell border at x=1..2
    crop[12:48, 7:9] = 20  # Tall leading '1' stroke at x=7..8

    cleaned = apply_crop_remedy(crop, pad_pct=0.0, remove_border=True)
    # Border at x=1..2 must be erased (>200), inner stroke at x=7..8 must survive (<80)
    assert float(np.mean(cleaned[15:45, 1:3])) > 200
    assert float(np.mean(cleaned[15:45, 7:9])) < 80


# ==============================================================================
# 3. Desktop Launcher Port & Health Guard
# ==============================================================================

def test_desktop_launcher_port_guard(monkeypatch):
    # Case A: ExamScan v2 already listening on 8000 -> reuse (True, 8000)
    monkeypatch.setattr(desktop_launcher, "_is_port_open", lambda h, p: p == 8000)
    monkeypatch.setattr(desktop_launcher, "_is_examscan_health", lambda h, p: p == 8000)
    assert desktop_launcher._find_port_or_running_instance("127.0.0.1", 8000, span=11) == (True, 8000)

    # Case B: Non-ExamScan app occupies 8000, 8001 is free -> bind (False, 8001)
    monkeypatch.setattr(desktop_launcher, "_is_port_open", lambda h, p: p == 8000)
    monkeypatch.setattr(desktop_launcher, "_is_examscan_health", lambda h, p: False)
    assert desktop_launcher._find_port_or_running_instance("127.0.0.1", 8000, span=11) == (False, 8001)

    # Case C: Non-ExamScan app on 8000, ExamScan already running on 8002 -> reuse (True, 8002)
    monkeypatch.setattr(desktop_launcher, "_is_port_open", lambda h, p: p in (8000, 8002))
    monkeypatch.setattr(desktop_launcher, "_is_examscan_health", lambda h, p: p == 8002)
    assert desktop_launcher._find_port_or_running_instance("127.0.0.1", 8000, span=11) == (True, 8002)


# ==============================================================================
# 4. Frontend CSV, CO Attainment Formula Oracle & Pure-JS .xlsx Export
# ==============================================================================

def test_frontend_csv_co_and_xlsx_oracle(tmp_path):
    node_exe = shutil.which("node")
    if not node_exe:
        pytest.skip("Node.js not available in environment")

    app_js = (PROJECT_ROOT / "frontend" / "app.js").resolve().as_posix()
    xlsx_3col = (tmp_path / "co_3col.xlsx").resolve().as_posix()
    xlsx_1col = (tmp_path / "co_1col.xlsx").resolve().as_posix()

    js_script = f"""
    const fs = require('fs');
    const {{ buildResultsCSV, computeCoAttainment, buildCOWorkbookXlsx }} = require({json.dumps(app_js)});

    // 1. Updated 9-column CSV schema (filename removed, student_name included)
    const sheetsBoundary = [
      {{ filename: 'b1.png', final_enrolment: '0801CA251001', student_name: 'Alice Boundary', final_total_marks: 33, q1: 10, q2: 9, q3: 7, q4: 6.5, q5: '' }}
    ];
    const csv = buildResultsCSV(sheetsBoundary, 'CT10212');
    const lines = csv.split('\\r\\n');
    if (lines[0] !== 'subject_code,enrolment_no,student_name,marks,q1,q2,q3,q4,q5') {{
      throw new Error('Unexpected CSV header: ' + lines[0]);
    }}
    if (!lines[1].startsWith('CT10212,0801CA251001,Alice Boundary,33,')) {{
      throw new Error('Unexpected CSV row: ' + lines[1]);
    }}

    // 2. CO boundary math (T=14, L3 > 65%, L2 >= 50%)
    const co14 = computeCoAttainment(sheetsBoundary, {{}}, {{ maxMarks: 14, l3Pct: 65, l2Pct: 50 }});
    const ats14 = co14.studentRows[0].coCells.map(c => c.at);
    // 10/14=71.43%->3, 9/14=64.29%->2, 7/14=50.00%->2, 6.5/14=46.43%->1, blank->null
    if (JSON.stringify(ats14) !== JSON.stringify([3, 2, 2, 1, null])) {{
      throw new Error('CO T=14 boundary mismatch: ' + JSON.stringify(ats14));
    }}
    if (co14.coStats[4].attempted !== 0 || co14.coStats[4].meanAt !== null) {{
      throw new Error('Blank Q5 should not count as attempted 0');
    }}

    // Exact 65.00% boundary (T=20, OB=13) -> AT=2 (strictly >65 needed for 3)
    const co20 = computeCoAttainment(
      [{{ filename: 'b2.png', final_enrolment: '0801CA251002', q1: 13 }}],
      {{}},
      {{ maxMarks: 20, l3Pct: 65, l2Pct: 50 }}
    );
    if (co20.studentRows[0].coCells[0].at !== 2) {{
      throw new Error('Exact 65.00% should yield AT=2, got ' + co20.studentRows[0].coCells[0].at);
    }}

    // 3. Build 3-col roster & 1-col legacy workbooks
    const sheetsMulti = [
      {{ filename: 's1.png', final_enrolment: '0801CA251001', final_total_marks: 50, q1: 12, q2: 10, q3: 8, q4: 11, q5: 9 }},
      {{ filename: 's2.png', final_enrolment: '0801CA251002', final_total_marks: 28, q1: 7, q2: '', q3: 9.5, q4: 5, q5: 6 }}
    ];
    const details3 = {{
      '0801CA251001': {{ roll: '0801CA251001', name: 'Alice', email: 'alice@example.edu' }},
      '0801CA251002': {{ roll: '0801CA251002', name: 'Bob', email: 'bob@example.edu' }}
    }};
    fs.writeFileSync({json.dumps(xlsx_3col)}, Buffer.from(buildCOWorkbookXlsx(sheetsMulti, 'CT10212', details3, {{ maxMarks: 14, l3Pct: 65, l2Pct: 50 }})));
    fs.writeFileSync({json.dumps(xlsx_1col)}, Buffer.from(buildCOWorkbookXlsx(sheetsMulti, 'CT10212', {{}}, {{ maxMarks: 14, l3Pct: 65, l2Pct: 50 }})));
    """

    proc = subprocess.run([node_exe, "-e", js_script], capture_output=True, text=True)
    assert proc.returncode == 0, f"Node oracle failed:\n{proc.stdout}\n{proc.stderr}"

    expected_entries = {
        "[Content_Types].xml",
        "_rels/.rels",
        "xl/workbook.xml",
        "xl/_rels/workbook.xml.rels",
        "xl/styles.xml",
        "xl/worksheets/sheet1.xml",
        "xl/worksheets/sheet2.xml",
        "xl/worksheets/sheet3.xml",
    }

    for p_str, expect_names in ((xlsx_3col, True), (xlsx_1col, False)):
        with zipfile.ZipFile(p_str, "r") as zf:
            assert zf.testzip() is None
            assert set(zf.namelist()) == expected_entries
            for name in expected_entries:
                ET.fromstring(zf.read(name))
            wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
            assert "Detailed CO Attainment" in wb_xml
            assert "Summary CO Attainment" in wb_xml
            assert "CO-PO &amp; PSO Attainment" in wb_xml
            s1_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            s2_xml = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
            assert "Class Average" in s2_xml
            if expect_names:
                assert "Alice" in s1_xml and "alice@example.edu" in s2_xml
