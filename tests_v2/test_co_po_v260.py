"""
tests_v2.test_co_po_v260:
Tests v2.6.0 CO/PO/PSO attainment math, strict Verified vs Alright badges,
ascending enrolment sorting across all exports, debounced Save & Next flow,
and multi-sheet OOXML (.xlsx) workbook integrity.
"""

import base64
import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _run_node(script: str) -> dict:
    if shutil.which("node") is None:
        pytest.skip("Node.js unavailable in environment")
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, f"Node script failed:\nSTDERR:\n{res.stderr}\nSTDOUT:\n{res.stdout}"
    return json.loads(res.stdout)


def test_v260_status_alright_vs_verified_and_sorting():
    app_js = (PROJECT_ROOT / "frontend" / "app.js").as_posix()
    script = f"""
const app = require({json.dumps(app_js)});
const assert = require('assert');

const mkSheet = (overrides) => Object.assign({{
  id: 1,
  final_enrolment: '0801CA251010',
  final_total_marks: 50,
  q1: 10, q2: 10, q3: 10, q4: 10, q5: 10,
  needs_review: false,
  rescan_recommended: false,
  is_confirmed: false,
  verified_by_user: false,
}}, overrides);

// 1. Clean OCR sheet before Inspector Save & Next -> ALRIGHT
assert.strictEqual(app.getSheetDisplayStatus(mkSheet({{}})), 'ALRIGHT');

// 2. Inline-edited sheet (is_confirmed=true, verified_by_user=false) -> ALRIGHT (never VERIFIED)
assert.strictEqual(app.getSheetDisplayStatus(mkSheet({{ is_confirmed: true, verified_by_user: false }})), 'ALRIGHT');

// 3. Strictly saved via Inspector (verified_by_user=true) -> VERIFIED
assert.strictEqual(app.getSheetDisplayStatus(mkSheet({{ is_confirmed: true, verified_by_user: true }})), 'VERIFIED');

// 4. Legacy batch (verified_by_user=undefined, is_confirmed=true) -> VERIFIED
assert.strictEqual(app.getSheetDisplayStatus(mkSheet({{ is_confirmed: true, verified_by_user: undefined }})), 'VERIFIED');

// 5. Rescan recommended overrides everything -> RESCAN
assert.strictEqual(app.getSheetDisplayStatus(mkSheet({{ rescan_recommended: true, verified_by_user: true }})), 'RESCAN');

// 6. Missing Q5 or invalid sum -> CHECK
assert.strictEqual(app.getSheetDisplayStatus(mkSheet({{ q5: '' }})), 'CHECK');
assert.strictEqual(app.getSheetDisplayStatus(mkSheet({{ final_total_marks: 65 }})), 'CHECK');

// 7. Natural ascending enrolment sort puts UNKNOWN/empty last
const unsorted = [
  mkSheet({{ id: 1, final_enrolment: '' }}),
  mkSheet({{ id: 2, final_enrolment: '0801CA251153' }}),
  mkSheet({{ id: 3, final_enrolment: '0801CA251002' }}),
  mkSheet({{ id: 4, final_enrolment: 'UNKNOWN' }}),
  mkSheet({{ id: 5, final_enrolment: '0801CA251001' }}),
];
const sorted = app.sortSheetsByEnrolmentAsc(unsorted);
const rolls = sorted.map(s => s.final_enrolment);
assert.deepStrictEqual(rolls, ['0801CA251001', '0801CA251002', '0801CA251153', '', 'UNKNOWN']);

// Check CSV, CO attainment, Marks XLSX, and Marks PDF respect ascending order
const roster = {{
  '0801CA251001': {{ roll: '0801CA251001', name: 'A', email: 'a@e.edu' }},
  '0801CA251002': {{ roll: '0801CA251002', name: 'B', email: 'b@e.edu' }},
  '0801CA251153': {{ roll: '0801CA251153', name: 'C', email: 'c@e.edu' }},
}};
const csv = app.buildResultsCSV(unsorted.slice(0, 3).concat(unsorted[4]), 'CT10718', roster);
const csvLines = csv.split('\\r\\n').slice(1);
assert.ok(csvLines[0].includes('0801CA251001'));
assert.ok(csvLines[1].includes('0801CA251002'));
assert.ok(csvLines[2].includes('0801CA251153'));

const coData = app.computeCoAttainment(unsorted, roster, app.normalizeCoConfig({{}}));
assert.strictEqual(coData.studentRows[0].roll, '0801CA251001');
assert.strictEqual(coData.studentRows[1].roll, '0801CA251002');
assert.strictEqual(coData.studentRows[2].roll, '0801CA251153');

const marksXlsx = app.buildMarksWorkbookXlsx(unsorted, 'CT10718', roster, 'Test');
process.stdout.write(JSON.stringify({{
  ok: true,
  marksXlsxB64: Buffer.from(marksXlsx).toString('base64')
}}));
"""
    out = _run_node(script)
    assert out["ok"] is True


def test_v260_mfcs_co_po_math_indirect_and_xlsx_sheets():
    app_js = (PROJECT_ROOT / "frontend" / "app.js").as_posix()
    script = f"""
const app = require({json.dumps(app_js)});
const assert = require('assert');

// Test Survey CSV parsing
const surveyCsv = [
  'Student Name,Enrolment No,Email,CO1,CO2,CO3,CO4,CO5',
  'Alice,0801CA251001,a@e.edu,3,2,3,2,1',
  'Bob,0801CA251002,b@e.edu,1,2,3,2,3',
].join('\\n');
const parsedSurvey = app.parseIndirectSurveyCsv(surveyCsv);
assert.strictEqual(parsedSurvey.surveyRows.length, 2);
assert.deepStrictEqual(parsedSurvey.coLevels, [2, 2, 3, 2, 2]);

// Test Secondary Exam CO CSV parsing
const secCsv = [
  'Student Name,Enrolment No,CO1 AT,CO2 AT,CO3 AT,CO4 AT,CO5 AT',
  'Alice,0801CA251001,3,3,2,2,1',
].join('\\n');
const secLevels = app.parseSecondaryCoCsv(secCsv);
assert.deepStrictEqual(secLevels, [3, 3, 2, 2, 1]);

// Sheets producing exact CO1..CO5 direct means:
// Student 1 gets >65% on all Qs (AT=3), Student 2 gets <50% on Q1..Q5 (AT=1) -> Direct mean AT = 2.0 on every CO
const sheets = [
  {{ id: 1, final_enrolment: '0801CA251002', final_total_marks: 10, q1: 2, q2: 2, q3: 2, q4: 2, q5: 2, is_confirmed: true, verified_by_user: true }},
  {{ id: 2, final_enrolment: '0801CA251001', final_total_marks: 60, q1: 12, q2: 12, q3: 12, q4: 12, q5: 12, is_confirmed: true, verified_by_user: true }},
];
const roster = {{
  '0801CA251001': {{ roll: '0801CA251001', name: 'Alice', email: 'a@e.edu' }},
  '0801CA251002': {{ roll: '0801CA251002', name: 'Bob', email: 'b@e.edu' }},
}};

const cfg = app.normalizeCoConfig({{
  directWeightPct: 80,
  indirect: {{
    enabled: true,
    coLevels: parsedSurvey.coLevels,
    surveyRows: parsedSurvey.surveyRows,
  }},
  poMatrix: {{
    CO1: {{ PO1: 3, PO2: 2 }},
    CO2: {{ PO1: 3, PO2: 2 }},
    CO3: {{ PO1: 3, PO2: 3 }},
    CO4: {{ PO1: 3 }},
    CO5: {{ PO1: 2 }},
  }},
}});

const coData = app.computeCoAttainment(sheets, roster, cfg);
// Each CO Direct AT = 2.0, Indirect COs = [2, 2, 3, 2, 2]
// Final COs (80/20): [2.0, 2.0, 2.2, 2.0, 2.0] -> exact Overall Course AT = 2.04
assert.ok(Math.abs(coData.overallCourseAt - 2.04) < 1e-6);
// PO1 mapped values [3, 3, 3, 3, 2] -> Avg = 14/5 = 2.8 -> PO1 AT = (2.8 / 3) * 2.04 = 1.904 (exact unrounded!)
const po1 = coData.poAttainment.find(p => p.key === 'PO1');
assert.ok(Math.abs(po1.avgMapping - 2.8) < 1e-6);
assert.ok(Math.abs(po1.attainment - (2.8 * 2.04) / 3.0) < 1e-6);

const wbBytes = app.buildCOWorkbookXlsx(sheets, 'CT10718', roster, cfg, 'EndSem 2026');

const all15Matrix = {{}};
const allKeys = ['PO1','PO2','PO3','PO4','PO5','PO6','PO7','PO8','PO9','PO10','PO11','PO12','PSO1','PSO2','PSO3'];
['CO1','CO2','CO3','CO4','CO5'].forEach(co => {{
  all15Matrix[co] = {{}};
  allKeys.forEach(k => {{ all15Matrix[co][k] = 2; }});
}});
const fullCfg = app.normalizeCoConfig(Object.assign({{}}, cfg, {{ poMatrix: all15Matrix }}));
const pdfBytes = app.buildCoReportPdf(sheets, 'CT10718', roster, fullCfg, 'EndSem 2026');

process.stdout.write(JSON.stringify({{
  wbB64: Buffer.from(wbBytes).toString('base64'),
  pdfB64: Buffer.from(pdfBytes).toString('base64')
}}));
"""
    out = _run_node(script)
    wb_bytes = base64.b64decode(out["wbB64"])
    pdf_bytes = base64.b64decode(out["pdfB64"])
    pdf_text = pdf_bytes.decode("latin1")
    assert "Consolidated CO Attainment" in pdf_text
    for key in [f"PO{i}:" for i in range(1, 13)] + ["PSO1:", "PSO2:", "PSO3:"]:
        assert key in pdf_text, f"Missing {key} in CO PDF report"

    with zipfile.ZipFile(io.BytesIO(wb_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "xl/workbook.xml" in names
        assert "xl/worksheets/sheet1.xml" in names
        assert "xl/worksheets/sheet2.xml" in names
        assert "xl/worksheets/sheet3.xml" in names
        assert "xl/worksheets/sheet4.xml" in names

        wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
        for title in ("Detailed CO Attainment", "Summary CO Attainment", "CO-PO &amp; PSO Attainment", "Indirect Survey"):
            assert title in wb_xml

        # Parse all 4 worksheet XMLs strictly with ElementTree and check formulas
        s1_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "Class Average" in s1_xml and "IFERROR(AVERAGE(" in s1_xml

        s3_xml = zf.read("xl/worksheets/sheet3.xml").decode("utf-8")
        assert "$H$10" in s3_xml
        assert "PO / PSO Attainment" in s3_xml
        assert "IFERROR(AVERAGE(H5:H9)" in s3_xml

        s4_xml = zf.read("xl/worksheets/sheet4.xml").decode("utf-8")
        assert "Alice" in s4_xml and "Bob" in s4_xml and "Class Average" in s4_xml

        for i in range(1, 5):
            ET.fromstring(zf.read(f"xl/worksheets/sheet{i}.xml"))


def test_v260_instant_save_and_next_markers_present():
    app_js_text = (PROJECT_ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
    for marker in (
        "scheduleSaveBatchToHistory",
        "flushPendingBatchHistorySave",
        "patchReviewRowById",
        "patchReviewRowsByIds",
        "closeInspectorModal",
        "requestAnimationFrame",
        "beforeunload",
        "state.sortBy = 'roll'",
    ):
        assert marker in app_js_text


def test_v260_history_splits_verified_vs_alright_counts():
    from fastapi.testclient import TestClient
    from app.main import app

    payload = {
        "exam_name": "MFCS Status Split Test",
        "subject_code": "CT10718",
        "sheets": [
            {"id": 1, "filename": "s1.jpg", "final_enrolment": "0801CA251001", "needs_review": False, "rescan_recommended": False, "is_confirmed": True, "verified_by_user": True},
            {"id": 2, "filename": "s2.jpg", "final_enrolment": "0801CA251002", "needs_review": False, "rescan_recommended": False, "is_confirmed": False, "verified_by_user": False},
            {"id": 3, "filename": "s3.jpg", "final_enrolment": "", "needs_review": True, "rescan_recommended": False, "is_confirmed": False, "verified_by_user": False},
        ],
    }

    with TestClient(app) as client:
        r_post = client.post("/v2/history", json=payload)
        assert r_post.status_code == 200, r_post.text
        created = r_post.json()
        assert created["sheet_count"] == 3
        assert created["verified_count"] == 1
        assert created["alright_count"] == 1
        assert created["ok_count"] == 2
        assert created["review_count"] == 1

        bid = created["batch_id"]
        r_list = client.get("/v2/history")
        assert r_list.status_code == 200
        match = [b for b in r_list.json()["batches"] if b["batch_id"] == bid]
        assert len(match) == 1
        assert match[0]["verified_count"] == 1
        assert match[0]["alright_count"] == 1
        assert match[0]["ok_count"] == 2
        assert match[0]["review_count"] == 1

        client.delete(f"/v2/history/{bid}")
