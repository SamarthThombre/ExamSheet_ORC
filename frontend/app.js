/**
 * Sheet Data Extractor — Teacher Verification Portal
 * Frontend Application Logic (OCR v2)
 */

(function () {
  'use strict';

  // ============================================================================
  // Application State
  // ============================================================================
  const defaultApiBaseUrl =
    typeof window !== 'undefined' &&
    window.location &&
    window.location.protocol &&
    window.location.protocol.startsWith('http')
      ? window.location.origin
      : 'http://localhost:8000';

  const CO_STORAGE_KEY = 'examscan_co_config_v1';

  function defaultCoQuestions(defaultMax = 14) {
    const m = Number(defaultMax) > 0 ? Number(defaultMax) : 14;
    return [1, 2, 3, 4, 5].map(q => ({ q, co: `CO${q}`, maxMarks: m }));
  }

  const PO_KEYS = [
    'PO1', 'PO2', 'PO3', 'PO4', 'PO5', 'PO6',
    'PO7', 'PO8', 'PO9', 'PO10', 'PO11', 'PO12',
    'PSO1', 'PSO2', 'PSO3',
  ];

  function createEmptyPoMatrix() {
    const m = {};
    for (let i = 1; i <= 5; i++) {
      const row = {};
      PO_KEYS.forEach(k => { row[k] = null; });
      m[`CO${i}`] = row;
    }
    return m;
  }

  function normalizePoMatrix(rawMatrix) {
    const base = createEmptyPoMatrix();
    if (!rawMatrix || typeof rawMatrix !== 'object') return base;
    for (let i = 1; i <= 5; i++) {
      const coKey = `CO${i}`;
      const srcRow = rawMatrix[coKey] && typeof rawMatrix[coKey] === 'object' ? rawMatrix[coKey] : {};
      PO_KEYS.forEach(k => {
        const v = Number(srcRow[k]);
        base[coKey][k] = (v === 1 || v === 2 || v === 3) ? v : null;
      });
    }
    return base;
  }

  function normalizeCoLevelsArray(arr) {
    return [0, 1, 2, 3, 4].map(i => {
      if (!Array.isArray(arr) || arr[i] === null || arr[i] === undefined || arr[i] === '') return null;
      const n = Number(arr[i]);
      if (!Number.isFinite(n)) return null;
      return Math.max(0, Math.min(3, n));
    });
  }

  function normalizeCoConfig(raw) {
    const src = raw && typeof raw === 'object' ? raw : {};
    const maxMarks = Number(src.maxMarks) > 0 ? Number(src.maxMarks) : 14;
    const l3Pct = Number.isFinite(Number(src.l3Pct)) ? Number(src.l3Pct) : 65;
    const l2Pct = Number.isFinite(Number(src.l2Pct)) ? Number(src.l2Pct) : 50;
    const rawQs = Array.isArray(src.questions) ? src.questions : [];
    const questions = [1, 2, 3, 4, 5].map((qNum, idx) => {
      const found = rawQs.find(item => Number(item && item.q) === qNum) || rawQs[idx] || {};
      const coStr = /^CO[1-5]$/i.test(String(found.co || '')) ? String(found.co).toUpperCase() : `CO${qNum}`;
      const qMax = Number(found.maxMarks) > 0 ? Number(found.maxMarks) : maxMarks;
      return { q: qNum, co: coStr, maxMarks: qMax };
    });

    const rawInd = src.indirect && typeof src.indirect === 'object' ? src.indirect : {};
    const indEnabled = Boolean(rawInd.enabled);
    const surveyRows = Array.isArray(rawInd.surveyRows)
      ? rawInd.surveyRows.map(r => ({
        roll: String((r && r.roll) || '').trim().toUpperCase(),
        name: String((r && r.name) || '').trim(),
        email: String((r && r.email) || '').trim(),
        q: [0, 1, 2, 3, 4].map(qi => {
          const val = r && Array.isArray(r.q) ? Number(r.q[qi]) : NaN;
          return Number.isFinite(val) ? Math.max(0, Math.min(3, val)) : null;
        }),
      }))
      : [];

    const rawSec = src.secondaryCo && typeof src.secondaryCo === 'object' ? src.secondaryCo : {};
    const rawSecWeight = Number(rawSec.weightPct);
    const secWeightPct = Number.isFinite(rawSecWeight) ? Math.max(0, Math.min(100, rawSecWeight)) : 30;

    const rawDirectW = Number(src.directWeightPct);
    const directWeightPct = Number.isFinite(rawDirectW)
      ? Math.max(0, Math.min(100, rawDirectW))
      : (indEnabled ? 80 : 100);

    return {
      maxMarks,
      l3Pct,
      l2Pct,
      questions,
      directWeightPct,
      indirect: {
        enabled: indEnabled,
        coLevels: normalizeCoLevelsArray(rawInd.coLevels),
        surveyRows,
      },
      secondaryCo: {
        enabled: Boolean(rawSec.enabled),
        label: String(rawSec.label || 'Internal Exam').trim() || 'Internal Exam',
        coLevels: normalizeCoLevelsArray(rawSec.coLevels),
        weightPct: secWeightPct,
      },
      poMatrix: normalizePoMatrix(src.poMatrix),
    };
  }

  function parseCsvRowsSimple(text) {
    return String(text || '')
      .split(/\r?\n/)
      .map(line => {
        const out = [];
        let cur = '';
        let inQuotes = false;
        for (let i = 0; i < line.length; i++) {
          const ch = line[i];
          if (ch === '"') {
            if (inQuotes && line[i + 1] === '"') {
              cur += '"';
              i++;
            } else {
              inQuotes = !inQuotes;
            }
          } else if (ch === ',' && !inQuotes) {
            out.push(cur.trim());
            cur = '';
          } else {
            cur += ch;
          }
        }
        out.push(cur.trim());
        return out;
      })
      .filter(cols => cols.some(c => c !== ''));
  }

  function parseIndirectSurveyCsv(csvText) {
    const rows = parseCsvRowsSimple(csvText);
    if (rows.length === 0) return { surveyRows: [], coLevels: [null, null, null, null, null] };

    const hdr = rows[0].map(h => h.toLowerCase());
    const hasHeader = hdr.some(h => /roll|enrol|name|email|co1|q1|rating/.test(h));
    const dataRows = hasHeader ? rows.slice(1) : rows;

    let rollIdx = hdr.findIndex(h => /enrol|roll/.test(h));
    let nameIdx = hdr.findIndex(h => /name/.test(h) && !/user/.test(h));
    let emailIdx = hdr.findIndex(h => /email|mail/.test(h));
    const qIndices = [];
    for (let qi = 1; qi <= 5; qi++) {
      const idx = hdr.findIndex(h => new RegExp(`(^|[^a-z0-9])(co|q)\\s*${qi}([^a-z0-9]|$)`, 'i').test(h));
      if (idx !== -1) qIndices.push(idx);
    }

    const surveyRows = [];
    const sums = [0, 0, 0, 0, 0];
    const counts = [0, 0, 0, 0, 0];

    dataRows.forEach(cols => {
      let qVals = [];
      if (qIndices.length === 5) {
        qVals = qIndices.map(ci => Number(cols[ci]));
      } else {
        const numericTail = [];
        for (let c = cols.length - 1; c >= 0 && numericTail.length < 5; c--) {
          const n = Number(cols[c]);
          if (cols[c] !== '' && Number.isFinite(n) && n >= 0 && n <= 3) {
            numericTail.unshift(n);
          }
        }
        qVals = numericTail.length === 5 ? numericTail : [NaN, NaN, NaN, NaN, NaN];
      }
      const cleanQ = [0, 1, 2, 3, 4].map(i => {
        const n = qVals[i];
        if (!Number.isFinite(n) || n < 0 || n > 3) return null;
        sums[i] += n;
        counts[i]++;
        return n;
      });
      if (cleanQ.every(v => v === null)) return;
      const roll = rollIdx >= 0 ? String(cols[rollIdx] || '').trim().toUpperCase() : String(cols[0] || '').trim().toUpperCase();
      const name = nameIdx >= 0 ? String(cols[nameIdx] || '').trim() : '';
      const email = emailIdx >= 0 ? String(cols[emailIdx] || '').trim() : '';
      surveyRows.push({ roll, name, email, q: cleanQ });
    });

    const coLevels = [0, 1, 2, 3, 4].map(i => (counts[i] > 0 ? sums[i] / counts[i] : null));
    return { surveyRows, coLevels };
  }

  function parseSecondaryCoCsv(csvText) {
    const rows = parseCsvRowsSimple(csvText);
    const levels = [null, null, null, null, null];
    if (rows.length === 0) return levels;

    const hdr = rows[0].map(h => h.toLowerCase());
    const coColIndices = [1, 2, 3, 4, 5].map(i =>
      hdr.findIndex(h => new RegExp(`^co${i}(\\s*at)?$`, 'i').test(h))
    );
    if (coColIndices.every(i => i >= 0)) {
      const sums = [0, 0, 0, 0, 0];
      const cnts = [0, 0, 0, 0, 0];
      rows.slice(1).forEach(cols => {
        if (/class\s*average/i.test(cols.join(' '))) return;
        coColIndices.forEach((ci, idx) => {
          const n = Number(cols[ci]);
          if (cols[ci] !== '' && Number.isFinite(n) && n >= 0 && n <= 3) {
            sums[idx] += n;
            cnts[idx]++;
          }
        });
      });
      return [0, 1, 2, 3, 4].map(i => (cnts[i] > 0 ? sums[i] / cnts[i] : null));
    }

    rows.forEach(cols => {
      const m = /^CO([1-5])$/i.exec(cols[0] || '');
      if (m) {
        const coIdx = parseInt(m[1], 10) - 1;
        const meanCol = hdr.findIndex(h => /mean|final|at|level/.test(h));
        const val = meanCol >= 0 ? Number(cols[meanCol]) : cols.slice(1).map(Number).find(v => Number.isFinite(v) && v >= 0 && v <= 3);
        if (Number.isFinite(val)) levels[coIdx] = Math.max(0, Math.min(3, val));
      }
    });
    return levels;
  }

  function loadSavedCoConfig() {
    if (typeof localStorage === 'undefined') return normalizeCoConfig({});
    try {
      const raw = localStorage.getItem(CO_STORAGE_KEY);
      if (raw) return normalizeCoConfig(JSON.parse(raw));
    } catch (e) {}
    return normalizeCoConfig({});
  }

  function persistCoConfig(cfg) {
    if (typeof localStorage === 'undefined') return;
    try {
      localStorage.setItem(CO_STORAGE_KEY, JSON.stringify(normalizeCoConfig(cfg)));
    } catch (e) {}
  }

  const state = {
    apiBaseUrl: defaultApiBaseUrl,
    apiKey: 'ep_admin_master_secret_key_deploy2',
    currentBatchId: null,
    historySearchQuery: '',
    examName: 'Mid-Term Exam 2026',
    subjectCodeDeclared: '',
    rosterList: [], // array of roll strings
    rosterDetails: {}, // map roll -> { roll, name, email }
    coConfig: loadSavedCoConfig(),
    coExpanded: false,
    inspectorZoom: 1.0,
    inspectorBaseW: 380,
    activeOverlayField: null,
    stagedFiles: [], // array of File objects
    stagedObjectUrls: [],
    processedSheets: [], // array of sheet results
    activeFilter: 'ALL', // 'ALL' | 'VERIFIED' | 'ALRIGHT' | 'CHECK' | 'RESCAN'
    searchQuery: '',
    sortBy: 'roll', // 'roll' | 'id' | 'marks' | 'status'
    sortDir: 'asc',
    currentInspectIndex: -1,
    isProcessing: false,
    cancelRequested: false,
    batchConsensusMismatch: false,
    missingRosterRolls: [],
  };

  // ============================================================================
  // Reason Mapper (Matches Android ReasonMapper.kt + prefix support)
  // ============================================================================
  const ReasonMapper = {
    toPlainLanguage(code) {
      if (!code) return '';
      const c = String(code).trim();
      const upper = c.toUpperCase();

      if (upper.startsWith('DUPLICATE_ENROLMENT')) {
        return 'Another sheet has the same roll number';
      }
      if (upper.startsWith('ROLL_OUT_OF_RANGE')) {
        return 'Roll number looks outside usual range';
      }
      if (upper.startsWith('COHORT_OUTLIER')) {
        return 'Admission year in roll number looks unusual';
      }
      if (upper.startsWith('ROLL_OUTLIER')) {
        return 'Roll serial number looks unusual for this batch';
      }
      if (upper.startsWith('INVALID_PREFIX') || upper.startsWith('PREFIX_')) {
        return 'Roll number prefix looks wrong';
      }
      if (upper.startsWith('LOW_CONFIDENCE') || upper.startsWith('LOW_CONF')) {
        return 'Handwriting is hard to read, please check';
      }
      if (upper.startsWith('READ_NOT_IN_ROSTER')) {
        return 'Not in the class list';
      }
      if (upper.startsWith('RHS_MISSING')) {
        return 'Total marks looks incomplete';
      }
      if (upper.startsWith('OUT_OF_RANGE')) {
        return 'Marks outside 0 to 70';
      }
      if (upper.startsWith('MARKS_SUM_POSSIBLE_GRACE')) {
        return 'Total includes possible +1/+2 grace marks';
      }
      if (upper.startsWith('MARKS_SUM_MISMATCH')) {
        return 'Q1–Q5 sum does not match Total Marks';
      }
      if (upper.startsWith('POOR_GRID_ALIGNMENT')) {
        return 'Marks table alignment needs check';
      }
      if (upper.startsWith('NON_HALF_MULTIPLE')) {
        return 'Unusual fractional mark detected';
      }
      if (upper.startsWith('TOTAL_MARKS_REVIEW')) {
        return 'Total marks formula needs verification';
      }
      if (upper.startsWith('Q_MARKS_REVIEW')) {
        return 'Question marks cell needs verification';
      }
      if (upper.startsWith('NO_KNOWN_CODE_MATCH')) {
        return 'Subject code not recognized';
      }
      if (upper.startsWith('LOW_COMB_QUALITY') || upper.startsWith('CROP_STATUS_')) {
        return 'Roll box alignment is faint, please check';
      }
      if (
        upper === 'SHEET_NOT_RECOGNISED' ||
        upper.startsWith('PAGE_CUT_OFF') ||
        upper.startsWith('PAGE_') ||
        upper === 'UNKNOWN_LAYOUT' ||
        upper === 'NO_VALUES'
      ) {
        return 'Sheet not recognised. Scan the whole Format 1 cover sheet clearly.';
      }
      if (
        upper.startsWith('RESCAN_RECOMMENDED') ||
        upper.startsWith('COMB_TOUCHES_PAGE_EDGE') ||
        upper.startsWith('COMB_NOT_FULLY_DETECTED')
      ) {
        return 'Sheet not recognised. Scan the whole Format 1 cover sheet clearly.';
      }
      if (upper.startsWith('PAGE_CUT_OFF_OR_UNRECOGNISED')) {
        return 'Sheet not recognised. Scan the whole Format 1 cover sheet clearly.';
      }
      if (upper.startsWith('EXCESSIVE_SKEW') || upper.startsWith('HIGH_SKEW')) {
        return 'Page is tilted. Rescan recommended';
      }
      return c;
    },
    isRescanFlag(code) {
      if (!code) return false;
      const upper = String(code).trim().toUpperCase();
      return (
        upper === 'SHEET_NOT_RECOGNISED' ||
        upper.startsWith('PAGE_') ||
        upper === 'UNKNOWN_LAYOUT' ||
        upper === 'NO_VALUES' ||
        upper.startsWith('RESCAN_RECOMMENDED') ||
        upper.startsWith('COMB_TOUCHES_PAGE_EDGE') ||
        upper.startsWith('COMB_NOT_FULLY_DETECTED') ||
        upper.startsWith('PAGE_CUT_OFF_OR_UNRECOGNISED') ||
        upper.startsWith('EXCESSIVE_SKEW') ||
        upper.startsWith('HIGH_SKEW') ||
        upper === 'API_ERROR'
      );
    },
    getTagCategory(code) {
      if (!code) return 'info';
      const upper = String(code).trim().toUpperCase();
      if (this.isRescanFlag(code)) {
        return 'rescan';
      }
      // Subject code flags are informational only and never affect sheet status
      if (upper.startsWith('NO_KNOWN_CODE_MATCH') || upper.includes('SUBJECT_CODE') || upper.startsWith('SUBJECT_')) {
        return 'info';
      }
      // Recognized review flags
      if (
        upper.startsWith('DUPLICATE_ENROLMENT') ||
        upper.startsWith('ROLL_OUT_OF_RANGE') ||
        upper.startsWith('COHORT_OUTLIER') ||
        upper.startsWith('ROLL_OUTLIER') ||
        upper.startsWith('INVALID_PREFIX') ||
        upper.startsWith('PREFIX_') ||
        upper.startsWith('LOW_CONFIDENCE') ||
        upper.startsWith('LOW_CONF') ||
        upper.startsWith('READ_NOT_IN_ROSTER') ||
        upper.startsWith('RHS_MISSING') ||
        upper.startsWith('OUT_OF_RANGE') ||
        upper.startsWith('MARKS_SUM_') ||
        upper.startsWith('POOR_GRID_ALIGNMENT') ||
        upper.startsWith('NON_HALF_MULTIPLE') ||
        upper.startsWith('TOTAL_MARKS_REVIEW') ||
        upper.startsWith('Q_MARKS_REVIEW') ||
        upper.startsWith('LOW_COMB_QUALITY') ||
        upper.startsWith('CROP_STATUS_') ||
        upper.startsWith('ALIGNMENT_') ||
        upper === 'NEEDS_REVIEW'
      ) {
        return 'check';
      }
      // All other unknown codes: display in small grey text
      return 'info';
    }
  };

  function summarizeSheetReasons(reviewReasons, rescanRecommended = false, errorLimit = 4) {
    const rank = { rescan: 3, check: 2, info: 1 };
    const byText = new Map();
    (reviewReasons || []).forEach(code => {
      const plain = ReasonMapper.toPlainLanguage(code);
      if (!plain) return;
      const cat = ReasonMapper.getTagCategory(code);
      const existing = byText.get(plain);
      if (!existing || rank[cat] > rank[existing.cat]) {
        byText.set(plain, { text: plain, cat });
      }
    });

    const unique = Array.from(byText.values());
    const fullTooltip = unique.map(u => u.text).join('\n');
    const isCollapsed = unique.length >= errorLimit;
    const summaryCat = (rescanRecommended || unique.some(u => u.cat === 'rescan'))
      ? 'rescan'
      : (unique.some(u => u.cat === 'check') ? 'check' : 'info');
    const summaryText = isCollapsed
      ? (summaryCat === 'rescan'
          ? `Multiple errors (${unique.length}) — Rescan / Inspect sheet`
          : `Multiple errors (${unique.length}) — Inspect sheet`)
      : '';

    return {
      unique,
      isCollapsed,
      summaryCat,
      summaryText,
      fullTooltip,
    };
  }

  function compareSheetsByEnrolment(a, b) {
    const ra = String((a && a.final_enrolment) || '').trim().toUpperCase();
    const rb = String((b && b.final_enrolment) || '').trim().toUpperCase();
    const aEmpty = !ra || ra === 'UNKNOWN' || ra === 'NONE';
    const bEmpty = !rb || rb === 'UNKNOWN' || rb === 'NONE';
    if (aEmpty !== bEmpty) return aEmpty ? 1 : -1;
    if (!aEmpty && ra !== rb) {
      const cmp = ra.localeCompare(rb, undefined, { numeric: true, sensitivity: 'base' });
      if (cmp !== 0) return cmp;
    }
    return (Number(a && a.id) || 0) - (Number(b && b.id) || 0);
  }

  function sortSheetsByEnrolmentAsc(sheets) {
    return [...(sheets || [])].sort(compareSheetsByEnrolment);
  }

  function buildOtherRollsMap(sheets) {
    const counts = new Map();
    (sheets || []).forEach(s => {
      const r = String((s && s.final_enrolment) || '').trim().toUpperCase();
      if (r && r !== 'UNKNOWN' && r !== 'NONE') {
        counts.set(r, (counts.get(r) || 0) + 1);
      }
    });
    return counts;
  }

  function getSheetDisplayStatus(sheet, opts = {}) {
    if (!sheet || sheet.rescan_recommended) return 'RESCAN';
    const isConfirmed = Boolean(sheet.is_confirmed);
    if (sheet.needs_review && !isConfirmed) return 'CHECK';

    const rosterDetails = opts.rosterDetails || (typeof state !== 'undefined' && state.rosterDetails) || {};
    const rosterList = opts.rosterList || (typeof state !== 'undefined' && state.rosterList) || [];
    const declaredSubjectCode = opts.declaredSubjectCode !== undefined
      ? opts.declaredSubjectCode
      : ((typeof state !== 'undefined' && state.subjectCodeDeclared) || '');
    const roll = String(sheet.final_enrolment || '').trim().toUpperCase();
    let otherRolls = Array.isArray(opts.otherRolls) ? opts.otherRolls : null;
    if (!otherRolls && opts.rollCounts instanceof Map && roll) {
      otherRolls = (opts.rollCounts.get(roll) || 0) > 1 ? [roll] : [];
    }
    if (!otherRolls) otherRolls = [];

    const rInfo = (roll && rosterDetails[roll]) ? rosterDetails[roll] : {};
    const studentName = (sheet.student_name || rInfo.name || '').trim();
    const sheetSubjectCode = sheet.subject_code ? (sheet.subject_code.matched_code || sheet.subject_code.value || '') : '';
    const qVals = [1, 2, 3, 4, 5].map(n => sheet[`q${n}`]);

    const health = evaluateInspectorSheetHealth({
      roll,
      studentName,
      qRawValues: qVals,
      totalRaw: sheet.final_total_marks,
      otherRolls,
      rosterList,
      declaredSubjectCode,
      sheetSubjectCode,
      rescanRecommended: false,
      isConfirmed,
      maxPerQ: opts.maxPerQ || 14,
    });
    if (!health.isOk) return 'CHECK';

    const reasons = Array.isArray(sheet.review_reasons) ? sheet.review_reasons : [];
    if (reasons.some(r => {
      const u = String(r || '').toUpperCase();
      return u === 'DUPLICATE_ENROLMENT' || u === 'READ_NOT_IN_ROSTER' || u === 'COHORT_OUTLIER' || u === 'ROLL_OUTLIER' || u === 'OUT_OF_RANGE' || u === 'MARKS_SUM_MISMATCH';
    })) {
      return 'CHECK';
    }

    const isUserVerified = sheet.verified_by_user === true || (sheet.verified_by_user === undefined && isConfirmed);
    return isUserVerified ? 'VERIFIED' : 'ALRIGHT';
  }

  function buildResultsCSV(sheets, declaredSubjectCode, rosterDetails) {
    const headers = [
      'subject_code',
      'enrolment_no',
      'student_name',
      'marks',
      'q1',
      'q2',
      'q3',
      'q4',
      'q5'
    ];

    const detailsMap = rosterDetails || {};
    const escapeCsv = (val) => {
      if (val === null || val === undefined) return '';
      const str = String(val);
      if (str.includes(',') || str.includes('"') || str.includes('\n')) {
        return `"${str.replace(/"/g, '""')}"`;
      }
      return str;
    };

    const sortedSheets = sortSheetsByEnrolmentAsc(sheets);
    const rows = sortedSheets.map(s => {
      const subjectCode = declaredSubjectCode || (s.subject_code ? (s.subject_code.matched_code || s.subject_code.value || '') : '');
      const enrolmentNo = s.final_enrolment || '';
      const rollKey = String(enrolmentNo).trim().toUpperCase();
      const rInfo = (rollKey && detailsMap[rollKey]) ? detailsMap[rollKey] : {};
      const studentName = (s.student_name || rInfo.name || '').trim();
      const marks = s.final_total_marks !== undefined && s.final_total_marks !== null ? s.final_total_marks : '';
      const q1 = (s.q1 !== undefined && s.q1 !== null) ? s.q1 : '';
      const q2 = (s.q2 !== undefined && s.q2 !== null) ? s.q2 : '';
      const q3 = (s.q3 !== undefined && s.q3 !== null) ? s.q3 : '';
      const q4 = (s.q4 !== undefined && s.q4 !== null) ? s.q4 : '';
      const q5 = (s.q5 !== undefined && s.q5 !== null) ? s.q5 : '';

      return [
        escapeCsv(subjectCode),
        escapeCsv(enrolmentNo),
        escapeCsv(studentName),
        escapeCsv(marks),
        escapeCsv(q1),
        escapeCsv(q2),
        escapeCsv(q3),
        escapeCsv(q4),
        escapeCsv(q5)
      ].join(',');
    });

    return [headers.join(','), ...rows].join('\r\n');
  }

  // ============================================================================
  // CO Attainment Analytics & Zero-Dependency Pure-JS OOXML (.xlsx) Builder
  // ============================================================================
  function parseMarkNum(val) {
    if (val === null || val === undefined || val === '') return null;
    const n = Number(val);
    return Number.isFinite(n) ? n : null;
  }

  function computeCoAttainment(sheets, rosterDetails, coConfig) {
    const cfg = normalizeCoConfig(coConfig);
    const { maxMarks, l3Pct, l2Pct, questions } = cfg;
    const detailsMap = rosterDetails || {};

    const coStats = [1, 2, 3, 4, 5].map(idx => {
      const targetCo = `CO${idx}`;
      const mappedQs = questions.filter(item => item.co === targetCo);
      const qLabel = mappedQs.length > 0 ? mappedQs.map(m => `Q${m.q}`).join(', ') : '—';
      const coMaxTotal = mappedQs.length > 0 ? mappedQs.reduce((acc, m) => acc + m.maxMarks, 0) : maxMarks;
      return {
        co: targetCo,
        question: qLabel,
        maxMarks: coMaxTotal,
        attempted: 0,
        sumMarks: 0,
        sumPct: 0,
        sumAt: 0,
        l3: 0,
        l2: 0,
        l1: 0,
        avgMarks: null,
        avgPct: null,
        meanAt: null,
      };
    });

    const sortedSheets = sortSheetsByEnrolmentAsc(sheets);
    const studentRows = sortedSheets.map(s => {
      const roll = String(s.final_enrolment || '').trim().toUpperCase();
      const rInfo = (roll && detailsMap[roll]) ? detailsMap[roll] : {};
      const name = (s.student_name || rInfo.name || '').trim();
      const email = (s.student_email || rInfo.email || '').trim();
      const totalMarks = parseMarkNum(s.final_total_marks);
      const qVals = [];
      for (let i = 0; i < 5; i++) {
        qVals.push(parseMarkNum(s[`q${i + 1}`]));
      }

      const coCells = [1, 2, 3, 4, 5].map((coIdx, cPos) => {
        const targetCo = `CO${coIdx}`;
        let obSum = 0;
        let tSum = 0;
        let anyAttempted = false;
        for (let qi = 0; qi < 5; qi++) {
          if (questions[qi].co === targetCo && qVals[qi] !== null) {
            obSum += qVals[qi];
            tSum += questions[qi].maxMarks;
            anyAttempted = true;
          }
        }
        if (!anyAttempted || tSum <= 0) {
          return { ob: null, t: null, pct: null, at: null };
        }
        const pct = (obSum / tSum) * 100;
        const at = pct > l3Pct ? 3 : (pct >= l2Pct ? 2 : 1);
        const st = coStats[cPos];
        st.attempted++;
        st.sumMarks += obSum;
        st.sumPct += pct;
        st.sumAt += at;
        if (at === 3) st.l3++;
        else if (at === 2) st.l2++;
        else st.l1++;
        return { ob: obSum, t: tSum, pct, at };
      });

      return { roll, name, email, totalMarks, qVals, coCells };
    });

    coStats.forEach(st => {
      if (st.attempted > 0) {
        st.avgMarks = st.sumMarks / st.attempted;
        st.avgPct = st.sumPct / st.attempted;
        st.meanAt = st.sumAt / st.attempted;
      }
    });

    const directWeightPct = cfg.indirect.enabled ? cfg.directWeightPct : 100;
    const indirectWeightPct = cfg.indirect.enabled ? (100 - directWeightPct) : 0;
    const secWeightPct = cfg.secondaryCo.enabled ? cfg.secondaryCo.weightPct : 0;

    const coConsolidated = coStats.map((st, idx) => {
      const directAt = st.meanAt;
      const secondaryAt = cfg.secondaryCo.enabled ? cfg.secondaryCo.coLevels[idx] : null;
      let blendedDirectAt = directAt;
      if (directAt !== null && secondaryAt !== null && cfg.secondaryCo.enabled) {
        blendedDirectAt = (directAt * (100 - secWeightPct) + secondaryAt * secWeightPct) / 100;
      } else if (directAt === null && secondaryAt !== null && cfg.secondaryCo.enabled) {
        blendedDirectAt = secondaryAt;
      }
      const indirectAt = cfg.indirect.enabled ? cfg.indirect.coLevels[idx] : null;
      let finalAt = blendedDirectAt;
      if (blendedDirectAt !== null && indirectAt !== null && cfg.indirect.enabled) {
        finalAt = (blendedDirectAt * directWeightPct + indirectAt * indirectWeightPct) / 100;
      }
      return {
        co: st.co,
        directAt,
        secondaryAt,
        blendedDirectAt,
        indirectAt,
        finalAt,
      };
    });

    const activeFinals = coConsolidated.filter(r => r.finalAt !== null);
    const overallCourseAt = activeFinals.length > 0
      ? activeFinals.reduce((acc, r) => acc + r.finalAt, 0) / activeFinals.length
      : null;

    const activeDirects = coStats.filter(cs => cs.meanAt !== null);
    const directCourseAt = activeDirects.length > 0
      ? activeDirects.reduce((acc, cs) => acc + cs.meanAt, 0) / activeDirects.length
      : null;

    const poAttainment = PO_KEYS.map(poKey => {
      const mappedVals = [];
      for (let i = 0; i < 5; i++) {
        const val = cfg.poMatrix[`CO${i + 1}`][poKey];
        if (val === 1 || val === 2 || val === 3) {
          mappedVals.push(val);
        }
      }
      const avgMapping = mappedVals.length > 0
        ? mappedVals.reduce((a, b) => a + b, 0) / mappedVals.length
        : null;
      const attainment = (avgMapping !== null && overallCourseAt !== null)
        ? (avgMapping / 3.0) * overallCourseAt
        : null;
      return {
        key: poKey,
        mappedCount: mappedVals.length,
        avgMapping,
        attainment,
      };
    });

    return {
      maxMarks,
      l3Pct,
      l2Pct,
      questions,
      coStats,
      studentRows,
      directWeightPct,
      indirectWeightPct,
      secondaryCo: cfg.secondaryCo,
      indirect: cfg.indirect,
      poMatrix: cfg.poMatrix,
      coConsolidated,
      directCourseAt,
      overallCourseAt,
      poAttainment,
    };
  }

  function escapeXml(str) {
    return String(str)
      .replace(/[\x00-\x08\x0B\x0C\x0E-\x1F]/g, '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&apos;');
  }

  function colIndexToLetters(idx) {
    let n = idx + 1;
    let out = '';
    while (n > 0) {
      const rem = (n - 1) % 26;
      out = String.fromCharCode(65 + rem) + out;
      n = Math.floor((n - 1) / 26);
    }
    return out;
  }

  function buildWorksheetXml(rows, colWidths = null) {
    // Each cell: null/undefined (empty), string, number, or { v, s, f }
    const colsXml = (Array.isArray(colWidths) && colWidths.length > 0)
      ? `<cols>` + colWidths.map((w, i) => `<col min="${i + 1}" max="${i + 1}" width="${w}" customWidth="1"/>`).join('') + `</cols>`
      : '';

    const rowXmls = [];
    for (let rIdx = 0; rIdx < rows.length; rIdx++) {
      const row = rows[rIdx];
      const rNum = rIdx + 1;
      const cellXmls = [];
      for (let cIdx = 0; cIdx < row.length; cIdx++) {
        const rawCell = row[cIdx];
        let val = rawCell;
        let styleId = 0;
        let formula = null;
        if (rawCell && typeof rawCell === 'object') {
          val = rawCell.v;
          styleId = rawCell.s || 0;
          formula = rawCell.f || null;
        }
        if ((val === null || val === undefined || val === '') && !formula) continue;
        const ref = `${colIndexToLetters(cIdx)}${rNum}`;
        const styleAttr = styleId > 0 ? ` s="${styleId}"` : '';
        if (formula) {
          const cachedTag = (typeof val === 'number' && Number.isFinite(val)) ? `<v>${val}</v>` : '';
          cellXmls.push(`<c r="${ref}"${styleAttr}><f>${escapeXml(formula)}</f>${cachedTag}</c>`);
        } else if (typeof val === 'number' && Number.isFinite(val)) {
          cellXmls.push(`<c r="${ref}"${styleAttr}><v>${val}</v></c>`);
        } else {
          cellXmls.push(`<c r="${ref}" t="inlineStr"${styleAttr}><is><t xml:space="preserve">${escapeXml(val)}</t></is></c>`);
        }
      }
      rowXmls.push(`<row r="${rNum}">${cellXmls.join('')}</row>`);
    }
    return `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">`
      + colsXml
      + `<sheetData>${rowXmls.join('')}</sheetData>`
      + `</worksheet>`;
  }

  const _crcTable = (() => {
    const t = new Uint32Array(256);
    for (let i = 0; i < 256; i++) {
      let c = i;
      for (let k = 0; k < 8; k++) {
        c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1);
      }
      t[i] = c >>> 0;
    }
    return t;
  })();

  function crc32Bytes(u8) {
    let c = 0xFFFFFFFF;
    for (let i = 0; i < u8.length; i++) {
      c = _crcTable[(c ^ u8[i]) & 0xFF] ^ (c >>> 8);
    }
    return (c ^ 0xFFFFFFFF) >>> 0;
  }

  function encodeUtf8Bytes(str) {
    if (typeof TextEncoder !== 'undefined') {
      return new TextEncoder().encode(str);
    }
    const esc = unescape(encodeURIComponent(str));
    const arr = new Uint8Array(esc.length);
    for (let i = 0; i < esc.length; i++) arr[i] = esc.charCodeAt(i);
    return arr;
  }

  function buildStoredZip(entries) {
    // entries: [{ name: string, data: Uint8Array }]
    const localParts = [];
    const centralParts = [];
    let offset = 0;
    const now = new Date();
    const dosTime = ((now.getHours() & 0x1F) << 11) | ((now.getMinutes() & 0x3F) << 5) | ((now.getSeconds() >> 1) & 0x1F);
    const dosDate = (((Math.max(1980, now.getFullYear()) - 1980) & 0x7F) << 9) | (((now.getMonth() + 1) & 0x0F) << 5) | (now.getDate() & 0x1F);

    for (const entry of entries) {
      const nameBytes = encodeUtf8Bytes(entry.name);
      const data = entry.data;
      const crc = crc32Bytes(data);
      const size = data.length;

      const lfh = new Uint8Array(30 + nameBytes.length);
      const lv = new DataView(lfh.buffer);
      lv.setUint32(0, 0x04034B50, true);
      lv.setUint16(4, 20, true); // version needed 2.0
      lv.setUint16(6, 0x0800, true); // UTF-8 filename flag
      lv.setUint16(8, 0, true); // store (uncompressed)
      lv.setUint16(10, dosTime, true);
      lv.setUint16(12, dosDate, true);
      lv.setUint32(14, crc, true);
      lv.setUint32(18, size, true);
      lv.setUint32(22, size, true);
      lv.setUint16(26, nameBytes.length, true);
      lv.setUint16(28, 0, true);
      lfh.set(nameBytes, 30);

      localParts.push(lfh, data);

      const cdh = new Uint8Array(46 + nameBytes.length);
      const cv = new DataView(cdh.buffer);
      cv.setUint32(0, 0x02014B50, true);
      cv.setUint16(4, 20, true);
      cv.setUint16(6, 20, true);
      cv.setUint16(8, 0x0800, true);
      cv.setUint16(10, 0, true);
      cv.setUint16(12, dosTime, true);
      cv.setUint16(14, dosDate, true);
      cv.setUint32(16, crc, true);
      cv.setUint32(20, size, true);
      cv.setUint32(24, size, true);
      cv.setUint16(28, nameBytes.length, true);
      cv.setUint16(30, 0, true);
      cv.setUint16(32, 0, true);
      cv.setUint16(34, 0, true);
      cv.setUint16(36, 0, true);
      cv.setUint32(38, 0, true);
      cv.setUint32(42, offset, true);
      cdh.set(nameBytes, 46);

      centralParts.push(cdh);
      offset += lfh.length + size;
    }

    let cdSize = 0;
    for (const part of centralParts) cdSize += part.length;

    const eocd = new Uint8Array(22);
    const ev = new DataView(eocd.buffer);
    ev.setUint32(0, 0x06054B50, true);
    ev.setUint16(4, 0, true);
    ev.setUint16(6, 0, true);
    ev.setUint16(8, entries.length, true);
    ev.setUint16(10, entries.length, true);
    ev.setUint32(12, cdSize, true);
    ev.setUint32(16, offset, true);
    ev.setUint16(20, 0, true);

    const totalLen = offset + cdSize + eocd.length;
    const out = new Uint8Array(totalLen);
    let pos = 0;
    for (const p of localParts) { out.set(p, pos); pos += p.length; }
    for (const p of centralParts) { out.set(p, pos); pos += p.length; }
    out.set(eocd, pos);
    return out;
  }

  function sanitizeAndValidateQMark(raw, maxLimit = 14) {
    const s = raw === null || raw === undefined ? '' : String(raw).trim();
    if (s === '') {
      return { valid: true, num: null, str: '', reason: null };
    }
    const n = Number(s);
    if (!Number.isFinite(n)) {
      return { valid: false, num: null, str: s, reason: 'Q1–Q5 marks must be numeric' };
    }
    if (n < 0 || n > maxLimit) {
      return { valid: false, num: n, str: s, reason: `Q1–Q5 marks cannot exceed ${maxLimit} (0–${maxLimit})` };
    }
    return { valid: true, num: n, str: s, reason: null };
  }

  function buildXlsxFromSheets(sheetsSpec) {
    const sheetOverrides = sheetsSpec.map((_, i) =>
      `<Override PartName="/xl/worksheets/sheet${i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`
    ).join('');
    const contentTypesXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">`
      + `<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.relationships+xml"/>`
      + `<Default Extension="xml" ContentType="application/xml"/>`
      + `<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>`
      + sheetOverrides
      + `<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>`
      + `</Types>`;

    const rootRelsXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`
      + `<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>`
      + `</Relationships>`;

    const sheetNodes = sheetsSpec.map((sp, i) =>
      `<sheet name="${escapeXml(sp.name)}" sheetId="${i + 1}" r:id="rId${i + 1}"/>`
    ).join('');
    const workbookXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">`
      + `<sheets>${sheetNodes}</sheets>`
      + `</workbook>`;

    const wbRelNodes = sheetsSpec.map((_, i) =>
      `<Relationship Id="rId${i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet${i + 1}.xml"/>`
    ).join('');
    const stylesRelId = `rId${sheetsSpec.length + 1}`;
    const wbRelsXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`
      + wbRelNodes
      + `<Relationship Id="${stylesRelId}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>`
      + `</Relationships>`;

    const stylesXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">`
      + `<fonts count="3">`
      + `<font><sz val="11"/><name val="Calibri"/></font>`
      + `<font><b/><sz val="11"/><name val="Calibri"/></font>`
      + `<font><b/><sz val="13"/><name val="Calibri"/></font>`
      + `</fonts>`
      + `<fills count="3">`
      + `<fill><patternFill patternType="none"/></fill>`
      + `<fill><patternFill patternType="gray125"/></fill>`
      + `<fill><patternFill patternType="solid"><fgColor rgb="FFE2E8F0"/></patternFill></fill>`
      + `</fills>`
      + `<borders count="2">`
      + `<border><left/><right/><top/><bottom/><diagonal/></border>`
      + `<border><left style="thin"/><right style="thin"/><top style="thin"/><bottom style="thin"/></border>`
      + `</borders>`
      + `<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>`
      + `<cellXfs count="5">`
      + `<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>`
      + `<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>`
      + `<xf numFmtId="2" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>`
      + `<xf numFmtId="2" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyNumberFormat="1"/>`
      + `<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>`
      + `</cellXfs>`
      + `</styleSheet>`;

    const zipEntries = [
      { name: '[Content_Types].xml', data: encodeUtf8Bytes(contentTypesXml) },
      { name: '_rels/.rels', data: encodeUtf8Bytes(rootRelsXml) },
      { name: 'xl/workbook.xml', data: encodeUtf8Bytes(workbookXml) },
      { name: 'xl/_rels/workbook.xml.rels', data: encodeUtf8Bytes(wbRelsXml) },
      { name: 'xl/styles.xml', data: encodeUtf8Bytes(stylesXml) },
    ];
    sheetsSpec.forEach((sp, i) => {
      zipEntries.push({
        name: `xl/worksheets/sheet${i + 1}.xml`,
        data: encodeUtf8Bytes(buildWorksheetXml(sp.rows, sp.cols)),
      });
    });
    return buildStoredZip(zipEntries);
  }

  function buildCOWorkbookXlsx(sheets, declaredSubjectCode, rosterDetails, coConfig, examName) {
    const coData = computeCoAttainment(sheets, rosterDetails, coConfig);
    const subjLabel = declaredSubjectCode || 'ALL';
    const examLabel = examName || 'Exam Batch';
    const metaSubtitle = `Subject: ${subjLabel} | Thresholds: L3 > ${coData.l3Pct}%, L2 >= ${coData.l2Pct}%`;
    const nStudents = coData.studentRows.length;
    const dataStartRow = 4;
    const dataEndRow = dataStartRow + nStudents - 1;

    // Sheet 1: Detailed CO Attainment
    const hdr1 = ['Enrolment No', 'Student Name', 'Q1', 'Q2', 'Q3', 'Q4', 'Q5', 'Total'];
    for (let i = 1; i <= 5; i++) {
      hdr1.push(`CO${i} OB`, `CO${i} T`, `CO${i} %`, `CO${i} AT`);
    }
    const rows1 = [
      [{ v: `${examLabel} — Detailed CO Attainment`, s: 4 }],
      [{ v: metaSubtitle, s: 0 }],
      hdr1.map(h => ({ v: h, s: 1 })),
    ];
    coData.studentRows.forEach(st => {
      const r = [
        st.roll,
        st.name,
        st.qVals[0],
        st.qVals[1],
        st.qVals[2],
        st.qVals[3],
        st.qVals[4],
        st.totalMarks,
      ];
      st.coCells.forEach(c => {
        if (c.ob === null) {
          r.push(null, null, null, null);
        } else {
          r.push(c.ob, c.t, { v: Number(c.pct.toFixed(2)), s: 2 }, c.at);
        }
      });
      rows1.push(r);
    });
    if (nStudents > 0) {
      const avgRow1 = [
        { v: 'Class Average', s: 1 },
        { v: '', s: 1 },
      ];
      for (let colIdx = 2; colIdx < hdr1.length; colIdx++) {
        const colLtr = colIndexToLetters(colIdx);
        avgRow1.push({
          f: `IFERROR(AVERAGE(${colLtr}${dataStartRow}:${colLtr}${dataEndRow}),"")`,
          s: 3,
        });
      }
      rows1.push(avgRow1);
    }
    const cols1 = [17, 24, 7, 7, 7, 7, 7, 9];
    for (let i = 0; i < 5; i++) cols1.push(9, 8, 9, 9);

    // Sheet 2: Summary CO Attainment
    const hdr2 = ['Student Name', 'Enrolment No', 'Email', 'CO1 AT', 'CO2 AT', 'CO3 AT', 'CO4 AT', 'CO5 AT'];
    const rows2 = [
      [{ v: `${examLabel} — Summary CO Attainment`, s: 4 }],
      [{ v: metaSubtitle, s: 0 }],
      hdr2.map(h => ({ v: h, s: 1 })),
    ];
    coData.studentRows.forEach(st => {
      rows2.push([
        st.name,
        st.roll,
        st.email,
        st.coCells[0].at,
        st.coCells[1].at,
        st.coCells[2].at,
        st.coCells[3].at,
        st.coCells[4].at,
      ]);
    });
    const avgSummaryRowNum = dataStartRow + Math.max(0, nStudents);
    const avgRow = [
      { v: 'Class Average', s: 1 },
      { v: '', s: 1 },
      { v: '', s: 1 },
    ];
    coData.coStats.forEach((cs, idx) => {
      const colLtr = colIndexToLetters(3 + idx);
      const cached = cs.meanAt === null ? 0 : Number(cs.meanAt.toFixed(4));
      if (nStudents > 0) {
        avgRow.push({
          f: `IFERROR(AVERAGE(${colLtr}${dataStartRow}:${colLtr}${dataEndRow}),"")`,
          v: cs.meanAt === null ? null : cached,
          s: 3,
        });
      } else {
        avgRow.push(null);
      }
    });
    rows2.push(avgRow);
    const cols2 = [24, 17, 28, 10, 10, 10, 10, 10];

    // Sheet 3: CO-PO & PSO Attainment (Section A + Section B)
    const secLabel = coData.secondaryCo.enabled ? coData.secondaryCo.label : 'Internal Exam';
    const secW = coData.secondaryCo.enabled ? coData.secondaryCo.weightPct : 0;
    const rows3 = [
      [{ v: `${examLabel} — CO-PO & PSO Attainment`, s: 4 }],
      [{ v: `${metaSubtitle} | Blend: ${coData.directWeightPct}% Direct / ${coData.indirectWeightPct}% Indirect`, s: 0 }],
      [{ v: 'Section A: Course Outcome Consolidation', s: 1 }],
      ['CO', 'Direct AT', `${secLabel} AT`, 'Internal Wt %', 'Blended Direct AT', 'Indirect AT', 'Direct Wt %', 'Final CO AT'].map(h => ({ v: h, s: 1 })),
    ];

    coData.coConsolidated.forEach((cr, idx) => {
      const rNum = 5 + idx; // rows 5..9
      const sumCol = colIndexToLetters(3 + idx);
      const directCell = nStudents > 0
        ? { f: `IFERROR('Summary CO Attainment'!${sumCol}${avgSummaryRowNum},"")`, v: cr.directAt === null ? undefined : Number(cr.directAt.toFixed(4)), s: 2 }
        : (cr.directAt === null ? null : { v: Number(cr.directAt.toFixed(4)), s: 2 });
      const blendedCell = {
        f: `IFERROR(IF(C${rNum}<>"",(B${rNum}*(100-D${rNum})+C${rNum}*D${rNum})/100,B${rNum}),"")`,
        v: cr.blendedDirectAt === null ? undefined : Number(cr.blendedDirectAt.toFixed(4)),
        s: 2,
      };
      const finalCell = {
        f: `IFERROR(IF(F${rNum}<>"",(E${rNum}*G${rNum}+F${rNum}*(100-G${rNum}))/100,E${rNum}),"")`,
        v: cr.finalAt === null ? undefined : Number(cr.finalAt.toFixed(4)),
        s: 2,
      };
      rows3.push([
        cr.co,
        directCell,
        cr.secondaryAt === null ? null : Number(cr.secondaryAt.toFixed(4)),
        secW,
        blendedCell,
        cr.indirectAt === null ? null : Number(cr.indirectAt.toFixed(4)),
        coData.directWeightPct,
        finalCell,
      ]);
    });

    // Row 10: Overall Course Attainment (exact unrounded cell H10)
    rows3.push([
      { v: 'Overall Course Attainment', s: 1 },
      { v: '', s: 1 },
      { v: '', s: 1 },
      { v: '', s: 1 },
      { v: '', s: 1 },
      { v: '', s: 1 },
      { v: '', s: 1 },
      {
        f: 'IFERROR(AVERAGE(H5:H9),"")',
        v: coData.overallCourseAt === null ? undefined : Number(coData.overallCourseAt.toFixed(4)),
        s: 3,
      },
    ]);
    rows3.push([]); // Row 11 separator
    rows3.push([{ v: 'Section B: CO-PO & PSO Correlation Matrix & Attainment', s: 1 }]); // Row 12
    rows3.push(['CO', ...PO_KEYS].map(h => ({ v: h, s: 1 }))); // Row 13

    for (let i = 1; i <= 5; i++) {
      const coKey = `CO${i}`;
      const row = [{ v: coKey, s: 1 }];
      PO_KEYS.forEach(poKey => {
        const val = coData.poMatrix[coKey][poKey];
        row.push(val === 1 || val === 2 || val === 3 ? val : null);
      });
      rows3.push(row); // Rows 14..18
    }

    // Row 19: Average Mapping
    const avgMapRow = [{ v: 'Average Mapping', s: 1 }];
    coData.poAttainment.forEach((po, idx) => {
      const colLtr = colIndexToLetters(1 + idx);
      avgMapRow.push({
        f: `IFERROR(AVERAGE(${colLtr}14:${colLtr}18),"")`,
        v: po.avgMapping === null ? undefined : Number(po.avgMapping.toFixed(4)),
        s: 3,
      });
    });
    rows3.push(avgMapRow);

    // Row 20: PO / PSO Attainment = (Average Mapping * Overall Course Attainment H10) / 3
    const poAtRow = [{ v: 'PO / PSO Attainment', s: 1 }];
    coData.poAttainment.forEach((po, idx) => {
      const colLtr = colIndexToLetters(1 + idx);
      poAtRow.push({
        f: `IFERROR((${colLtr}19*$H$10)/3,"")`,
        v: po.attainment === null ? undefined : Number(po.attainment.toFixed(4)),
        s: 3,
      });
    });
    rows3.push(poAtRow);

    const cols3 = [22, 11, 13, 12, 16, 12, 12, 14, 7, 7, 7, 7, 7, 7, 7, 7];
    const sheetsOut = [
      { name: 'Detailed CO Attainment', rows: rows1, cols: cols1 },
      { name: 'Summary CO Attainment', rows: rows2, cols: cols2 },
      { name: 'CO-PO & PSO Attainment', rows: rows3, cols: cols3 },
    ];

    // Optional Sheet 4: Indirect Survey responses
    const sRows = (coData.indirect && Array.isArray(coData.indirect.surveyRows)) ? coData.indirect.surveyRows : [];
    if (sRows.length > 0) {
      const hdr4 = ['Student Name', 'Enrolment No', 'Email', 'CO1 Survey', 'CO2 Survey', 'CO3 Survey', 'CO4 Survey', 'CO5 Survey'];
      const rows4 = [
        [{ v: `${examLabel} — Indirect CO Survey Responses`, s: 4 }],
        [{ v: `Subject: ${subjLabel} | Responses: ${sRows.length}`, s: 0 }],
        hdr4.map(h => ({ v: h, s: 1 })),
      ];
      sRows.forEach(sr => {
        rows4.push([sr.name || '', sr.roll || '', sr.email || '', sr.q[0], sr.q[1], sr.q[2], sr.q[3], sr.q[4]]);
      });
      const sEnd = 4 + sRows.length - 1;
      const sAvg = [{ v: 'Class Average', s: 1 }, { v: '', s: 1 }, { v: '', s: 1 }];
      for (let i = 0; i < 5; i++) {
        const colLtr = colIndexToLetters(3 + i);
        sAvg.push({ f: `IFERROR(AVERAGE(${colLtr}4:${colLtr}${sEnd}),"")`, s: 3 });
      }
      rows4.push(sAvg);
      sheetsOut.push({ name: 'Indirect Survey', rows: rows4, cols: [24, 17, 28, 12, 12, 12, 12, 12] });
    }

    return buildXlsxFromSheets(sheetsOut);
  }

  function buildMarksWorkbookXlsx(sheets, declaredSubjectCode, rosterDetails, examName) {
    const subjLabel = declaredSubjectCode || 'ALL';
    const examLabel = examName || 'Exam Batch';
    const detailsMap = rosterDetails || {};
    const sortedSheets = sortSheetsByEnrolmentAsc(sheets);
    const rollCounts = buildOtherRollsMap(sortedSheets);
    const hdr = ['Roll No', 'Student Name', 'Q1', 'Q2', 'Q3', 'Q4', 'Q5', 'Total', 'Sum Status', 'Status'];
    const rows = [
      [{ v: `${examLabel} — Marks Register`, s: 4 }],
      [{ v: `Subject: ${subjLabel} | Sheets: ${sortedSheets.length}`, s: 0 }],
      hdr.map(h => ({ v: h, s: 1 })),
    ];

    sortedSheets.forEach(s => {
      const roll = String(s.final_enrolment || '').trim().toUpperCase();
      const rInfo = (roll && detailsMap[roll]) ? detailsMap[roll] : {};
      const name = (s.student_name || rInfo.name || '').trim();
      const qVals = [1, 2, 3, 4, 5].map(n => parseMarkNum(s[`q${n}`]));
      const totNum = parseMarkNum(s.final_total_marks);
      const hasAnyQ = qVals.some(v => v !== null);
      let sumStatus = 'UNAVAILABLE';
      if (hasAnyQ && totNum !== null) {
        const qSum = qVals.reduce((acc, v) => acc + (v || 0), 0);
        const rounded = Math.floor(qSum + 0.5);
        if (Math.abs(qSum - totNum) < 0.01) sumStatus = 'AGREE';
        else if (Math.abs(rounded - totNum) < 0.01) sumStatus = 'AGREE (.5)';
        else sumStatus = `MISMATCH (Sum=${qSum})`;
      }
      const statusLabel = getSheetDisplayStatus(s, {
        rosterDetails: detailsMap,
        declaredSubjectCode,
        rollCounts,
      });
      rows.push([
        roll,
        name,
        qVals[0],
        qVals[1],
        qVals[2],
        qVals[3],
        qVals[4],
        totNum,
        sumStatus,
        statusLabel,
      ]);
    });

    return buildXlsxFromSheets([
      { name: 'Marks Register', rows, cols: [18, 24, 8, 8, 8, 8, 8, 9, 18, 12] },
    ]);
  }

  function csvCell(v) {
    const str = v === null || v === undefined ? '' : String(v);
    if (/[",\r\n]/.test(str)) {
      return `"${str.replace(/"/g, '""')}"`;
    }
    return str;
  }

  function buildCoAttainmentCsv(sheets, declaredSubjectCode, rosterDetails, coConfig, examName) {
    const coData = computeCoAttainment(sheets, rosterDetails, coConfig);
    const subjLabel = declaredSubjectCode || 'ALL';
    const examLabel = examName || 'Exam Batch';
    const lines = [];
    lines.push([examLabel, `Subject: ${subjLabel}`, `Thresholds: L3>${coData.l3Pct}% / L2>=${coData.l2Pct}%`].map(csvCell).join(','));
    lines.push(['CO', 'Questions', 'Max (T)', 'Attempted', 'Avg Marks', 'Avg %', 'Mean AT (1-3)', `L3 (>${coData.l3Pct}%)`, `L2 (>=${coData.l2Pct}%)`, 'L1'].map(csvCell).join(','));
    coData.coStats.forEach(cs => {
      lines.push([
        cs.co,
        cs.question,
        cs.maxMarks,
        cs.attempted,
        cs.avgMarks !== null ? cs.avgMarks.toFixed(2) : '',
        cs.avgPct !== null ? cs.avgPct.toFixed(1) : '',
        cs.meanAt !== null ? cs.meanAt.toFixed(2) : '',
        cs.l3,
        cs.l2,
        cs.l1,
      ].map(csvCell).join(','));
    });
    lines.push('');
    lines.push(['Enrolment No', 'Student Name', 'Q1', 'Q2', 'Q3', 'Q4', 'Q5', 'Total', 'CO1 AT', 'CO2 AT', 'CO3 AT', 'CO4 AT', 'CO5 AT'].map(csvCell).join(','));
    coData.studentRows.forEach(st => {
      lines.push([
        st.roll,
        st.name,
        st.qVals[0],
        st.qVals[1],
        st.qVals[2],
        st.qVals[3],
        st.qVals[4],
        st.totalMarks,
        st.coCells[0].at,
        st.coCells[1].at,
        st.coCells[2].at,
        st.coCells[3].at,
        st.coCells[4].at,
      ].map(csvCell).join(','));
    });
    if (coData.indirect.enabled || coData.secondaryCo.enabled || coData.poAttainment.some(p => p.mappedCount > 0)) {
      lines.push('');
      lines.push(['CO', 'Direct AT', 'Blended Direct AT', 'Indirect AT', 'Final CO AT'].map(csvCell).join(','));
      coData.coConsolidated.forEach(cr => {
        lines.push([
          cr.co,
          cr.directAt !== null ? cr.directAt.toFixed(4) : '',
          cr.blendedDirectAt !== null ? cr.blendedDirectAt.toFixed(4) : '',
          cr.indirectAt !== null ? cr.indirectAt.toFixed(4) : '',
          cr.finalAt !== null ? cr.finalAt.toFixed(4) : '',
        ].map(csvCell).join(','));
      });
      lines.push(['Overall Course Attainment', '', '', '', coData.overallCourseAt !== null ? coData.overallCourseAt.toFixed(4) : ''].map(csvCell).join(','));
      const mappedPos = coData.poAttainment.filter(p => p.mappedCount > 0);
      if (mappedPos.length > 0) {
        lines.push('');
        lines.push(['Outcome', 'Avg Mapping', 'Attainment'].map(csvCell).join(','));
        mappedPos.forEach(po => {
          lines.push([
            po.key,
            po.avgMapping !== null ? po.avgMapping.toFixed(4) : '',
            po.attainment !== null ? po.attainment.toFixed(4) : '',
          ].map(csvCell).join(','));
        });
      }
    }
    return lines.join('\r\n');
  }

  function toPdfAscii(str) {
    return String(str === null || str === undefined ? '' : str)
      .replace(/[\u2013\u2014]/g, '-')
      .replace(/\u2192/g, '->')
      .replace(/\u2265/g, '>=')
      .replace(/\u2264/g, '<=')
      .replace(/\u2260/g, '!=')
      .replace(/\u03a3/g, 'Sum')
      .replace(/\u2022/g, '*')
      .replace(/\u2713/g, 'OK')
      .replace(/[^\x20-\x7E]/g, ' ');
  }

  function pdfEscapeText(str) {
    return toPdfAscii(str).replace(/\\/g, '\\\\').replace(/\(/g, '\\(').replace(/\)/g, '\\)');
  }

  function assemblePdfObjects(objEntries) {
    // objEntries: array of Uint8Array (or string) bodies in object number order 1..N
    const parts = [];
    const header = encodeUtf8Bytes('%PDF-1.4\n%\xE2\xE3\xCF\xD3\n');
    parts.push(header);
    let offset = header.length;
    const offsets = [0];

    objEntries.forEach((body, idx) => {
      offsets.push(offset);
      const head = encodeUtf8Bytes(`${idx + 1} 0 obj\n`);
      const bodyBytes = typeof body === 'string' ? encodeUtf8Bytes(body) : body;
      const tail = encodeUtf8Bytes('\nendobj\n');
      parts.push(head, bodyBytes, tail);
      offset += head.length + bodyBytes.length + tail.length;
    });

    const xrefStart = offset;
    let xrefStr = `xref\n0 ${offsets.length}\n0000000000 65535 f \n`;
    for (let i = 1; i < offsets.length; i++) {
      xrefStr += String(offsets[i]).padStart(10, '0') + ' 00000 n \n';
    }
    xrefStr += `trailer\n<< /Size ${offsets.length} /Root 1 0 R >>\nstartxref\n${xrefStart}\n%%EOF\n`;
    const xrefBytes = encodeUtf8Bytes(xrefStr);
    parts.push(xrefBytes);

    const totalLen = parts.reduce((acc, p) => acc + p.length, 0);
    const out = new Uint8Array(totalLen);
    let pos = 0;
    for (const p of parts) {
      out.set(p, pos);
      pos += p.length;
    }
    return out;
  }

  function estimateHelveticaCharWidth(ch) {
    if (ch === 'W') return 0.944;
    if (ch === 'M' || ch === 'm') return 0.833;
    if (ch === 'w' || ch === '@' || ch === '%') return 0.778;
    if ('GOQ'.includes(ch)) return 0.778;
    if ('CDHNRU'.includes(ch)) return 0.722;
    if ('ABEKPSVXY'.includes(ch)) return 0.667;
    if ('FTZ'.includes(ch)) return 0.611;
    if ('JL'.includes(ch)) return 0.556;
    if (ch === 'I') return 0.278;
    if (' .,:;!\'|ijl()[]`'.includes(ch)) return 0.278;
    if ('ftr"\\/-'.includes(ch)) return 0.333;
    if ('0123456789'.includes(ch)) return 0.556;
    if (ch >= 'A' && ch <= 'Z') return 0.68;
    if (ch >= 'a' && ch <= 'z') return 0.556;
    return 0.6;
  }

  function truncatePdfCell(val, maxChars, maxWidthPt = 0, fontSize = 8.4, bold = false) {
    let s = toPdfAscii(val === null || val === undefined ? '-' : String(val)).trim() || '-';
    if (maxChars && s.length > maxChars) {
      s = s.slice(0, Math.max(1, maxChars - 3)).trimEnd() + '...';
    }
    if (maxWidthPt > 0 && fontSize > 0) {
      const scale = fontSize * (bold ? 1.08 : 1.0);
      const widthOf = (str) => {
        let units = 0;
        for (let i = 0; i < str.length; i++) units += estimateHelveticaCharWidth(str[i]);
        return units * scale;
      };
      if (widthOf(s) > maxWidthPt) {
        const base = s.endsWith('...') ? s.slice(0, -3) : s;
        let end = base.length;
        while (end > 1 && widthOf(base.slice(0, end).trimEnd() + '...') > maxWidthPt) {
          end--;
        }
        s = base.slice(0, Math.max(1, end)).trimEnd() + '...';
      }
    }
    return s;
  }

  function buildTextLinesPdf(pageDefs) {
    // Supports either plain text lines ({ text, bold, size, step }) or absolute-column
    // table lines ({ cells: [{ text, x, maxChars?, maxWidth?, bold?, size? }], ruleBelow?, step? }).
    const pages = pageDefs.length > 0 ? pageDefs : [{ title: 'ExamScan Report', subtitle: '', lines: [{ text: 'No records.' }] }];
    const objs = [];
    const pageObjIds = [];

    objs.push('');
    objs.push('');
    objs.push('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>');
    objs.push('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>');

    pages.forEach((pg, pgIdx) => {
      const pageObjId = 5 + pgIdx * 2;
      const contentObjId = pageObjId + 1;
      pageObjIds.push(pageObjId);

      const streamCmds = [];
      let y = 800;
      streamCmds.push(`BT /F2 13.5 Tf 1 0 0 1 36 ${y} Tm (${pdfEscapeText(pg.title || 'ExamScan Report')}) Tj ET`);
      y -= 17;
      if (pg.subtitle) {
        streamCmds.push(`BT /F1 9 Tf 1 0 0 1 36 ${y} Tm (${pdfEscapeText(pg.subtitle)}) Tj ET`);
        y -= 14;
      }
      streamCmds.push(`0.8 w 36 ${y + 4} m 559 ${y + 4} l S`);
      y -= 14;

      (pg.lines || []).forEach(ln => {
        if (Array.isArray(ln.cells)) {
          ln.cells.forEach(cell => {
            const isBold = Boolean(cell.bold ?? ln.bold);
            const fontRef = isBold ? '/F2' : '/F1';
            const fontSize = cell.size || ln.size || 8.5;
            const txt = (cell.maxChars || cell.maxWidth)
              ? truncatePdfCell(cell.text, cell.maxChars || 0, cell.maxWidth || 0, fontSize, isBold)
              : toPdfAscii(cell.text ?? '-');
            streamCmds.push(`BT ${fontRef} ${fontSize} Tf 1 0 0 1 ${cell.x} ${y} Tm (${pdfEscapeText(txt)}) Tj ET`);
          });
          if (ln.ruleBelow) {
            streamCmds.push(`0.4 w 36 ${y - 4} m 559 ${y - 4} l S`);
          }
        } else if (ln.text !== undefined) {
          const fontRef = ln.bold ? '/F2' : '/F1';
          const fontSize = ln.size || 9;
          streamCmds.push(`BT ${fontRef} ${fontSize} Tf 1 0 0 1 ${ln.x || 36} ${y} Tm (${pdfEscapeText(ln.text)}) Tj ET`);
        }
        y -= (ln.step || 14);
      });

      streamCmds.push(`BT /F1 8 Tf 1 0 0 1 36 26 Tm (Generated offline by ExamScan Desktop | Page ${pgIdx + 1} of ${pages.length}) Tj ET`);
      const streamStr = streamCmds.join('\n');

      objs.push(
        `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents ${contentObjId} 0 R >>`
      );
      objs.push(`<< /Length ${encodeUtf8Bytes(streamStr).length} >>\nstream\n${streamStr}\nendstream`);
    });

    objs[0] = '<< /Type /Catalog /Pages 2 0 R >>';
    objs[1] = `<< /Type /Pages /Kids [${pageObjIds.map(id => `${id} 0 R`).join(' ')}] /Count ${pageObjIds.length} >>`;
    return assemblePdfObjects(objs);
  }

  function buildMarksReportPdf(sheets, declaredSubjectCode, rosterDetails, examName) {
    const subjLabel = declaredSubjectCode || 'ALL';
    const examLabel = examName || 'Exam Batch';
    const detailsMap = rosterDetails || {};
    const headerRow = {
      bold: true,
      size: 8.5,
      step: 16,
      ruleBelow: true,
      cells: [
        { text: '#', x: 36 },
        { text: 'Enrolment No', x: 58 },
        { text: 'Student Name', x: 144 },
        { text: 'Q1', x: 292 },
        { text: 'Q2', x: 328 },
        { text: 'Q3', x: 364 },
        { text: 'Q4', x: 400 },
        { text: 'Q5', x: 436 },
        { text: 'Total', x: 472 },
        { text: 'Status', x: 512 },
      ],
    };

    const sortedSheets = sortSheetsByEnrolmentAsc(sheets);
    const rollCounts = buildOtherRollsMap(sortedSheets);
    const allRows = sortedSheets.map((s, idx) => {
      const roll = String(s.final_enrolment || '-').trim().toUpperCase();
      const rInfo = (roll && detailsMap[roll]) ? detailsMap[roll] : {};
      const name = (s.student_name || rInfo.name || '-').trim() || '-';
      const qStrs = [1, 2, 3, 4, 5].map(n => (s[`q${n}`] !== undefined && s[`q${n}`] !== null && s[`q${n}`] !== '') ? String(s[`q${n}`]) : '-');
      const tot = (s.final_total_marks !== undefined && s.final_total_marks !== null && s.final_total_marks !== '') ? String(s.final_total_marks) : '-';
      const stLabel = getSheetDisplayStatus(s, {
        rosterDetails: detailsMap,
        declaredSubjectCode,
        rollCounts,
      });
      return {
        size: 8.4,
        step: 14.5,
        cells: [
          { text: idx + 1, x: 36 },
          { text: roll, x: 58, maxChars: 16, maxWidth: 76 },
          { text: name, x: 144, maxChars: 34, maxWidth: 136 },
          { text: qStrs[0], x: 292, maxChars: 5 },
          { text: qStrs[1], x: 328, maxChars: 5 },
          { text: qStrs[2], x: 364, maxChars: 5 },
          { text: qStrs[3], x: 400, maxChars: 5 },
          { text: qStrs[4], x: 436, maxChars: 5 },
          { text: tot, x: 472, maxChars: 6 },
          { text: stLabel, x: 512, maxChars: 9 },
        ],
      };
    });

    const pageSize = 44;
    const pages = [];
    for (let i = 0; i < Math.max(1, allRows.length); i += pageSize) {
      const chunk = allRows.slice(i, i + pageSize);
      pages.push({
        title: `${examLabel} - Marks Register Report`,
        subtitle: `Subject: ${subjLabel} | Total Sheets: ${(sheets || []).length}`,
        lines: [headerRow, ...chunk],
      });
    }
    return buildTextLinesPdf(pages);
  }

  function buildCoReportPdf(sheets, declaredSubjectCode, rosterDetails, coConfig, examName) {
    const coData = computeCoAttainment(sheets, rosterDetails, coConfig);
    const subjLabel = declaredSubjectCode || 'ALL';
    const examLabel = examName || 'Exam Batch';
    const activeMean = coData.coStats.filter(c => c.meanAt !== null);
    const overallMean = activeMean.length > 0
      ? (activeMean.reduce((a, b) => a + b.meanAt, 0) / activeMean.length).toFixed(2)
      : '--';

    const coHdrRow = {
      bold: true,
      size: 8.5,
      step: 15,
      ruleBelow: true,
      cells: [
        { text: 'CO', x: 36 },
        { text: 'Question', x: 72 },
        { text: 'Max T', x: 146 },
        { text: 'Att', x: 194 },
        { text: 'Avg', x: 234 },
        { text: 'Avg %', x: 282 },
        { text: 'Mean AT', x: 334 },
        { text: 'L3', x: 396 },
        { text: 'L2', x: 438 },
        { text: 'L1', x: 480 },
      ],
    };
    const coRows = coData.coStats.map(cs => ({
      size: 8.5,
      step: 14,
      cells: [
        { text: cs.co, x: 36, bold: true },
        { text: cs.question, x: 72, maxChars: 13 },
        { text: cs.maxMarks, x: 146 },
        { text: cs.attempted, x: 194 },
        { text: cs.avgMarks !== null ? cs.avgMarks.toFixed(2) : '-', x: 234 },
        { text: cs.avgPct !== null ? cs.avgPct.toFixed(1) + '%' : '-', x: 282 },
        { text: cs.meanAt !== null ? cs.meanAt.toFixed(2) : '-', x: 334, bold: true },
        { text: cs.l3, x: 396 },
        { text: cs.l2, x: 438 },
        { text: cs.l1, x: 480 },
      ],
    }));

    const stHdrRow = {
      bold: true,
      size: 8.4,
      step: 15,
      ruleBelow: true,
      cells: [
        { text: 'Enrolment No', x: 36 },
        { text: 'Student Name', x: 128 },
        { text: 'Total', x: 296 },
        { text: 'CO1', x: 342 },
        { text: 'CO2', x: 386 },
        { text: 'CO3', x: 430 },
        { text: 'CO4', x: 474 },
        { text: 'CO5', x: 518 },
      ],
    };
    const stRows = coData.studentRows.map(st => ({
      size: 8.2,
      step: 14,
      cells: [
        { text: st.roll || '-', x: 36, maxChars: 16, maxWidth: 82 },
        { text: st.name || '-', x: 128, maxChars: 38, maxWidth: 156 },
        { text: st.totalMarks ?? '-', x: 296 },
        { text: st.coCells[0].at ?? '-', x: 342 },
        { text: st.coCells[1].at ?? '-', x: 386 },
        { text: st.coCells[2].at ?? '-', x: 430 },
        { text: st.coCells[3].at ?? '-', x: 474 },
        { text: st.coCells[4].at ?? '-', x: 518 },
      ],
    }));

    const consolidatedLines = [];
    if (coData.indirect.enabled || coData.secondaryCo.enabled) {
      consolidatedLines.push({ text: '', size: 8, step: 8 });
      consolidatedLines.push({
        text: `Consolidated CO Attainment (Direct: ${coData.directWeightPct}% | Indirect: ${coData.indirectWeightPct}%${coData.secondaryCo.enabled ? ` | ${coData.secondaryCo.label}: ${coData.secondaryCo.weightPct}%` : ''})`,
        bold: true,
        size: 9.2,
        step: 15,
      });
      consolidatedLines.push({
        bold: true,
        size: 8.2,
        step: 14,
        ruleBelow: true,
        cells: [
          { text: 'CO', x: 36 },
          { text: 'Direct AT', x: 96 },
          { text: 'Blended Direct', x: 184 },
          { text: 'Indirect AT', x: 294 },
          { text: 'Final CO AT', x: 394 },
        ],
      });
      coData.coConsolidated.forEach(cr => {
        consolidatedLines.push({
          size: 8.2,
          step: 13,
          cells: [
            { text: cr.co, x: 36, bold: true },
            { text: cr.directAt !== null ? cr.directAt.toFixed(2) : '-', x: 96 },
            { text: cr.blendedDirectAt !== null ? cr.blendedDirectAt.toFixed(2) : '-', x: 184 },
            { text: cr.indirectAt !== null ? cr.indirectAt.toFixed(2) : '-', x: 294 },
            { text: cr.finalAt !== null ? cr.finalAt.toFixed(2) : '-', x: 394, bold: true },
          ],
        });
      });
    }

    const mappedPos = coData.poAttainment.filter(p => p.mappedCount > 0);
    const poRowsWrapped = [];
    for (let k = 0; k < mappedPos.length; k += 8) {
      poRowsWrapped.push({
        size: 8.2,
        step: 13,
        cells: mappedPos.slice(k, k + 8).map((po, idx) => ({
          text: `${po.key}: ${po.attainment !== null ? po.attainment.toFixed(2) : '-'}`,
          x: 36 + idx * 66,
        })),
      });
    }
    const poSummaryLines = mappedPos.length > 0
      ? [
          { text: '', size: 8, step: 8 },
          {
            text: `PO / PSO Attainment (Overall Course AT: ${coData.overallCourseAt !== null ? coData.overallCourseAt.toFixed(2) : '--'})`,
            bold: true,
            size: 9.6,
            step: 15,
          },
          ...poRowsWrapped,
        ]
      : [];

    const page1StaticLines = [
      { text: 'Class CO Attainment Summary', bold: true, size: 10.2, step: 16 },
      coHdrRow,
      ...coRows,
      ...consolidatedLines,
      ...poSummaryLines,
      { text: '', size: 8, step: 10 },
      { text: 'Student CO Attainment Breakdown', bold: true, size: 10.2, step: 16 },
      stHdrRow,
    ];
    const staticHeightPt = page1StaticLines.reduce((acc, ln) => acc + (ln.step || 14), 0);
    const firstStudentSlice = Math.max(4, Math.floor((695 - staticHeightPt) / 14));
    const pages = [{
      title: `${examLabel} - Course Outcome (CO) Attainment Report`,
      subtitle: `Subject: ${subjLabel} | Overall Class AT: ${coData.overallCourseAt !== null ? coData.overallCourseAt.toFixed(2) : overallMean}/3.0 | L3 > ${coData.l3Pct}% | L2 >= ${coData.l2Pct}%`,
      lines: [
        ...page1StaticLines,
        ...stRows.slice(0, firstStudentSlice),
      ],
    }];

    for (let i = firstStudentSlice; i < stRows.length; i += 44) {
      pages.push({
        title: `${examLabel} - Student CO Breakdown (cont.)`,
        subtitle: `Subject: ${subjLabel}`,
        lines: [stHdrRow, ...stRows.slice(i, i + 44)],
      });
    }
    return buildTextLinesPdf(pages);
  }

  function evaluateInspectorSheetHealth({
    roll,
    studentName,
    qRawValues,
    totalRaw,
    otherRolls = [],
    rosterList = [],
    declaredSubjectCode = '',
    sheetSubjectCode = '',
    rescanRecommended = false,
    isConfirmed = false,
    maxPerQ = 14,
  }) {
    const reasons = [];
    const liveRoll = String(roll || '').trim().toUpperCase();
    const hasRoster = Array.isArray(rosterList) && rosterList.length > 0;
    const qChecks = [0, 1, 2, 3, 4].map(i => sanitizeAndValidateQMark((qRawValues || [])[i], maxPerQ));
    const hasInvalidQ = qChecks.some(c => !c.valid);
    const hasEmptyQ = qChecks.some(c => c.num === null);

    if (!liveRoll || liveRoll === 'UNKNOWN' || liveRoll === 'NONE') {
      reasons.push('Missing roll number');
    } else if (!/^[A-Z0-9]{6,}$/.test(liveRoll)) {
      reasons.push('Invalid roll format (need 6+ alphanumeric chars)');
    }

    if (liveRoll && otherRolls.some(r => String(r || '').trim().toUpperCase() === liveRoll)) {
      reasons.push('Duplicate roll number in batch');
    }
    if (hasRoster && liveRoll && !rosterList.includes(liveRoll)) {
      reasons.push('Roll number not in roster');
    }
    if (hasRoster && !String(studentName || '').trim()) {
      reasons.push('Missing student name');
    }
    if (hasInvalidQ) {
      reasons.push(`Q1–Q5 marks must be 0–${maxPerQ}`);
    } else if (hasEmptyQ) {
      reasons.push('All 5 question marks (Q1–Q5) required');
    } else if (qChecks.some(c => Math.abs((c.num * 2) - Math.round(c.num * 2)) > 0.001)) {
      reasons.push('Q1–Q5 marks must be whole or .5 half-marks');
    }

    const totTrim = totalRaw === null || totalRaw === undefined ? '' : String(totalRaw).trim();
    const tot = totTrim === '' ? NaN : Number(totTrim);
    const totValid = totTrim !== '' && Number.isFinite(tot) && tot >= 0 && tot <= 70 && Math.abs((tot * 2) - Math.round(tot * 2)) <= 0.001;
    if (totTrim === '' || !Number.isFinite(tot)) {
      reasons.push('Missing Total Marks');
    } else if (tot < 0 || tot > 70) {
      reasons.push('Total Marks must be 0–70');
    } else if (Math.abs((tot * 2) - Math.round(tot * 2)) > 0.001) {
      reasons.push('Total Marks must be whole or .5 half-marks');
    }

    const qSum = qChecks.reduce((acc, c) => acc + (c.valid && c.num !== null ? c.num : 0), 0);
    if (!hasInvalidQ && !hasEmptyQ) {
      if (qSum > 70.001) {
        reasons.push(`Sum Q1–Q5 (${qSum}) exceeds 70`);
      } else if (totValid) {
        const roundedSum = Math.floor(qSum + 0.5);
        if (Math.abs(qSum - tot) >= 0.01 && Math.abs(roundedSum - tot) >= 0.01) {
          reasons.push(`Q1–Q5 sum (${qSum}) mismatches Total (${tot})`);
        }
      }
    }

    const declSubj = String(declaredSubjectCode || '').trim().toUpperCase();
    const readSubj = String(sheetSubjectCode || '').trim().toUpperCase();
    if (declSubj && readSubj && declSubj !== readSubj && !isConfirmed) {
      reasons.push(`Subject code mismatch (${readSubj} vs ${declSubj})`);
    }
    if (rescanRecommended) {
      reasons.push('Sheet flagged for rescan');
    }

    return {
      isOk: reasons.length === 0,
      reasons,
      qChecks,
      qSum,
      totValid,
      tot: totValid ? tot : null,
    };
  }

  function parseJpegDimensions(jpegBytes) {
    if (!jpegBytes || jpegBytes.length < 4 || jpegBytes[0] !== 0xFF || jpegBytes[1] !== 0xD8) {
      return { width: 1200, height: 1600 };
    }
    let pos = 2;
    while (pos + 4 < jpegBytes.length) {
      if (jpegBytes[pos] !== 0xFF) { pos++; continue; }
      const marker = jpegBytes[pos + 1];
      pos += 2;
      if (marker === 0xD9 || marker === 0xDA) break;
      if (pos + 2 > jpegBytes.length) break;
      const segLen = (jpegBytes[pos] << 8) | jpegBytes[pos + 1];
      if ((marker === 0xC0 || marker === 0xC2) && pos + 7 < jpegBytes.length) {
        const h = (jpegBytes[pos + 3] << 8) | jpegBytes[pos + 4];
        const w = (jpegBytes[pos + 5] << 8) | jpegBytes[pos + 6];
        if (w > 0 && h > 0) return { width: w, height: h };
      }
      pos += segLen;
    }
    return { width: 1200, height: 1600 };
  }

  function buildCoverSheetBinderPdf(sheetImages, examName, declaredSubjectCode) {
    // sheetImages: Array<{ filename, roll, total, jpegBytes, width?, height? }>
    const items = sheetImages || [];
    if (items.length === 0) {
      return buildTextLinesPdf([{ title: `${examName || 'Exam Batch'} - Cover Sheets`, subtitle: declaredSubjectCode || '', lines: [{ text: 'No scanned cover sheet images available.' }] }]);
    }

    const objs = ['', '', '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>'];
    const pageObjIds = [];

    items.forEach((item, idx) => {
      const pageObjId = 4 + idx * 3;
      const imgObjId = pageObjId + 1;
      const contentObjId = pageObjId + 2;
      pageObjIds.push(pageObjId);

      const dims = (item.width && item.height) ? { width: item.width, height: item.height } : parseJpegDimensions(item.jpegBytes);
      const maxW = 540;
      const maxH = 740;
      const scale = Math.min(maxW / dims.width, maxH / dims.height);
      const drawW = (dims.width * scale).toFixed(1);
      const drawH = (dims.height * scale).toFixed(1);
      const drawX = ((595 - Number(drawW)) / 2).toFixed(1);
      const drawY = (60 + (maxH - Number(drawH)) / 2).toFixed(1);

      const caption = `Sheet #${idx + 1} | Roll: ${item.roll || '-'} | Total: ${item.total ?? '-'} | ${item.filename || ''}`;
      const streamCmd = `BT /F1 9.5 Tf 30 818 Td (${pdfEscapeText(caption)}) Tj ET\nq ${drawW} 0 0 ${drawH} ${drawX} ${drawY} cm /Im1 Do Q`;
      const streamBytes = encodeUtf8Bytes(streamCmd);

      objs.push(
        `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> /XObject << /Im1 ${imgObjId} 0 R >> >> /Contents ${contentObjId} 0 R >>`
      );

      const imgHeader = encodeUtf8Bytes(
        `<< /Type /XObject /Subtype /Image /Width ${dims.width} /Height ${dims.height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${item.jpegBytes.length} >>\nstream\n`
      );
      const imgFooter = encodeUtf8Bytes('\nendstream');
      const imgBody = new Uint8Array(imgHeader.length + item.jpegBytes.length + imgFooter.length);
      imgBody.set(imgHeader, 0);
      imgBody.set(item.jpegBytes, imgHeader.length);
      imgBody.set(imgFooter, imgHeader.length + item.jpegBytes.length);
      objs.push(imgBody);

      objs.push(`<< /Length ${streamBytes.length} >>\nstream\n${streamCmd}\nendstream`);
    });

    objs[0] = '<< /Type /Catalog /Pages 2 0 R >>';
    objs[1] = `<< /Type /Pages /Kids [${pageObjIds.map(id => `${id} 0 R`).join(' ')}] /Count ${pageObjIds.length} >>`;
    return assemblePdfObjects(objs);
  }

  function computeSheetSumBadge(sheet) {
    const qVals = [1, 2, 3, 4, 5].map(n => parseMarkNum(sheet[`q${n}`]));
    const hasAnyQ = qVals.some(v => v !== null);
    const tot = parseMarkNum(sheet.final_total_marks);
    if (!hasAnyQ || tot === null) return null;

    const sum = qVals.reduce((acc, v) => acc + (v || 0), 0);
    const roundedSum = Math.floor(sum + 0.5);
    const sumLabel = Number.isInteger(sum) ? String(sum) : sum.toFixed(1);
    const totIsInt = Math.abs(tot - Math.round(tot)) < 0.01;

    if (Math.abs(sum - tot) < 0.01 || Math.abs(roundedSum - tot) < 0.01) {
      return { cls: 'sum-pill-ok', text: `Σ=${sumLabel} ✓`, title: `Q1–Q5 sum (${sumLabel}) matches Total (${tot})` };
    }
    if (totIsInt && (Math.abs((tot - roundedSum) - 1) < 0.01 || Math.abs((tot - roundedSum) - 2) < 0.01)) {
      const diff = Math.round(tot - roundedSum);
      return { cls: 'sum-pill-grace', text: `Σ=${sumLabel} (+${diff})`, title: `Possible +${diff} grace marks (sum ${sumLabel} vs Total ${tot})` };
    }
    return { cls: 'sum-pill-bad', text: `Σ=${sumLabel} ≠ ${tot}`, title: `Mismatch: Q1–Q5 sum (${sumLabel}) vs Total (${tot})` };
  }

  function evaluateBatchSheetTriage(sheets, opts = {}) {
    const list = Array.isArray(sheets) ? sheets : [];
    const rosterList = Array.isArray(opts.rosterList) ? opts.rosterList : [];
    const rosterDetails = opts.rosterDetails || {};
    const declaredSubjectCode = opts.declaredSubjectCode || '';
    const maxPerQ = opts.maxPerQ || 14;

    // 1. Collect roll duplicates, cohort admission years, and 4-digit serials
    const rollMap = new Map();
    const cohortCounts = new Map();
    let totalCohorts = 0;
    const sheetCohorts = new Map();
    const sheetTails = new Map();
    const leadCounts = new Map();
    const tailNums = [];

    list.forEach(sheet => {
      if (!Array.isArray(sheet.review_reasons)) sheet.review_reasons = [];
      if (!Array.isArray(sheet.original_review_reasons)) {
        sheet.original_review_reasons = [...sheet.review_reasons];
      }
      const roll = String(sheet.final_enrolment || '').trim().toUpperCase();
      if (!roll || roll === 'UNKNOWN' || roll === 'NONE') return;

      if (!rollMap.has(roll)) rollMap.set(roll, []);
      rollMap.get(roll).push(sheet);

      const mCoh = roll.match(/^[0-9A-Z]{6}(\d{2})(\d{4})$/);
      if (mCoh) {
        const yr = parseInt(mCoh[1], 10);
        const tailNum = parseInt(mCoh[2], 10);
        sheetCohorts.set(sheet, yr);
        cohortCounts.set(yr, (cohortCounts.get(yr) || 0) + 1);
        totalCohorts++;
        sheetTails.set(sheet, { lead: mCoh[2][0], num: tailNum });
        leadCounts.set(mCoh[2][0], (leadCounts.get(mCoh[2][0]) || 0) + 1);
        tailNums.push(tailNum);
      } else {
        const mSer = roll.match(/(\d{4})$/);
        if (mSer) {
          const tailNum = parseInt(mSer[1], 10);
          sheetTails.set(sheet, { lead: mSer[1][0], num: tailNum });
          leadCounts.set(mSer[1][0], (leadCounts.get(mSer[1][0]) || 0) + 1);
          tailNums.push(tailNum);
        }
      }
    });

    // Cohort-year plausibility (require >= 5 cohorts & >= 60% modal year)
    let domYr = null;
    if (totalCohorts >= 5) {
      let topCnt = 0;
      cohortCounts.forEach((cnt, yr) => {
        if (cnt > topCnt) {
          topCnt = cnt;
          domYr = yr;
        }
      });
      if (topCnt / totalCohorts < 0.60) domYr = null;
    }

    // Serial leading-digit + cluster outlier detection
    let topLead = null;
    let leadRatio = 0;
    if (tailNums.length >= 3) {
      let topLeadCnt = 0;
      leadCounts.forEach((cnt, d) => {
        if (cnt > topLeadCnt) {
          topLeadCnt = cnt;
          topLead = d;
        }
      });
      leadRatio = topLeadCnt / tailNums.length;
    }
    let useCluster = false;
    let medTail = 0;
    let maxClusterDev = 200;
    if (tailNums.length >= 5) {
      useCluster = true;
      const sorted = [...tailNums].sort((a, b) => a - b);
      const nT = sorted.length;
      medTail = sorted[Math.floor(nT / 2)];
      const q1 = sorted[Math.floor(nT / 4)];
      const q3 = sorted[Math.floor((3 * nT) / 4)];
      maxClusterDev = Math.max(200, Math.round(3.0 * (q3 - q1)));
    }

    // 2. Class Roster Reconciliation
    const missingRosterRolls = [];
    if (rosterList.length > 0) {
      const foundRolls = new Set(
        list.map(s => String(s.final_enrolment || '').trim().toUpperCase()).filter(Boolean)
      );
      rosterList.forEach(r => {
        if (!foundRolls.has(r)) missingRosterRolls.push(r);
      });
    }

    // 3. Per-sheet structural validation & batch-corroborated triage
    let mismatchCount = 0;
    let totalWithSubject = 0;
    const declUp = String(declaredSubjectCode || '').trim().toUpperCase();

    list.forEach(sheet => {
      const roll = String(sheet.final_enrolment || '').trim().toUpperCase();
      const isDup = Boolean(roll && rollMap.has(roll) && rollMap.get(roll).length > 1);
      const isNotInRoster = Boolean(rosterList.length > 0 && roll && !rosterList.includes(roll));
      const isUserVerified = sheet.verified_by_user === true || (sheet.verified_by_user === undefined && Boolean(sheet.is_confirmed));

      const cohYr = sheetCohorts.get(sheet);
      const isCohortOutlier = Boolean(!isUserVerified && domYr !== null && cohYr !== undefined && (cohYr > domYr || cohYr < domYr - 4));
      const tailInfo = sheetTails.get(sheet);
      const isRollOutlier = Boolean(
        !isUserVerified && tailInfo && (
          (tailNums.length >= 3 && leadRatio >= 0.90 && tailInfo.lead !== topLead) ||
          (useCluster && Math.abs(tailInfo.num - medTail) > maxClusterDev)
        )
      );

      const qCheckResults = [1, 2, 3, 4, 5].map(n => sanitizeAndValidateQMark(sheet[`q${n}`], maxPerQ));
      const hasOutOfRangeQ = qCheckResults.some(res => !res.valid);
      const sumBadge = computeSheetSumBadge(sheet);
      const hasSumMismatch = Boolean(sumBadge && sumBadge.cls === 'sum-pill-bad');

      const setReason = (code, active) => {
        if (active && !sheet.review_reasons.includes(code)) {
          sheet.review_reasons.push(code);
        } else if (!active && sheet.review_reasons.includes(code)) {
          sheet.review_reasons = sheet.review_reasons.filter(r => r !== code);
        }
      };

      setReason('DUPLICATE_ENROLMENT', isDup);
      setReason('READ_NOT_IN_ROSTER', isNotInRoster);
      setReason('COHORT_OUTLIER', isCohortOutlier);
      setReason('ROLL_OUTLIER', isRollOutlier);

      const rInfo = (roll && rosterDetails[roll]) ? rosterDetails[roll] : {};
      const sheetName = (sheet.student_name || rInfo.name || '').trim();
      const sheetSubj = sheet.subject_code ? (sheet.subject_code.matched_code || sheet.subject_code.value || '') : '';
      if (sheetSubj) {
        totalWithSubject++;
        if (declUp && sheetSubj.trim().toUpperCase() !== declUp) mismatchCount++;
      }

      const health = evaluateInspectorSheetHealth({
        roll,
        studentName: sheetName,
        qRawValues: [1, 2, 3, 4, 5].map(n => sheet[`q${n}`]),
        totalRaw: sheet.final_total_marks,
        otherRolls: isDup ? [roll] : [],
        rosterList,
        declaredSubjectCode: declUp,
        sheetSubjectCode: sheetSubj,
        rescanRecommended: false,
        isConfirmed: Boolean(sheet.is_confirmed),
        maxPerQ,
      });

      if (sheet.is_confirmed) {
        const liveReasons = [];
        if (isDup) liveReasons.push('DUPLICATE_ENROLMENT');
        if (isNotInRoster) liveReasons.push('READ_NOT_IN_ROSTER');
        if (isCohortOutlier) liveReasons.push('COHORT_OUTLIER');
        if (isRollOutlier) liveReasons.push('ROLL_OUTLIER');
        if (hasOutOfRangeQ) liveReasons.push('OUT_OF_RANGE');
        if (hasSumMismatch) liveReasons.push('MARKS_SUM_MISMATCH');
        if (!health.isOk && liveReasons.length === 0 && health.reasons.length > 0) {
          liveReasons.push(health.reasons[0]);
        }
        sheet.review_reasons = liveReasons;

        const hasBlocking = isDup || isNotInRoster || isCohortOutlier || isRollOutlier || hasOutOfRangeQ || hasSumMismatch || !health.isOk || Boolean(sheet.rescan_recommended);
        sheet.needs_review = hasBlocking;
        sheet.verified_clean = !hasBlocking && isUserVerified;
      } else {
        setReason('OUT_OF_RANGE', hasOutOfRangeQ);
        sheet.verified_clean = false;

        const aReview = Boolean(sheet.alignment && sheet.alignment.needs_review);
        const tmFlags = sheet.total_marks && Array.isArray(sheet.total_marks.flags) ? sheet.total_marks.flags : [];
        const tmReview = tmFlags.includes('needs_review') ||
          sheet.review_reasons.some(r => String(r).startsWith('TOTAL_MARKS_REVIEW'));
        const qReview = sheet.review_reasons.some(r => String(r).startsWith('Q_MARKS_REVIEW'));

        const eReasons = sheet.enrolment && Array.isArray(sheet.enrolment.review_reasons) ? sheet.enrolment.review_reasons : [];
        const eConf = sheet.enrolment && typeof sheet.enrolment.confidence === 'number' ? sheet.enrolment.confidence : 0;
        const nonLowConfE = eReasons.filter(r => !/^LOW_CONFIDENCE_/.test(String(r || '')));
        const onlyLowConfE = eReasons.length > 0 && nonLowConfE.length === 0 && eConf >= 0.72;
        const hasExactAgreeMarks = Boolean(
          (sheet.marks_sum && sheet.marks_sum.status === 'AGREE') ||
          (health.isOk && health.qChecks.every(c => c.valid && c.num !== null) && health.totValid)
        );
        const corroboratedLowConf = Boolean(
          list.length >= 5 &&
          onlyLowConfE &&
          !sheet.rescan_recommended &&
          !aReview &&
          !tmReview &&
          !qReview &&
          !isDup &&
          !isNotInRoster &&
          !isCohortOutlier &&
          !isRollOutlier &&
          !hasOutOfRangeQ &&
          !hasSumMismatch &&
          health.isOk &&
          hasExactAgreeMarks
        );

        let eReview = Boolean(sheet.enrolment && sheet.enrolment.needs_review);
        if (corroboratedLowConf) {
          eReview = false;
          sheet.review_reasons = sheet.review_reasons.filter(r => !/^LOW_CONFIDENCE_/.test(String(r || '')));
        }

        sheet.needs_review = eReview || aReview || tmReview || qReview || isDup || isNotInRoster || isCohortOutlier || isRollOutlier || hasOutOfRangeQ || hasSumMismatch || !health.isOk;
        if (!health.isOk && sheet.review_reasons.length === 0 && health.reasons.length > 0) {
          sheet.review_reasons.push(health.reasons[0]);
        }
      }
    });

    return {
      missingRosterRolls,
      batchConsensusMismatch: Boolean(totalWithSubject > 0 && declUp && (mismatchCount / totalWithSubject > 0.35)),
    };
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
      buildResultsCSV,
      buildMarksWorkbookXlsx,
      buildCoAttainmentCsv,
      buildMarksReportPdf,
      buildCoReportPdf,
      buildCoverSheetBinderPdf,
      computeCoAttainment,
      buildCOWorkbookXlsx,
      normalizeCoConfig,
      parseIndirectSurveyCsv,
      parseSecondaryCoCsv,
      PO_KEYS,
      sanitizeAndValidateQMark,
      evaluateInspectorSheetHealth,
      computeSheetSumBadge,
      evaluateBatchSheetTriage,
      getSheetDisplayStatus,
      compareSheetsByEnrolment,
      sortSheetsByEnrolmentAsc,
      ReasonMapper,
      summarizeSheetReasons,
    };
  }

  if (typeof document === 'undefined') {
    return;
  }

  // ============================================================================
  // DOM Elements
  // ============================================================================
  const el = {
    // Navigation / Header
    serverStatusBtn: document.getElementById('serverStatusBtn'),
    serverStatusText: document.getElementById('serverStatusText'),
    serverPingMs: document.getElementById('serverPingMs'),
    btnNewBatchNav: document.getElementById('btnNewBatchNav'),

    // Views & Home History Sidebar
    viewNewBatch: document.getElementById('viewNewBatch'),
    viewProcessing: document.getElementById('viewProcessing'),
    viewReview: document.getElementById('viewReview'),
    recentBatchesList: document.getElementById('recentBatchesList'),
    btnRefreshHistory: document.getElementById('btnRefreshHistory'),
    btnPruneHistory: document.getElementById('btnPruneHistory'),
    inputHistorySearch: document.getElementById('inputHistorySearch'),

    // View 1: New Batch
    inputExamName: document.getElementById('inputExamName'),
    inputSubjectCode: document.getElementById('inputSubjectCode'),
    inputNewCoMaxMarks: document.getElementById('inputNewCoMaxMarks'),
    inputNewCoL3Pct: document.getElementById('inputNewCoL3Pct'),
    inputNewCoL2Pct: document.getElementById('inputNewCoL2Pct'),
    lblNewCoL3Hint: document.getElementById('lblNewCoL3Hint'),
    lblNewCoL2Hint: document.getElementById('lblNewCoL2Hint'),
    btnDownloadSampleRoster: document.getElementById('btnDownloadSampleRoster'),
    rosterDropArea: document.getElementById('rosterDropArea'),
    inputRosterFile: document.getElementById('inputRosterFile'),
    rosterStatusLabel: document.getElementById('rosterStatusLabel'),
    rosterSummary: document.getElementById('rosterSummary'),
    rosterCountChip: document.getElementById('rosterCountChip'),
    btnClearRoster: document.getElementById('btnClearRoster'),
    sheetsDropZone: document.getElementById('sheetsDropZone'),
    inputSheetFiles: document.getElementById('inputSheetFiles'),
    btnBrowseSheets: document.getElementById('btnBrowseSheets'),
    stagedFilesContainer: document.getElementById('stagedFilesContainer'),
    stagedCountLabel: document.getElementById('stagedCountLabel'),
    btnClearStaged: document.getElementById('btnClearStaged'),
    stagedThumbs: document.getElementById('stagedThumbs'),
    btnStartProcessing: document.getElementById('btnStartProcessing'),
    btnSheetCount: document.getElementById('btnSheetCount'),

    // View 2: Processing
    procProgressTitle: document.getElementById('procProgressTitle'),
    procProgressFraction: document.getElementById('procProgressFraction'),
    procProgressEta: document.getElementById('procProgressEta'),
    procProgressPct: document.getElementById('procProgressPct'),
    procProgressBar: document.getElementById('procProgressBar'),
    queueGrid: document.getElementById('queueGrid'),
    btnCancelProcessing: document.getElementById('btnCancelProcessing'),
    btnProceedToReview: document.getElementById('btnProceedToReview'),

    // View 3: Review
    revSubjectBadge: document.getElementById('revSubjectBadge'),
    revStatusChip: document.getElementById('revStatusChip'),
    revStatusChipText: document.getElementById('revStatusChipText'),
    revExamTitle: document.getElementById('revExamTitle'),
    revExamBadge: document.getElementById('revExamBadge'),
    btnOpenCoSettings: document.getElementById('btnOpenCoSettings'),
    btnStudentListInfo: document.getElementById('btnStudentListInfo'),
    revRosterCountPill: document.getElementById('revRosterCountPill'),
    alertContainer: document.getElementById('alertContainer'),
    countTotal: document.getElementById('countTotal'),
    countVerified: document.getElementById('countVerified'),
    countAlright: document.getElementById('countAlright'),
    countCheck: document.getElementById('countCheck'),
    countRescan: document.getElementById('countRescan'),
    chipAllCount: document.getElementById('chipAllCount'),
    chipVerifiedCount: document.getElementById('chipVerifiedCount'),
    chipAlrightCount: document.getElementById('chipAlrightCount'),
    chipCheckCount: document.getElementById('chipCheckCount'),
    chipRescanCount: document.getElementById('chipRescanCount'),
    inputSearchRoll: document.getElementById('inputSearchRoll'),
    tableShowingCount: document.getElementById('tableShowingCount'),
    reviewTableBody: document.getElementById('reviewTableBody'),
    missingRosterBox: document.getElementById('missingRosterBox'),
    missingRosterToggle: document.getElementById('missingRosterToggle'),
    missingRosterCount: document.getElementById('missingRosterCount'),
    missingRosterBody: document.getElementById('missingRosterBody'),
    missingTagsGrid: document.getElementById('missingTagsGrid'),
    exportDropdownWrap: document.getElementById('exportDropdownWrap'),
    btnExportDropdownToggle: document.getElementById('btnExportDropdownToggle'),
    exportDropdownMenu: document.getElementById('exportDropdownMenu'),
    btnExportCsv: document.getElementById('btnExportCsv'),
    btnExportMarksXlsx: document.getElementById('btnExportMarksXlsx'),
    btnExportMarksPdf: document.getElementById('btnExportMarksPdf'),
    btnExportSheetsPdf: document.getElementById('btnExportSheetsPdf'),
    btnExportCoXlsx: document.getElementById('btnExportCoXlsx'),
    btnExportCoCsv: document.getElementById('btnExportCoCsv'),
    btnExportCoPdf: document.getElementById('btnExportCoPdf'),
    coAttainmentCard: document.getElementById('coAttainmentCard'),
    coCardGrid: document.getElementById('coCardGrid'),
    coPoSummaryStrip: document.getElementById('coPoSummaryStrip'),
    coOverallLevelBadge: document.getElementById('coOverallLevelBadge'),
    coSubtitleSummary: document.getElementById('coSubtitleSummary'),
    btnCoCardSettings: document.getElementById('btnCoCardSettings'),
    coParamsGroup: document.getElementById('coParamsGroup'),
    btnToggleCoTable: document.getElementById('btnToggleCoTable'),
    coTableWrap: document.getElementById('coTableWrap'),
    coQuestionMapBar: document.getElementById('coQuestionMapBar'),
    coAttainmentBody: document.getElementById('coAttainmentBody'),
    inputCoMaxMarks: document.getElementById('inputCoMaxMarks'),
    inputCoL3Pct: document.getElementById('inputCoL3Pct'),
    inputCoL2Pct: document.getElementById('inputCoL2Pct'),
    lblCoL3: document.getElementById('lblCoL3'),
    lblCoL2: document.getElementById('lblCoL2'),

    // CO Settings Modal
    coSettingsModal: document.getElementById('coSettingsModal'),
    btnCloseCoSettings: document.getElementById('btnCloseCoSettings'),
    btnCancelCoSettings: document.getElementById('btnCancelCoSettings'),
    btnApplyCoSettings: document.getElementById('btnApplyCoSettings'),
    btnResetCoDefaults: document.getElementById('btnResetCoDefaults'),
    modalCoMaxMarks: document.getElementById('modalCoMaxMarks'),
    modalCoL3Pct: document.getElementById('modalCoL3Pct'),
    modalCoL2Pct: document.getElementById('modalCoL2Pct'),
    coModalQuestionsGrid: document.getElementById('coModalQuestionsGrid'),
    coTabQuestions: document.getElementById('coTabQuestions'),
    coTabMatrix: document.getElementById('coTabMatrix'),
    coTabIndirect: document.getElementById('coTabIndirect'),
    poMatrixHead: document.getElementById('poMatrixHead'),
    poMatrixBody: document.getElementById('poMatrixBody'),
    modalOverallCourseAtBadge: document.getElementById('modalOverallCourseAtBadge'),
    btnClearPoMatrix: document.getElementById('btnClearPoMatrix'),
    chkEnableIndirect: document.getElementById('chkEnableIndirect'),
    btnUploadIndirectCsv: document.getElementById('btnUploadIndirectCsv'),
    inputIndirectCsvFile: document.getElementById('inputIndirectCsvFile'),
    modalDirectWeightPct: document.getElementById('modalDirectWeightPct'),
    modalIndirectWeightLabel: document.getElementById('modalIndirectWeightLabel'),
    modalSurveyRowsStatus: document.getElementById('modalSurveyRowsStatus'),
    modalIndirectCoGrid: document.getElementById('modalIndirectCoGrid'),
    chkEnableSecondaryCo: document.getElementById('chkEnableSecondaryCo'),
    btnUploadSecondaryCoCsv: document.getElementById('btnUploadSecondaryCoCsv'),
    inputSecondaryCoCsvFile: document.getElementById('inputSecondaryCoCsvFile'),
    modalSecondaryLabel: document.getElementById('modalSecondaryLabel'),
    modalSecondaryWeightPct: document.getElementById('modalSecondaryWeightPct'),
    modalSecondaryCoGrid: document.getElementById('modalSecondaryCoGrid'),

    // Export Confirmation Modal
    exportConfirmModal: document.getElementById('exportConfirmModal'),
    btnCloseExportConfirm: document.getElementById('btnCloseExportConfirm'),
    exportConfirmMessage: document.getElementById('exportConfirmMessage'),
    btnReviewFirst: document.getElementById('btnReviewFirst'),
    btnExportAnyway: document.getElementById('btnExportAnyway'),

    // Modals
    inspectorModal: document.getElementById('inspectorModal'),
    inspectorTitle: document.getElementById('inspectorTitle'),
    inspectorFilename: document.getElementById('inspectorFilename'),
    btnCloseInspector: document.getElementById('btnCloseInspector'),
    imageWrapper: document.getElementById('imageWrapper'),
    imageStage: document.getElementById('imageStage'),
    inspectorImg: document.getElementById('inspectorImg'),
    overlayBoxes: document.getElementById('overlayBoxes'),
    btnZoomIn: document.getElementById('btnZoomIn'),
    btnZoomOut: document.getElementById('btnZoomOut'),
    btnZoomReset: document.getElementById('btnZoomReset'),
    zoomLevelLabel: document.getElementById('zoomLevelLabel'),
    inspectorReasonsList: document.getElementById('inspectorReasonsList'),
    editEnrolment: document.getElementById('editEnrolment'),
    editStudentName: document.getElementById('editStudentName'),
    rawEnrolmentText: document.getElementById('rawEnrolmentText'),
    confEnrolment: document.getElementById('confEnrolment'),
    editTotalMarks: document.getElementById('editTotalMarks'),
    rawMarksText: document.getElementById('rawMarksText'),
    totalMarksSuggestion: document.getElementById('totalMarksSuggestion'),
    editQ1: document.getElementById('editQ1'),
    editQ2: document.getElementById('editQ2'),
    editQ3: document.getElementById('editQ3'),
    editQ4: document.getElementById('editQ4'),
    editQ5: document.getElementById('editQ5'),
    rawQ1Text: document.getElementById('rawQ1Text'),
    rawQ2Text: document.getElementById('rawQ2Text'),
    rawQ3Text: document.getElementById('rawQ3Text'),
    rawQ4Text: document.getElementById('rawQ4Text'),
    rawQ5Text: document.getElementById('rawQ5Text'),
    sugQ1: document.getElementById('sugQ1'),
    sugQ2: document.getElementById('sugQ2'),
    sugQ3: document.getElementById('sugQ3'),
    sugQ4: document.getElementById('sugQ4'),
    sugQ5: document.getElementById('sugQ5'),
    qMarksSuggestions: document.getElementById('qMarksSuggestions'),
    inspectorSumStatusBadge: document.getElementById('inspectorSumStatusBadge'),
    nobtnStatus: document.getElementById('nobtnStatus'),
    inspectorStatusHint: document.getElementById('inspectorStatusHint'),
    btnSaveInspector: document.getElementById('btnSaveInspector'),
    btnDeleteSheetInspector: document.getElementById('btnDeleteSheetInspector'),
    btnPrevSheet: document.getElementById('btnPrevSheet'),
    btnNextSheet: document.getElementById('btnNextSheet'),
    sheetNavIndex: document.getElementById('sheetNavIndex'),

    // Navbar Home & Exit App + Student List Editor Modal
    btnHomeNav: document.getElementById('btnHomeNav'),
    btnExitAppNav: document.getElementById('btnExitAppNav'),
    appExitedOverlay: document.getElementById('appExitedOverlay'),
    studentListModal: document.getElementById('studentListModal'),
    btnCloseStudentList: document.getElementById('btnCloseStudentList'),
    btnCancelStudentList: document.getElementById('btnCancelStudentList'),
    btnSaveStudentList: document.getElementById('btnSaveStudentList'),
    btnAddStudentRow: document.getElementById('btnAddStudentRow'),
    btnImportRosterModal: document.getElementById('btnImportRosterModal'),
    inputRosterModalFile: document.getElementById('inputRosterModalFile'),
    btnDownloadRosterCsv: document.getElementById('btnDownloadRosterCsv'),
    studentModalFilterChips: document.getElementById('studentModalFilterChips'),
    sCountAll: document.getElementById('sCountAll'),
    sCountMissingName: document.getElementById('sCountMissingName'),
    sCountMissingSheet: document.getElementById('sCountMissingSheet'),
    inputStudentModalSearch: document.getElementById('inputStudentModalSearch'),
    studentListTableBody: document.getElementById('studentListTableBody'),

    // Auto-update banner & release notes modal
    updateBanner: document.getElementById('updateBanner'),
    updateBannerText: document.getElementById('updateBannerText'),
    btnViewReleaseNotes: document.getElementById('btnViewReleaseNotes'),
    btnInstallUpdateNow: document.getElementById('btnInstallUpdateNow'),
    btnSkipUpdate: document.getElementById('btnSkipUpdate'),
    btnDismissUpdateBanner: document.getElementById('btnDismissUpdateBanner'),
    releaseNotesModal: document.getElementById('releaseNotesModal'),
    releaseNotesTitle: document.getElementById('releaseNotesTitle'),
    releaseNotesVersionMeta: document.getElementById('releaseNotesVersionMeta'),
    releaseNotesList: document.getElementById('releaseNotesList'),
    releaseUpdateStateBox: document.getElementById('releaseUpdateStateBox'),
    btnCloseReleaseNotes: document.getElementById('btnCloseReleaseNotes'),
    btnReleaseSkipVersion: document.getElementById('btnReleaseSkipVersion'),
    btnReleaseInstallNow: document.getElementById('btnReleaseInstallNow'),

    toastContainer: document.getElementById('toastContainer')
  };

  // ============================================================================
  // Toast Notifications
  // ============================================================================
  function showToast(message, duration = 3000) {
    const toast = document.createElement('div');
    toast.className = 'toast';
    toast.textContent = message;
    el.toastContainer.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = '0';
      toast.style.transition = 'opacity 0.3s ease';
      setTimeout(() => toast.remove(), 300);
    }, duration);
  }

  // ============================================================================
  // View Router
  // ============================================================================
  function switchView(viewName) {
    el.viewNewBatch.classList.remove('active');
    el.viewProcessing.classList.remove('active');
    el.viewReview.classList.remove('active');

    if (viewName === 'NEW_BATCH') {
      el.viewNewBatch.classList.add('active');
      if (el.btnHomeNav) el.btnHomeNav.style.display = 'none';
      el.btnNewBatchNav.style.display = 'none';
      loadRecentBatches();
    } else if (viewName === 'PROCESSING') {
      el.viewProcessing.classList.add('active');
      if (el.btnHomeNav) el.btnHomeNav.style.display = 'inline-flex';
      el.btnNewBatchNav.style.display = 'none';
    } else if (viewName === 'REVIEW') {
      el.viewReview.classList.add('active');
      if (el.btnHomeNav) el.btnHomeNav.style.display = 'inline-flex';
      el.btnNewBatchNav.style.display = 'inline-flex';
      renderReviewDashboard();
    }
  }

  // ============================================================================
  // Batch History Sidebar (Persistent in SQLite jobs.db via /v2/history)
  // ============================================================================
  function escapeHtml(text) {
    return String(text || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  let saveHistoryTimer = null;
  let historyDirty = false;
  let historySaveInFlight = false;
  let historyNeedsResave = false;

  async function saveCurrentBatchToHistory({ refreshRecent = true, keepalive = false } = {}) {
    if (!state.processedSheets || state.processedSheets.length === 0) return;
    if (saveHistoryTimer) {
      clearTimeout(saveHistoryTimer);
      saveHistoryTimer = null;
    }
    if (historySaveInFlight) {
      historyDirty = true;
      historyNeedsResave = true;
      return;
    }
    historySaveInFlight = true;
    historyDirty = false;
    historyNeedsResave = false;
    try {
      const serializableSheets = state.processedSheets.map(s => ({
        id: s.id,
        filename: s.filename,
        thumbUrl: (typeof s.thumbUrl === 'string' && s.thumbUrl.startsWith('data:')) ? s.thumbUrl : '',
        status: s.status,
        error: s.error || null,
        format_id: s.format_id,
        enrolment: s.enrolment,
        subject_code: s.subject_code,
        total_marks: s.total_marks,
        q_marks: s.q_marks,
        marks_sum: s.marks_sum,
        field_boxes: s.field_boxes || null,
        q1: s.q1,
        q2: s.q2,
        q3: s.q3,
        q4: s.q4,
        q5: s.q5,
        final_enrolment: s.final_enrolment,
        student_name: s.student_name || '',
        student_email: s.student_email || '',
        final_total_marks: s.final_total_marks,
        needs_review: Boolean(s.needs_review),
        rescan_recommended: Boolean(s.rescan_recommended),
        review_reasons: Array.isArray(s.review_reasons) ? s.review_reasons : [],
        is_confirmed: Boolean(s.is_confirmed),
        verified_by_user: s.verified_by_user === undefined ? undefined : Boolean(s.verified_by_user),
        notes: s.notes || '',
      }));

      const resp = await fetch(`${state.apiBaseUrl}/v2/history`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-API-Key': state.apiKey,
        },
        keepalive: Boolean(keepalive),
        body: JSON.stringify({
          batch_id: state.currentBatchId,
          exam_name: state.examName || 'Exam Batch',
          subject_code: state.subjectCodeDeclared || '',
          roster_list: state.rosterList || [],
          roster_details: state.rosterDetails || {},
          co_config: normalizeCoConfig(state.coConfig),
          sheets: serializableSheets,
        }),
      });
      if (resp.ok) {
        const saved = await resp.json();
        if (saved && saved.batch_id) {
          state.currentBatchId = saved.batch_id;
        }
        if (refreshRecent && el.viewNewBatch && el.viewNewBatch.classList.contains('active')) {
          loadRecentBatches();
        }
      }
    } catch (err) {
      // Ignore silent background save error
    } finally {
      historySaveInFlight = false;
      if (historyNeedsResave) {
        historyNeedsResave = false;
        scheduleSaveBatchToHistory(400);
      }
    }
  }

  function scheduleSaveBatchToHistory(delayMs = 1500) {
    historyDirty = true;
    if (saveHistoryTimer) {
      clearTimeout(saveHistoryTimer);
    }
    saveHistoryTimer = setTimeout(() => {
      saveHistoryTimer = null;
      flushPendingBatchHistorySave({ refreshRecent: false });
    }, delayMs);
  }

  async function flushPendingBatchHistorySave({ refreshRecent = false, keepalive = false } = {}) {
    if (saveHistoryTimer) {
      clearTimeout(saveHistoryTimer);
      saveHistoryTimer = null;
    }
    if (!historyDirty && !historyNeedsResave) return;
    await saveCurrentBatchToHistory({ refreshRecent, keepalive });
  }

  async function loadRecentBatches() {
    if (!el.recentBatchesList) return;
    try {
      const q = (state.historySearchQuery || '').trim();
      const url = q
        ? `${state.apiBaseUrl}/v2/history?q=${encodeURIComponent(q)}`
        : `${state.apiBaseUrl}/v2/history`;
      const resp = await fetch(url, {
        method: 'GET',
        headers: { 'X-API-Key': state.apiKey },
        cache: 'no-cache',
      });
      if (!resp.ok) return;
      const data = await resp.json();
      const batches = Array.isArray(data.batches) ? data.batches : [];
      if (batches.length === 0) {
        el.recentBatchesList.innerHTML = q
          ? '<div class="recent-empty text-muted">No batches match search.</div>'
          : '<div class="recent-empty text-muted">No saved batches yet.</div>';
        return;
      }

      el.recentBatchesList.innerHTML = batches.map(b => {
        const dtStr = b.updated_at ? new Date(b.updated_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }) : '';
        const sc = Number(b.sheet_count) || 0;
        const ok = Number(b.ok_count) || 0;
        const ver = (b.verified_count !== undefined && b.verified_count !== null) ? (Number(b.verified_count) || 0) : ok;
        const alr = (b.alright_count !== undefined && b.alright_count !== null) ? (Number(b.alright_count) || 0) : Math.max(0, ok - ver);
        const rev = Number(b.review_count) || 0;
        const revRate = sc > 0 ? Math.round((rev / sc) * 100) : 0;
        const warnCls = revRate > 30 ? 'is-warn' : '';
        const sizeLabel = b.payload_kb ? ` &bull; ${b.payload_kb} KB` : '';
        return `
          <div class="recent-item" data-batch-id="${escapeHtml(b.batch_id)}">
            <div class="recent-item-top">
              <div class="recent-item-title">${escapeHtml(b.exam_name || 'Exam Batch')}</div>
              <div class="recent-item-actions">
                <button type="button" class="recent-item-rename" data-rename-id="${escapeHtml(b.batch_id)}" data-current-name="${escapeHtml(b.exam_name || 'Exam Batch')}" title="Rename batch">&#9998;</button>
                <button type="button" class="recent-item-del" data-del-id="${escapeHtml(b.batch_id)}" title="Delete batch">&times;</button>
              </div>
            </div>
            <div class="recent-item-meta">
              <span class="badge badge-indigo font-mono">${escapeHtml(b.subject_code || '--')}</span>
            </div>
            <div class="recent-stats-grid">
              <div>
                <span class="recent-stat-lbl">Sheets</span>
                <span class="recent-stat-num text-slate-900">${sc}</span>
              </div>
              <div>
                <span class="recent-stat-lbl">Verified</span>
                <span class="recent-stat-num text-verified">${ver}</span>
              </div>
              <div>
                <span class="recent-stat-lbl">Alright</span>
                <span class="recent-stat-num text-teal">${alr}</span>
              </div>
              <div>
                <span class="recent-stat-lbl">Flagged</span>
                <span class="recent-stat-num text-amber">${rev}</span>
              </div>
            </div>
            ${sc > 0 ? `
              <div class="recent-progress-wrap">
                <div class="recent-progress-top">
                  <span>Flagged Rate</span>
                  <span class="font-semibold">${revRate}%</span>
                </div>
                <div class="recent-progress-track">
                  <div class="recent-progress-bar ${warnCls}" style="width: ${Math.min(100, revRate)}%;"></div>
                </div>
              </div>
            ` : ''}
            <div class="recent-footer">
              <span class="text-muted" style="font-size:0.68rem;">${escapeHtml(dtStr)}${sizeLabel}</span>
              <span class="recent-view-link">View Batch &rarr;</span>
            </div>
          </div>
        `;
      }).join('');

      el.recentBatchesList.querySelectorAll('.recent-item').forEach(card => {
        card.addEventListener('click', (e) => {
          if (e.target.closest('.recent-item-del') || e.target.closest('.recent-item-rename')) return;
          openSavedBatch(card.dataset.batchId);
        });
      });

      el.recentBatchesList.querySelectorAll('.recent-item-rename').forEach(btn => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          renameSavedBatch(btn.dataset.renameId, btn.dataset.currentName);
        });
      });

      el.recentBatchesList.querySelectorAll('.recent-item-del').forEach(btn => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          deleteSavedBatch(btn.dataset.delId);
        });
      });
    } catch (err) {
      // Server may still be starting up; poll will retry cleanly
    }
  }

  async function renameSavedBatch(batchId, currentName) {
    if (!batchId) return;
    const nextName = prompt('Enter new batch name:', currentName || 'Exam Batch');
    if (nextName === null) return;
    const trimmed = nextName.trim();
    if (!trimmed) {
      showToast('Batch name cannot be empty.');
      return;
    }
    try {
      const resp = await fetch(`${state.apiBaseUrl}/v2/history/${encodeURIComponent(batchId)}`, {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          'X-API-Key': state.apiKey,
        },
        body: JSON.stringify({ exam_name: trimmed }),
      });
      if (resp.ok) {
        if (state.currentBatchId === batchId) state.examName = trimmed;
        loadRecentBatches();
        showToast(`Renamed batch to "${trimmed}".`);
      } else {
        showToast('Failed to rename batch.');
      }
    } catch (err) {
      showToast('Failed to rename batch.');
    }
  }

  async function pruneOldBatchPreviews() {
    const daysStr = prompt('Strip cached preview images from batches older than how many days? (Enter 0 to strip previews from ALL saved batches; marks & rosters are preserved)', '30');
    if (daysStr === null) return;
    const days = Math.max(0, parseInt(daysStr, 10) || 0);
    try {
      const resp = await fetch(`${state.apiBaseUrl}/v2/history/prune-previews`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-API-Key': state.apiKey,
        },
        body: JSON.stringify({ older_than_days: days }),
      });
      if (resp.ok) {
        const res = await resp.json();
        loadRecentBatches();
        showToast(`Cleaned ${res.stripped_previews || 0} previews across ${res.pruned_batches || 0} batches (${res.reclaimed_kb || 0} KB reclaimed).`);
      } else {
        showToast('Preview cleanup failed.');
      }
    } catch (err) {
      showToast('Preview cleanup failed.');
    }
  }

  async function openSavedBatch(batchId) {
    if (!batchId) return;
    try {
      const resp = await fetch(`${state.apiBaseUrl}/v2/history/${encodeURIComponent(batchId)}`, {
        method: 'GET',
        headers: { 'X-API-Key': state.apiKey },
      });
      if (!resp.ok) {
        showToast('Could not load saved batch.');
        return;
      }
      const data = await resp.json();
      state.currentBatchId = data.batch_id || batchId;
      state.examName = data.exam_name || 'Exam Batch';
      state.subjectCodeDeclared = data.subject_code || '';
      state.rosterList = Array.isArray(data.roster_list) ? data.roster_list : [];
      state.rosterDetails = data.roster_details || {};
      state.coConfig = normalizeCoConfig(data.co_config || loadSavedCoConfig());
      syncCoInputs(state.coConfig);
      state.processedSheets = Array.isArray(data.sheets) ? data.sheets : [];
      state.processedSheets.sort(compareSheetsByEnrolment);
      state.activeFilter = 'ALL';
      state.sortBy = 'roll';
      state.sortDir = 'asc';
      state.searchQuery = '';
      if (el.inputSearchRoll) el.inputSearchRoll.value = '';
      evaluateBatchLevelQuality();
      switchView('REVIEW');
      showToast(`Loaded "${state.examName}" (${state.processedSheets.length} sheets).`);
    } catch (err) {
      showToast('Failed to open batch history.');
    }
  }

  async function deleteSavedBatch(batchId) {
    if (!batchId || !confirm('Delete this saved batch from history?')) return;
    try {
      const resp = await fetch(`${state.apiBaseUrl}/v2/history/${encodeURIComponent(batchId)}`, {
        method: 'DELETE',
        headers: { 'X-API-Key': state.apiKey },
      });
      if (resp.ok) {
        if (state.currentBatchId === batchId) state.currentBatchId = null;
        loadRecentBatches();
        showToast('Batch deleted from history.');
      }
    } catch (err) {
      showToast('Failed to delete batch.');
    }
  }

  if (el.btnRefreshHistory) {
    el.btnRefreshHistory.addEventListener('click', () => loadRecentBatches());
  }
  if (el.btnPruneHistory) {
    el.btnPruneHistory.addEventListener('click', () => pruneOldBatchPreviews());
  }
  if (el.inputHistorySearch) {
    let histSearchTimer = null;
    el.inputHistorySearch.addEventListener('input', (e) => {
      state.historySearchQuery = e.target.value;
      clearTimeout(histSearchTimer);
      histSearchTimer = setTimeout(() => loadRecentBatches(), 180);
    });
  }

  function syncCoInputs(cfg) {
    const c = normalizeCoConfig(cfg);
    if (el.inputCoMaxMarks) el.inputCoMaxMarks.value = c.maxMarks;
    if (el.inputCoL3Pct) el.inputCoL3Pct.value = c.l3Pct;
    if (el.inputCoL2Pct) el.inputCoL2Pct.value = c.l2Pct;
    if (el.inputNewCoMaxMarks) el.inputNewCoMaxMarks.value = c.maxMarks;
    if (el.inputNewCoL3Pct) el.inputNewCoL3Pct.value = c.l3Pct;
    if (el.inputNewCoL2Pct) el.inputNewCoL2Pct.value = c.l2Pct;
    if (el.lblNewCoL3Hint) el.lblNewCoL3Hint.textContent = `Lvl 3 if > ${c.l3Pct}%`;
    if (el.lblNewCoL2Hint) el.lblNewCoL2Hint.textContent = `Lvl 2 if >= ${c.l2Pct}%, else 1`;
  }

  // Restore saved CO defaults across View 1 & View 3 inputs on startup
  syncCoInputs(state.coConfig);

  [el.inputNewCoMaxMarks, el.inputNewCoL3Pct, el.inputNewCoL2Pct].forEach(inp => {
    if (!inp) return;
    inp.addEventListener('input', () => {
      const mVal = parseFloat(el.inputNewCoMaxMarks?.value);
      const l3Val = parseFloat(el.inputNewCoL3Pct?.value);
      const l2Val = parseFloat(el.inputNewCoL2Pct?.value);
      state.coConfig = normalizeCoConfig(state.coConfig);
      if (mVal > 0 && inp === el.inputNewCoMaxMarks) {
        state.coConfig.maxMarks = mVal;
        state.coConfig.questions.forEach(q => { q.maxMarks = mVal; });
      }
      if (l3Val > 0) state.coConfig.l3Pct = l3Val;
      if (Number.isFinite(l2Val) && l2Val >= 0) state.coConfig.l2Pct = l2Val;
      persistCoConfig(state.coConfig);
      syncCoInputs(state.coConfig);
    });
  });

  // ============================================================================
  // Backend Health Ping & Settings
  // ============================================================================
  async function pingServer(customUrl = null) {
    const targetUrl = (customUrl || state.apiBaseUrl).replace(/\/+$/, '');
    const startTime = performance.now();

    try {
      const resp = await fetch(`${targetUrl}/health`, {
        method: 'GET',
        headers: {
          'X-API-Key': state.apiKey || 'ep_admin_master_secret_key_deploy2'
        },
        cache: 'no-cache'
      });
      const durationMs = Math.round(performance.now() - startTime);

      if (resp.ok) {
        const data = await resp.json();
        return {
          ok: true,
          durationMs,
          data
        };
      } else {
        return {
          ok: false,
          durationMs,
          statusText: `HTTP ${resp.status}: ${resp.statusText}`
        };
      }
    } catch (err) {
      return {
        ok: false,
        durationMs: Math.round(performance.now() - startTime),
        error: err.message
      };
    }
  }

  async function updateServerStatusIndicator() {
    const res = await pingServer();
    if (res.ok) {
      el.serverStatusBtn.className = 'status-pill status-online';
      el.serverStatusText.textContent = 'API Connected';
      el.serverPingMs.textContent = `${res.durationMs} ms`;
    } else {
      el.serverStatusBtn.className = 'status-pill status-offline';
      el.serverStatusText.textContent = 'API Offline';
      el.serverPingMs.textContent = '--';
    }
  }

  // Poll health periodically and load Recent Batches sidebar on startup
  updateServerStatusIndicator();
  loadRecentBatches();
  setInterval(updateServerStatusIndicator, 15000);

  // ============================================================================
  // File Upload & Staging Handlers
  // ============================================================================
  function updateStartButtonState() {
    const count = state.stagedFiles.length;
    const hasSubject = (el.inputSubjectCode.value || '').trim().length > 0;
    el.btnSheetCount.textContent = count;
    el.btnStartProcessing.disabled = count === 0 || !hasSubject;
  }

  el.inputSubjectCode.addEventListener('input', updateStartButtonState);

  // Roster CSV Handler (supports roll-only CSV or roll,name,email CSV)
  function parseCsvRowSimple(line) {
    const cols = [];
    let cur = '';
    let inQuotes = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (ch === '"') {
        if (inQuotes && line[i + 1] === '"') {
          cur += '"';
          i++;
        } else {
          inQuotes = !inQuotes;
        }
      } else if (ch === ',' && !inQuotes) {
        cols.push(cur.trim());
        cur = '';
      } else {
        cur += ch;
      }
    }
    cols.push(cur.trim());
    return cols;
  }

  el.rosterDropArea.addEventListener('click', () => el.inputRosterFile.click());
  el.inputRosterFile.addEventListener('change', (e) => {
    const file = e.target.files[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = (evt) => {
      const text = evt.target.result;
      const lines = text.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
      const parsedRolls = [];
      const details = {};
      let rollIdx = 0;
      let nameIdx = 1;
      let emailIdx = 2;

      lines.forEach((line, lineNum) => {
        const cols = parseCsvRowSimple(line);
        const lowCols = cols.map(c => c.toLowerCase());
        const isHeader = lineNum === 0 && lowCols.some(c =>
          c.includes('roll') || c.includes('enrol') || c === 'name' || c.includes('student name') || c.includes('email')
        );
        if (isHeader) {
          const rI = lowCols.findIndex(c => c.includes('roll') || c.includes('enrol'));
          const nI = lowCols.findIndex(c => c.includes('name'));
          const eI = lowCols.findIndex(c => c.includes('mail'));
          if (rI >= 0) rollIdx = rI;
          if (nI >= 0) nameIdx = nI;
          if (eI >= 0) emailIdx = eI;
          return;
        }

        const rollRaw = (cols[rollIdx] || '').replace(/['"]/g, '').trim();
        if (!rollRaw || rollRaw.toLowerCase().includes('roll') || rollRaw.toLowerCase().includes('enrol')) {
          return;
        }
        const roll = rollRaw.toUpperCase();
        parsedRolls.push(roll);
        details[roll] = {
          roll,
          name: (cols[nameIdx] || '').trim(),
          email: (cols[emailIdx] || '').trim(),
        };
      });

      // Safe limit up to 500 rolls to avoid browser memory lag
      state.rosterList = [...new Set(parsedRolls)].slice(0, 500);
      state.rosterDetails = details;
      el.rosterStatusLabel.textContent = `Selected: ${file.name}`;
      el.rosterCountChip.textContent = `${state.rosterList.length} students loaded`;
      el.rosterSummary.style.display = 'flex';
      showToast(`Loaded roster with ${state.rosterList.length} roll numbers.`);
    };
    reader.readAsText(file);
  });

  el.btnClearRoster.addEventListener('click', (e) => {
    e.stopPropagation();
    state.rosterList = [];
    state.rosterDetails = {};
    el.inputRosterFile.value = '';
    el.rosterStatusLabel.textContent = 'Click to select roster CSV (roll, or roll,name,email)';
    el.rosterSummary.style.display = 'none';
    showToast('Class roster cleared.');
  });

  if (el.btnDownloadSampleRoster) {
    el.btnDownloadSampleRoster.addEventListener('click', (e) => {
      e.stopPropagation();
      const sampleCsv = [
        'roll,name,email',
        '0801CA251001,Aarav Sharma,aarav.sharma@example.edu',
        '0801CA251002,Diya Patel,diya.patel@example.edu',
        '0801CA251003,Rohan Verma,rohan.verma@example.edu',
      ].join('\r\n');
      const blob = new Blob([sampleCsv], { type: 'text/csv;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'sample_roster.csv';
      a.click();
      URL.revokeObjectURL(url);
      showToast('Downloaded sample_roster.csv');
    });
  }

  // Sheet Files Drag & Drop
  el.btnBrowseSheets.addEventListener('click', (e) => {
    e.stopPropagation();
    el.inputSheetFiles.click();
  });
  el.sheetsDropZone.addEventListener('click', () => el.inputSheetFiles.click());

  ['dragenter', 'dragover'].forEach(eventName => {
    el.sheetsDropZone.addEventListener(eventName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      el.sheetsDropZone.classList.add('dragover');
    }, false);
  });

  ['dragleave', 'drop'].forEach(eventName => {
    el.sheetsDropZone.addEventListener(eventName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      el.sheetsDropZone.classList.remove('dragover');
    }, false);
  });

  el.sheetsDropZone.addEventListener('drop', (e) => {
    const dt = e.dataTransfer;
    const files = dt.files;
    stageFiles(Array.from(files));
  });

  el.inputSheetFiles.addEventListener('change', (e) => {
    stageFiles(Array.from(e.target.files));
  });

  function revokeStagedObjectUrls() {
    (state.stagedObjectUrls || []).forEach(u => {
      try { URL.revokeObjectURL(u); } catch (e) {}
    });
    state.stagedObjectUrls = [];
  }

  function dataUrlToBlob(b64Data, mime = 'image/jpeg') {
    const bin = atob(b64Data);
    const len = bin.length;
    const bytes = new Uint8Array(len);
    for (let i = 0; i < len; i++) bytes[i] = bin.charCodeAt(i);
    return new Blob([bytes], { type: mime });
  }

  async function stageFiles(files) {
    const validImageExts = ['.jpg', '.jpeg', '.png', '.webp'];
    const incoming = [];
    const pdfFiles = [];

    files.forEach(f => {
      const dotIdx = f.name.lastIndexOf('.');
      const ext = dotIdx >= 0 ? f.name.substring(dotIdx).toLowerCase() : '';
      if (validImageExts.includes(ext)) {
        incoming.push(f);
      } else if (ext === '.pdf' || f.type === 'application/pdf') {
        pdfFiles.push(f);
      }
    });

    if (pdfFiles.length > 0) {
      showToast(`Extracting pages from ${pdfFiles.length} PDF bundle(s)...`, 4000);
      for (const pdfFile of pdfFiles) {
        try {
          const fd = new FormData();
          fd.append('file', pdfFile);
          fd.append('scale', '2.0');
          fd.append('mode', 'staged');
          const resp = await fetch(`${state.apiBaseUrl}/v2/convert-pdf`, {
            method: 'POST',
            headers: { 'X-API-Key': state.apiKey },
            body: fd,
          });
          if (!resp.ok) {
            const errJson = await resp.json().catch(() => ({}));
            throw new Error(errJson.detail || `HTTP ${resp.status}`);
          }
          const pdfRes = await resp.json();
          const stem = pdfFile.name.replace(/\.pdf$/i, '');
          (pdfRes.pages || []).forEach(pg => {
            const pgName = `${stem}_p${String(pg.page_number || 1).padStart(3, '0')}.jpg`;
            if (pdfRes.mode === 'staged' && pdfRes.session_id && pg.filename) {
              incoming.push({
                isStagedPdfPage: true,
                name: pgName,
                session_id: pdfRes.session_id,
                server_filename: pg.filename,
                image_url: pg.image_url || `/v2/pdf-sessions/${pdfRes.session_id}/${pg.filename}`,
                _thumbObjectUrl: '',
              });
            } else if (pg.base64_data) {
              const blob = dataUrlToBlob(pg.base64_data, 'image/jpeg');
              incoming.push(new File([blob], pgName, { type: 'image/jpeg' }));
            }
          });
          showToast(`Loaded ${pdfRes.total_pages || 0} pages from ${pdfFile.name}.`);
        } catch (err) {
          showToast(`Could not split PDF "${pdfFile.name}": ${err.message}`);
        }
      }
    }

    if (incoming.length === 0) {
      if (pdfFiles.length === 0) {
        showToast('Please select valid image (.png, .jpg, .webp) or .pdf files');
      }
      return;
    }

    const existingNames = new Set(state.stagedFiles.map(f => f.name.toLowerCase()));
    let dupCount = 0;
    incoming.forEach(f => {
      if (existingNames.has(f.name.toLowerCase())) dupCount++;
      existingNames.add(f.name.toLowerCase());
    });

    state.stagedFiles = [...state.stagedFiles, ...incoming];
    renderStagedFiles();
    updateStartButtonState();
    if (dupCount > 0) {
      showToast(`Warning: ${dupCount} file(s) share an existing filename. Use × on thumbnails to remove duplicates.`, 4500);
    }
  }

  function renderStagedFiles() {
    revokeStagedObjectUrls();
    if (state.stagedFiles.length === 0) {
      el.stagedFilesContainer.style.display = 'none';
      el.stagedThumbs.innerHTML = '';
      return;
    }

    el.stagedFilesContainer.style.display = 'block';
    el.stagedCountLabel.textContent = `${state.stagedFiles.length} sheets selected`;
    el.stagedThumbs.innerHTML = '';

    const seenNames = new Set();
    const dupSet = new Set();
    state.stagedFiles.forEach(f => {
      const k = f.name.toLowerCase();
      if (seenNames.has(k)) dupSet.add(k);
      seenNames.add(k);
    });

    const renderLimit = Math.min(state.stagedFiles.length, 24);
    for (let i = 0; i < renderLimit; i++) {
      const f = state.stagedFiles[i];
      const item = document.createElement('div');
      item.className = 'thumb-item';

      const img = document.createElement('img');
      img.title = f.name;
      if (f && f.isStagedPdfPage) {
        if (f._thumbObjectUrl) {
          img.src = f._thumbObjectUrl;
        } else if (f.image_url) {
          fetch(`${state.apiBaseUrl}${f.image_url}`, {
            method: 'GET',
            headers: { 'X-API-Key': state.apiKey },
          })
            .then(r => (r.ok ? r.blob() : null))
            .then(blob => {
              if (!blob) return;
              const objUrl = URL.createObjectURL(blob);
              f._thumbObjectUrl = objUrl;
              state.stagedObjectUrls.push(objUrl);
              img.src = objUrl;
            })
            .catch(() => {});
        }
      } else {
        const objUrl = URL.createObjectURL(f);
        state.stagedObjectUrls.push(objUrl);
        img.src = objUrl;
      }
      item.appendChild(img);

      if (dupSet.has(f.name.toLowerCase())) {
        const dupBadge = document.createElement('span');
        dupBadge.className = 'thumb-dup-badge';
        dupBadge.textContent = 'Dup name';
        item.appendChild(dupBadge);
      }

      const removeBtn = document.createElement('button');
      removeBtn.type = 'button';
      removeBtn.className = 'thumb-remove-btn';
      removeBtn.title = `Remove ${f.name}`;
      removeBtn.innerHTML = '&times;';
      removeBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        state.stagedFiles.splice(i, 1);
        renderStagedFiles();
        updateStartButtonState();
      });
      item.appendChild(removeBtn);

      el.stagedThumbs.appendChild(item);
    }
  }

  /**
   * Preprocess file for safe, efficient upload: Automatically resizes client-side
   * above maxEdge 2400px (~1700px portrait A4 width, safely above 1200px min) and compresses to JPEG.
   * Respects EXIF orientation metadata via createImageBitmap from-image.
   */
  async function prepareImageForUpload(file) {
    return new Promise((resolve) => {
      const maxEdge = 2400;

      const renderToJpeg = (source, naturalW, naturalH) => {
        let w = naturalW;
        let h = naturalH;

        if (w > maxEdge || h > maxEdge) {
          if (w > h) {
            h = Math.round((h * maxEdge) / w);
            w = maxEdge;
          } else {
            w = Math.round((w * maxEdge) / h);
            h = maxEdge;
          }
        }

        const canvas = document.createElement('canvas');
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext('2d');
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = 'high';
        ctx.drawImage(source, 0, 0, w, h);

        canvas.toBlob((blob) => {
          if (!blob) {
            resolve(file);
            return;
          }
          const resizedFile = new File([blob], file.name.replace(/\.[^.]+$/, '.jpg'), { type: 'image/jpeg' });
          resolve(resizedFile);
        }, 'image/jpeg', 0.92);
      };

      if (typeof createImageBitmap === 'function') {
        createImageBitmap(file, { imageOrientation: 'from-image' })
          .then((bmp) => {
            renderToJpeg(bmp, bmp.width, bmp.height);
          })
          .catch(() => {
            const img = new Image();
            const objUrl = URL.createObjectURL(file);
            img.onload = () => {
              URL.revokeObjectURL(objUrl);
              renderToJpeg(img, img.naturalWidth || img.width, img.naturalHeight || img.height);
            };
            img.onerror = () => {
              URL.revokeObjectURL(objUrl);
              resolve(file);
            };
            img.src = objUrl;
          });
      } else {
        const img = new Image();
        const objUrl = URL.createObjectURL(file);
        img.onload = () => {
          URL.revokeObjectURL(objUrl);
          renderToJpeg(img, img.naturalWidth || img.width, img.naturalHeight || img.height);
        };
        img.onerror = () => {
          URL.revokeObjectURL(objUrl);
          resolve(file);
        };
        img.src = objUrl;
      }
    });
  }

  el.btnClearStaged.addEventListener('click', () => {
    state.stagedFiles = [];
    el.inputSheetFiles.value = '';
    renderStagedFiles();
    updateStartButtonState();
  });

  // ============================================================================
  // Batch Execution Pipeline (View 2) + Unified Single-Sheet Predict Helper
  // ============================================================================
  function applyPredictResultToSheet(item, data) {
    item.status = 'DONE';
    item.error = null;
    item.format_id = data.format_id || data.detected_format || 'UNKNOWN';
    item.enrolment = data.enrolment || {};
    item.subject_code = data.subject_code || {};
    item.total_marks = data.total_marks || {};
    item.field_boxes = data.field_boxes || null;
    item.rescan_recommended = Boolean(data.rescan_recommended);
    if (data.image_preview) {
      if (item.thumbUrl && typeof item.thumbUrl === 'string' && item.thumbUrl.startsWith('blob:')) {
        try { URL.revokeObjectURL(item.thumbUrl); } catch (e) {}
      }
      item.thumbUrl = data.image_preview;
    }

    item.final_enrolment = (item.enrolment.value || '').toUpperCase();
    item.final_total_marks = (item.total_marks.value !== undefined && item.total_marks.value !== null) ? item.total_marks.value : '';

    const qList = Array.isArray(data.q_marks) ? data.q_marks : (Array.isArray(data.question_marks) ? data.question_marks : []);
    item.q_marks = qList;
    for (let qi = 1; qi <= 5; qi++) {
      item[`q${qi}`] = '';
    }
    qList.forEach((qm, idx) => {
      const num = qm.q !== undefined ? qm.q : (qm.q_number !== undefined ? qm.q_number : (qm.question !== undefined ? qm.question : (idx + 1)));
      if (num >= 1 && num <= 5) {
        item[`q${num}`] = (qm.value !== undefined && qm.value !== null) ? qm.value : '';
      }
    });
    item.marks_sum = data.marks_sum || null;

    const hasEnrolVal = Boolean(item.enrolment && item.enrolment.value);
    const hasTotalVal = Boolean(item.total_marks && item.total_marks.value !== null && item.total_marks.value !== undefined);
    const hasValues = hasEnrolVal || hasTotalVal;
    const pageFlag = Boolean(data.page_status === 'CUT_OFF' || data.page_status === 'NOT_FOUND' ||
      (Array.isArray(data.review_reasons) && data.review_reasons.some(r => r.startsWith('PAGE_') || r === 'PAGE_CUT_OFF_OR_UNRECOGNISED')));

    const isUnrecognised = (item.format_id === 'UNKNOWN') || (!hasValues) || pageFlag || item.rescan_recommended;
    item.review_reasons = Array.isArray(data.review_reasons) ? [...data.review_reasons] : [];
    item.is_confirmed = false;
    item.verified_by_user = false;

    if (isUnrecognised) {
      item.rescan_recommended = true;
      item.needs_review = true;
      if (!item.review_reasons.includes('SHEET_NOT_RECOGNISED')) {
        item.review_reasons.unshift('SHEET_NOT_RECOGNISED');
      }
    } else {
      const eReview = Boolean(item.enrolment.needs_review);
      const aReview = Boolean(data.alignment && data.alignment.needs_review);
      const tmFlags = Array.isArray(item.total_marks.flags) ? item.total_marks.flags : [];
      const tmReview = tmFlags.includes('needs_review') ||
        (Array.isArray(data.review_reasons) && data.review_reasons.some(r => String(r).startsWith('TOTAL_MARKS_REVIEW')));
      const qReview = Boolean(data.needs_review) ||
        (Array.isArray(data.review_reasons) && data.review_reasons.some(r => String(r).startsWith('Q_MARKS_REVIEW')));
      item.needs_review = eReview || aReview || tmReview || qReview;
    }
  }

  async function processSingleSheetItem(item, markUnrecognisedOnFail = false) {
    try {
      const formData = new FormData();
      let endpoint = `${state.apiBaseUrl}/v2/predict`;
      if (item.file && item.file.isStagedPdfPage && item.file.session_id && item.file.server_filename) {
        endpoint = `${state.apiBaseUrl}/v2/predict-staged`;
        formData.append('session_id', item.file.session_id);
        formData.append('filename', item.file.server_filename);
      } else {
        const uploadFile = await prepareImageForUpload(item.file);
        formData.append('file', uploadFile);
      }
      formData.append('extract_total_marks', 'true');
      formData.append('extract_question_marks', 'true');
      if (state.subjectCodeDeclared) {
        formData.append('subject_code_declared', state.subjectCodeDeclared);
      }

      const resp = await fetch(endpoint, {
        method: 'POST',
        headers: {
          'X-API-Key': state.apiKey || 'ep_admin_master_secret_key_deploy2'
        },
        body: formData
      });

      if (!resp.ok) {
        throw new Error(`Server returned HTTP ${resp.status}`);
      }

      const data = await resp.json();
      applyPredictResultToSheet(item, data);
      return true;
    } catch (err) {
      item.status = 'FAILED';
      item.error = err.message || 'Network / Inference error';
      item.is_confirmed = false;
      item.needs_review = true;
      item.rescan_recommended = true;
      item.review_reasons = markUnrecognisedOnFail ? ['SHEET_NOT_RECOGNISED', 'API_ERROR'] : ['API_ERROR'];
      return false;
    }
  }

  el.btnStartProcessing.addEventListener('click', () => {
    state.examName = el.inputExamName.value.trim() || 'Exam Batch';
    state.subjectCodeDeclared = el.inputSubjectCode.value.trim().toUpperCase();

    if (!state.subjectCodeDeclared) {
      alert('Please provide a Subject Code.');
      return;
    }
    if (state.stagedFiles.length === 0) {
      alert('Please add at least one exam cover sheet.');
      return;
    }

    startBatchProcessing();
  });

  function formatEtaSeconds(sec) {
    if (!Number.isFinite(sec) || sec <= 0) return '';
    const rounded = Math.ceil(sec);
    if (rounded < 60) return `~${rounded}s left`;
    const mins = Math.floor(rounded / 60);
    const rem = rounded % 60;
    return `~${mins}m ${rem}s left`;
  }

  async function startBatchProcessing() {
    state.isProcessing = true;
    state.cancelRequested = false;
    state.currentBatchId = null;

    state.processedSheets = state.stagedFiles.map((f, idx) => ({
      id: idx + 1,
      file: f,
      filename: f.name,
      thumbUrl: (f && f.isStagedPdfPage) ? (f._thumbObjectUrl || '') : URL.createObjectURL(f),
      status: 'QUEUED', // 'QUEUED' | 'READING' | 'DONE' | 'FAILED'
      error: null,
      enrolment: null,
      subject_code: null,
      total_marks: null,
      field_boxes: null,
      format_id: null,
      needs_review: false,
      rescan_recommended: false,
      review_reasons: [],
      is_confirmed: false,
      verified_by_user: false,
      final_enrolment: '',
      final_total_marks: '',
      notes: ''
    }));

    switchView('PROCESSING');
    renderProcessingQueue();

    let completedCount = 0;
    let nextIdx = 0;
    const total = state.processedSheets.length;
    const batchStartMs = performance.now();
    const hwCores = (typeof navigator !== 'undefined' && Number(navigator.hardwareConcurrency))
      ? Number(navigator.hardwareConcurrency)
      : 4;
    const concurrency = Math.min(total, Math.max(2, Math.min(4, Math.floor(hwCores / 2))));

    const refreshProgress = (activeFilename) => {
      const pct = total > 0 ? Math.round((completedCount / total) * 100) : 0;
      if (activeFilename) {
        el.procProgressTitle.textContent = `Reading ${activeFilename}...`;
      }
      el.procProgressFraction.textContent = `${completedCount} / ${total} completed`;
      el.procProgressPct.textContent = `${pct}%`;
      el.procProgressBar.style.width = `${pct}%`;
      if (el.procProgressEta) {
        if (completedCount >= 1 && completedCount < total) {
          const elapsedSec = (performance.now() - batchStartMs) / 1000;
          const secPerSheet = elapsedSec / completedCount;
          el.procProgressEta.textContent = formatEtaSeconds((total - completedCount) * secPerSheet);
        } else {
          el.procProgressEta.textContent = '';
        }
      }
    };

    refreshProgress(state.processedSheets[0] ? state.processedSheets[0].filename : '');

    async function runWorker() {
      while (!state.cancelRequested) {
        const myIdx = nextIdx;
        nextIdx++;
        if (myIdx >= total) break;

        const item = state.processedSheets[myIdx];
        item.status = 'READING';
        updateQueueItemView(item);
        refreshProgress(item.filename);

        await processSingleSheetItem(item, false);

        completedCount++;
        updateQueueItemView(item);
        refreshProgress(null);
      }
    }

    const workers = [];
    for (let w = 0; w < concurrency; w++) {
      workers.push(runWorker());
    }
    await Promise.all(workers);

    state.isProcessing = false;
    el.procProgressTitle.textContent = state.cancelRequested ? 'Processing stopped.' : 'Batch processing complete!';
    if (el.procProgressEta) el.procProgressEta.textContent = '';
    el.btnCancelProcessing.style.display = 'none';
    el.btnProceedToReview.style.display = 'inline-flex';

    // Sort processed sheets ascending by enrolment (natural order) and evaluate batch quality
    if (!state.cancelRequested) {
      state.processedSheets.sort(compareSheetsByEnrolment);
      state.sortBy = 'roll';
      state.sortDir = 'asc';
    }
    evaluateBatchLevelQuality();

    // Save processed batch snapshot into SQLite history
    await saveCurrentBatchToHistory({ refreshRecent: false });

    // Automatically transition to Review view if all completed cleanly without failures
    const anyFailed = state.processedSheets.some(s => s.status === 'FAILED');
    if (!state.cancelRequested && !anyFailed) {
      setTimeout(() => switchView('REVIEW'), 700);
    }
  }

  function renderProcessingQueue() {
    el.queueGrid.innerHTML = '';
    el.btnCancelProcessing.style.display = 'inline-flex';
    el.btnProceedToReview.style.display = 'none';

    state.processedSheets.forEach(item => {
      const card = document.createElement('div');
      card.className = 'queue-card';
      card.id = `queue-card-${item.id}`;

      card.innerHTML = `
        <img class="queue-thumb" src="${item.thumbUrl}" alt="thumb" />
        <div class="queue-info">
          <div class="queue-name" title="${item.filename}">${item.filename}</div>
          <div class="queue-status-row" id="queue-status-${item.id}">
            <span class="badge badge-neutral">Queued</span>
          </div>
        </div>
      `;
      el.queueGrid.appendChild(card);
    });
  }

  async function retryQueueItem(sheetId) {
    const item = state.processedSheets.find(s => s.id === sheetId);
    if (!item || !item.file || item.status === 'READING') return;
    item.status = 'READING';
    updateQueueItemView(item);
    const ok = await processSingleSheetItem(item, false);
    updateQueueItemView(item);
    evaluateBatchLevelQuality();
    if (el.viewReview && el.viewReview.classList.contains('active')) {
      renderReviewDashboard();
    }
    await saveCurrentBatchToHistory();
    showToast(ok ? `Retried #${item.id}: read succeeded.` : `Retry failed for #${item.id}.`);
  }

  function updateQueueItemView(item) {
    const cardEl = document.getElementById(`queue-card-${item.id}`);
    if (cardEl && item.thumbUrl) {
      const thumbImg = cardEl.querySelector('.queue-thumb');
      if (thumbImg && (!thumbImg.getAttribute('src') || thumbImg.getAttribute('src') !== item.thumbUrl)) {
        thumbImg.src = item.thumbUrl;
      }
    }
    const statusContainer = document.getElementById(`queue-status-${item.id}`);
    if (!statusContainer) return;

    if (item.status === 'QUEUED') {
      statusContainer.innerHTML = '<span class="badge badge-neutral">Queued</span>';
    } else if (item.status === 'READING') {
      statusContainer.innerHTML = '<span class="badge badge-primary">Reading...</span>';
    } else if (item.status === 'DONE') {
      if (item.rescan_recommended) {
        statusContainer.innerHTML = '<span class="badge badge-danger">Rescan</span>';
      } else if (item.needs_review) {
        statusContainer.innerHTML = '<span class="badge badge-warning">Check</span>';
      } else {
        statusContainer.innerHTML = '<span class="badge badge-success">Done (OK)</span>';
      }
    } else if (item.status === 'FAILED') {
      statusContainer.innerHTML = `<span class="badge badge-danger" title="${escapeHtml(item.error || '')}">Failed</span> <button type="button" class="btn-text-danger btn-retry" data-id="${item.id}">Retry</button>`;
      const retryBtn = statusContainer.querySelector('.btn-retry');
      if (retryBtn) {
        retryBtn.addEventListener('click', () => retryQueueItem(item.id));
      }
    }
  }

  el.btnCancelProcessing.addEventListener('click', () => {
    state.cancelRequested = true;
    showToast('Stopping processing queue...');
  });

  el.btnProceedToReview.addEventListener('click', () => {
    switchView('REVIEW');
  });

  // ============================================================================
  // Batch Review Quality & Diagnostics Logic
  // ============================================================================
  function evaluateBatchLevelQuality() {
    const summary = evaluateBatchSheetTriage(state.processedSheets, {
      rosterList: state.rosterList || [],
      rosterDetails: state.rosterDetails || {},
      declaredSubjectCode: state.subjectCodeDeclared || '',
      maxPerQ: 14,
    });
    state.missingRosterRolls = summary.missingRosterRolls;
    state.batchConsensusMismatch = summary.batchConsensusMismatch;
  }

  // ============================================================================
  // Review Dashboard View (View 3)
  // ============================================================================
  function updateReviewCounterBadges() {
    const total = state.processedSheets.length;
    const rollCounts = buildOtherRollsMap(state.processedSheets);
    let rescan = 0;
    let check = 0;
    let alright = 0;
    let verified = 0;

    state.processedSheets.forEach(s => {
      const disp = getSheetDisplayStatus(s, { rollCounts });
      if (disp === 'RESCAN') rescan++;
      else if (disp === 'CHECK') check++;
      else if (disp === 'VERIFIED') verified++;
      else alright++;
    });

    el.countTotal.textContent = total;
    if (el.countVerified) el.countVerified.textContent = verified;
    if (el.countAlright) el.countAlright.textContent = alright;
    el.countCheck.textContent = check;
    el.countRescan.textContent = rescan;

    if (el.revStatusChip && el.revStatusChipText) {
      if (rescan > 0) {
        el.revStatusChip.className = 'status-chip status-chip-danger';
        el.revStatusChipText.textContent = `${rescan} Rescan`;
      } else if (check > 0) {
        el.revStatusChip.className = 'status-chip status-chip-warn';
        el.revStatusChipText.textContent = `${check} Needs Review`;
      } else if (alright > 0) {
        el.revStatusChip.className = 'status-chip status-chip-alright';
        el.revStatusChipText.textContent = verified > 0 ? `${alright} Alright • ${verified} Verified` : `${alright} Alright`;
      } else {
        el.revStatusChip.className = 'status-chip status-chip-verified';
        el.revStatusChipText.textContent = total > 0 ? 'All Verified' : 'Ready';
      }
    }

    el.chipAllCount.textContent = total;
    if (el.chipVerifiedCount) el.chipVerifiedCount.textContent = verified;
    if (el.chipAlrightCount) el.chipAlrightCount.textContent = alright;
    el.chipCheckCount.textContent = check;
    el.chipRescanCount.textContent = rescan;
    return rollCounts;
  }

  function patchReviewRowsByIds(sheetIds) {
    if (!el.reviewTableBody) return;
    const rollCounts = updateReviewCounterBadges();
    const seen = new Set();
    (sheetIds || []).forEach(sheetId => {
      if (seen.has(sheetId)) return;
      seen.add(sheetId);
      const sheet = state.processedSheets.find(item => item.id === sheetId);
      if (!sheet) return;
      const existingTr = el.reviewTableBody.querySelector(`tr[data-sheet-id="${sheetId}"]`);
      if (existingTr) {
        existingTr.replaceWith(createReviewTableRow(sheet, rollCounts));
      }
    });
  }

  function patchReviewRowById(sheetId) {
    patchReviewRowsByIds([sheetId]);
  }

  function renderReviewDashboard() {
    el.revSubjectBadge.textContent = state.subjectCodeDeclared || 'NOT SPECIFIED';
    if (el.revExamTitle) el.revExamTitle.textContent = state.examName || 'Exam Evaluation Batch';
    el.revExamBadge.textContent = `EXAM: ${state.examName || 'UNNAMED'}`;
    if (el.revRosterCountPill) el.revRosterCountPill.textContent = String(state.rosterList.length || 0);

    // Render Diagnostic Warning Banners
    renderAlertBanners();

    // Update 5-Card Aggregate Counters
    updateReviewCounterBadges();

    // Render Missing Roster Box
    if (state.missingRosterRolls.length > 0) {
      el.missingRosterBox.style.display = 'block';
      el.missingRosterCount.textContent = state.missingRosterRolls.length;
      el.missingTagsGrid.innerHTML = state.missingRosterRolls
        .map(r => `<span class="roster-missing-tag">${escapeHtml(r)}</span>`)
        .join('');
    } else {
      el.missingRosterBox.style.display = 'none';
    }

    renderCoAttainmentSummary();
    renderReviewTable();
  }

  function syncStudentNameToState(rollRaw, nameRaw, emailRaw = null) {
    const roll = String(rollRaw || '').trim().toUpperCase();
    const name = String(nameRaw || '').trim();
    const email = emailRaw !== null && emailRaw !== undefined ? String(emailRaw).trim() : null;
    if (!roll) return;

    if (!state.rosterDetails[roll]) {
      state.rosterDetails[roll] = { roll, name, email: email || '' };
    } else {
      state.rosterDetails[roll].name = name;
      if (email !== null) state.rosterDetails[roll].email = email;
    }
    if (state.rosterList.length > 0 && !state.rosterList.includes(roll)) {
      state.rosterList.push(roll);
    }
    state.processedSheets.forEach(s => {
      const sr = String(s.final_enrolment || '').trim().toUpperCase();
      if (sr === roll) {
        s.student_name = name;
        if (email !== null) s.student_email = email;
      }
    });
  }

  let studentModalDraftRows = [];
  let studentModalFilter = 'ALL';
  let studentModalSearch = '';

  function buildStudentDraftRowsFromState() {
    const scannedRolls = new Set();
    state.processedSheets.forEach(s => {
      const r = String(s.final_enrolment || '').trim().toUpperCase();
      if (r && r !== 'UNKNOWN' && r !== 'NONE') scannedRolls.add(r);
    });

    const seen = new Set();
    const rows = [];
    const addRow = (roll, sourceHint) => {
      const r = String(roll || '').trim().toUpperCase();
      if (!r || seen.has(r)) return;
      seen.add(r);
      const det = state.rosterDetails[r] || {};
      const sheetMatch = state.processedSheets.find(s => String(s.final_enrolment || '').trim().toUpperCase() === r);
      const name = (sheetMatch && sheetMatch.student_name) ? sheetMatch.student_name : (det.name || '');
      const email = (sheetMatch && sheetMatch.student_email) ? sheetMatch.student_email : (det.email || '');
      const inRoster = state.rosterList.includes(r);
      const hasSheet = scannedRolls.has(r);
      rows.push({
        roll: r,
        name: String(name || '').trim(),
        email: String(email || '').trim(),
        inRoster,
        hasSheet,
        statusLabel: hasSheet && inRoster ? 'Matched' : (!hasSheet ? 'Missing Sheet' : (state.rosterList.length > 0 ? 'Unrostered' : (sourceHint || 'Scanned'))),
      });
    };

    state.rosterList.forEach(r => addRow(r, 'Roster'));
    Object.keys(state.rosterDetails || {}).forEach(r => addRow(r, 'Roster'));
    state.processedSheets.forEach(s => addRow(s.final_enrolment, 'Scanned'));
    return rows;
  }

  function renderStudentModalTable() {
    if (!el.studentListTableBody) return;
    const missingNameCnt = studentModalDraftRows.filter(r => !String(r.name || '').trim()).length;
    const missingSheetCnt = studentModalDraftRows.filter(r => !r.hasSheet).length;

    if (el.sCountAll) el.sCountAll.textContent = String(studentModalDraftRows.length);
    if (el.sCountMissingName) el.sCountMissingName.textContent = String(missingNameCnt);
    if (el.sCountMissingSheet) el.sCountMissingSheet.textContent = String(missingSheetCnt);

    const q = (studentModalSearch || '').trim().toLowerCase();
    const visible = studentModalDraftRows
      .map((row, idx) => ({ row, idx }))
      .filter(({ row }) => {
        if (studentModalFilter === 'MISSING_NAME' && String(row.name || '').trim() !== '') return false;
        if (studentModalFilter === 'MISSING_SHEET' && row.hasSheet) return false;
        if (q) {
          const hay = `${row.roll} ${row.name} ${row.email}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });

    if (visible.length === 0) {
      el.studentListTableBody.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:1.75rem;" class="text-muted">No matching students. Use "+ Add Student Row" or "Import / Merge CSV".</td></tr>';
      return;
    }

    el.studentListTableBody.innerHTML = visible.map(({ row, idx }, displayIdx) => {
      const badgeCls = row.statusLabel === 'Missing Sheet'
        ? 'badge-warning'
        : (row.statusLabel === 'Unrostered' ? 'badge-danger' : 'badge-success');
      return `
        <tr data-draft-idx="${idx}">
          <td class="font-mono text-muted">${displayIdx + 1}</td>
          <td><input type="text" class="form-input form-input-slate mono uppercase s-draft-roll" data-idx="${idx}" value="${escapeHtml(row.roll)}" placeholder="0801CA..." /></td>
          <td><input type="text" class="form-input form-input-slate s-draft-name" data-idx="${idx}" value="${escapeHtml(row.name)}" placeholder="Enter full name" /></td>
          <td><input type="email" class="form-input form-input-slate s-draft-email" data-idx="${idx}" value="${escapeHtml(row.email)}" placeholder="student@example.edu" /></td>
          <td><span class="badge ${badgeCls}">${escapeHtml(row.statusLabel)}</span></td>
          <td style="text-align:right;"><button type="button" class="btn btn-danger-outline btn-sm s-draft-del" data-idx="${idx}" title="Remove from roster">&times;</button></td>
        </tr>
      `;
    }).join('');

    el.studentListTableBody.querySelectorAll('.s-draft-roll').forEach(inp => {
      inp.addEventListener('input', (e) => {
        const i = parseInt(e.target.dataset.idx, 10);
        if (studentModalDraftRows[i]) studentModalDraftRows[i].roll = e.target.value.trim().toUpperCase();
      });
    });
    el.studentListTableBody.querySelectorAll('.s-draft-name').forEach(inp => {
      inp.addEventListener('input', (e) => {
        const i = parseInt(e.target.dataset.idx, 10);
        if (studentModalDraftRows[i]) studentModalDraftRows[i].name = e.target.value;
      });
    });
    el.studentListTableBody.querySelectorAll('.s-draft-email').forEach(inp => {
      inp.addEventListener('input', (e) => {
        const i = parseInt(e.target.dataset.idx, 10);
        if (studentModalDraftRows[i]) studentModalDraftRows[i].email = e.target.value.trim();
      });
    });
    el.studentListTableBody.querySelectorAll('.s-draft-del').forEach(btn => {
      btn.addEventListener('click', () => {
        const i = parseInt(btn.dataset.idx, 10);
        if (i >= 0 && i < studentModalDraftRows.length) {
          studentModalDraftRows.splice(i, 1);
          renderStudentModalTable();
        }
      });
    });
  }

  function openStudentListModal() {
    if (!el.studentListModal) return;
    studentModalDraftRows = buildStudentDraftRowsFromState();
    studentModalFilter = 'ALL';
    studentModalSearch = '';
    if (el.inputStudentModalSearch) el.inputStudentModalSearch.value = '';
    if (el.studentModalFilterChips) {
      el.studentModalFilterChips.querySelectorAll('.chip-btn').forEach(b => {
        b.classList.toggle('active', b.dataset.sfilter === 'ALL');
      });
    }
    renderStudentModalTable();
    el.studentListModal.style.display = 'flex';
  }

  function closeStudentListModal() {
    if (el.studentListModal) el.studentListModal.style.display = 'none';
  }

  function parseRosterCsvText(text) {
    const lines = String(text || '').split(/\r?\n/).map(l => l.trim()).filter(Boolean);
    const parsedRolls = [];
    const details = {};
    let rollIdx = 0;
    let nameIdx = 1;
    let emailIdx = 2;

    lines.forEach((line, lineNum) => {
      const cols = parseCsvRowSimple(line);
      const lowCols = cols.map(c => c.toLowerCase());
      const isHeader = lineNum === 0 && lowCols.some(c =>
        c.includes('roll') || c.includes('enrol') || c === 'name' || c.includes('student name') || c.includes('email')
      );
      if (isHeader) {
        const rI = lowCols.findIndex(c => c.includes('roll') || c.includes('enrol'));
        const nI = lowCols.findIndex(c => c.includes('name'));
        const eI = lowCols.findIndex(c => c.includes('mail'));
        if (rI >= 0) rollIdx = rI;
        if (nI >= 0) nameIdx = nI;
        if (eI >= 0) emailIdx = eI;
        return;
      }
      const rollRaw = (cols[rollIdx] || '').replace(/['"]/g, '').trim();
      if (!rollRaw || rollRaw.toLowerCase().includes('roll') || rollRaw.toLowerCase().includes('enrol')) return;
      const roll = rollRaw.toUpperCase();
      parsedRolls.push(roll);
      details[roll] = {
        roll,
        name: (cols[nameIdx] || '').trim(),
        email: (cols[emailIdx] || '').trim(),
      };
    });
    return { rolls: [...new Set(parsedRolls)].slice(0, 500), details };
  }

  if (el.btnStudentListInfo) {
    el.btnStudentListInfo.addEventListener('click', openStudentListModal);
  }
  if (el.btnCloseStudentList) el.btnCloseStudentList.addEventListener('click', closeStudentListModal);
  if (el.btnCancelStudentList) el.btnCancelStudentList.addEventListener('click', closeStudentListModal);

  if (el.studentModalFilterChips) {
    el.studentModalFilterChips.querySelectorAll('.chip-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        studentModalFilter = btn.dataset.sfilter || 'ALL';
        el.studentModalFilterChips.querySelectorAll('.chip-btn').forEach(b => b.classList.toggle('active', b === btn));
        renderStudentModalTable();
      });
    });
  }
  if (el.inputStudentModalSearch) {
    el.inputStudentModalSearch.addEventListener('input', (e) => {
      studentModalSearch = e.target.value;
      renderStudentModalTable();
    });
  }
  if (el.btnAddStudentRow) {
    el.btnAddStudentRow.addEventListener('click', () => {
      studentModalDraftRows.push({
        roll: '',
        name: '',
        email: '',
        inRoster: true,
        hasSheet: false,
        statusLabel: 'New Entry',
      });
      studentModalFilter = 'ALL';
      if (el.studentModalFilterChips) {
        el.studentModalFilterChips.querySelectorAll('.chip-btn').forEach(b => b.classList.toggle('active', b.dataset.sfilter === 'ALL'));
      }
      renderStudentModalTable();
      const inputs = el.studentListTableBody ? el.studentListTableBody.querySelectorAll('.s-draft-roll') : [];
      if (inputs.length > 0) inputs[inputs.length - 1].focus();
    });
  }
  if (el.btnImportRosterModal && el.inputRosterModalFile) {
    el.btnImportRosterModal.addEventListener('click', () => el.inputRosterModalFile.click());
    el.inputRosterModalFile.addEventListener('change', (e) => {
      const file = e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (evt) => {
        const { rolls, details } = parseRosterCsvText(evt.target.result);
        const byRoll = new Map(studentModalDraftRows.map(r => [r.roll, r]));
        let merged = 0;
        rolls.forEach(r => {
          const det = details[r] || { roll: r, name: '', email: '' };
          if (byRoll.has(r)) {
            const existing = byRoll.get(r);
            if (det.name) existing.name = det.name;
            if (det.email) existing.email = det.email;
            existing.inRoster = true;
          } else {
            const scanned = state.processedSheets.some(s => String(s.final_enrolment || '').trim().toUpperCase() === r);
            studentModalDraftRows.push({
              roll: r,
              name: det.name || '',
              email: det.email || '',
              inRoster: true,
              hasSheet: scanned,
              statusLabel: scanned ? 'Matched' : 'Missing Sheet',
            });
          }
          merged++;
        });
        renderStudentModalTable();
        showToast(`Merged ${merged} students from ${file.name}.`);
      };
      reader.readAsText(file);
      e.target.value = '';
    });
  }
  if (el.btnDownloadRosterCsv) {
    el.btnDownloadRosterCsv.addEventListener('click', () => {
      const lines = ['roll,name,email'];
      studentModalDraftRows
        .filter(r => String(r.roll || '').trim())
        .forEach(r => {
          lines.push([r.roll.trim().toUpperCase(), r.name.trim(), r.email.trim()].map(csvCell).join(','));
        });
      const subj = (state.subjectCodeDeclared || 'CLASS').replace(/[^a-zA-Z0-9_-]/g, '_');
      triggerBlobDownload(new Blob(['\uFEFF' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' }), `${subj}_Student_List.csv`);
      showToast('Downloaded updated Student List CSV.');
    });
  }
  if (el.btnSaveStudentList) {
    el.btnSaveStudentList.addEventListener('click', async () => {
      const cleanList = [];
      const cleanDetails = {};
      studentModalDraftRows.forEach(r => {
        const roll = String(r.roll || '').trim().toUpperCase();
        if (!roll) return;
        const name = String(r.name || '').trim();
        const email = String(r.email || '').trim();
        if (!cleanList.includes(roll)) cleanList.push(roll);
        cleanDetails[roll] = { roll, name, email };
      });
      state.rosterList = cleanList;
      state.rosterDetails = cleanDetails;
      state.processedSheets.forEach(s => {
        const sr = String(s.final_enrolment || '').trim().toUpperCase();
        if (sr && cleanDetails[sr]) {
          s.student_name = cleanDetails[sr].name;
          s.student_email = cleanDetails[sr].email;
        } else {
          s.student_name = '';
          s.student_email = '';
        }
      });
      closeStudentListModal();
      evaluateBatchLevelQuality();
      renderReviewDashboard();
      await saveCurrentBatchToHistory();
      showToast(`Saved ${cleanList.length} student records.`);
    });
  }

  function renderCoQuestionMapBar() {
    if (!el.coQuestionMapBar) return;
    state.coConfig = normalizeCoConfig(state.coConfig);
    el.coQuestionMapBar.innerHTML = `<span class="font-medium text-muted">Q &rarr; CO &amp; Max Marks:</span>` + state.coConfig.questions.map((qm, idx) => {
      const opts = [1, 2, 3, 4, 5].map(c => {
        const coVal = `CO${c}`;
        return `<option value="${coVal}" ${qm.co === coVal ? 'selected' : ''}>${coVal}</option>`;
      }).join('');
      return `
        <span class="co-qmap-chip">
          <strong>Q${qm.q}</strong>
          <select class="co-map-select" data-qidx="${idx}">${opts}</select>
          <span class="text-muted">T</span>
          <input type="number" class="form-input mono co-qmax-input" data-qidx="${idx}" value="${qm.maxMarks}" min="1" max="100" step="0.5" />
        </span>
      `;
    }).join('');

    el.coQuestionMapBar.querySelectorAll('.co-map-select').forEach(sel => {
      sel.addEventListener('change', (e) => {
        const i = parseInt(e.target.dataset.qidx, 10);
        if (!Number.isNaN(i) && state.coConfig.questions[i]) {
          state.coConfig.questions[i].co = e.target.value;
          persistCoConfig(state.coConfig);
          renderCoAttainmentSummary();
          saveCurrentBatchToHistory();
        }
      });
    });

    el.coQuestionMapBar.querySelectorAll('.co-qmax-input').forEach(inp => {
      inp.addEventListener('input', (e) => {
        const i = parseInt(e.target.dataset.qidx, 10);
        const val = parseFloat(e.target.value);
        if (!Number.isNaN(i) && state.coConfig.questions[i] && val > 0) {
          state.coConfig.questions[i].maxMarks = val;
          persistCoConfig(state.coConfig);
          renderCoAttainmentSummary(false);
        }
      });
      inp.addEventListener('change', () => saveCurrentBatchToHistory());
    });
  }

  function renderCoAttainmentSummary(rebuildMapBar = true) {
    if (!el.coAttainmentBody) return;
    state.coConfig = normalizeCoConfig(state.coConfig);
    if (el.inputCoMaxMarks) state.coConfig.maxMarks = parseFloat(el.inputCoMaxMarks.value) || state.coConfig.maxMarks || 14;
    if (el.inputCoL3Pct) state.coConfig.l3Pct = parseFloat(el.inputCoL3Pct.value) || state.coConfig.l3Pct || 65;
    if (el.inputCoL2Pct) state.coConfig.l2Pct = parseFloat(el.inputCoL2Pct.value) || state.coConfig.l2Pct || 50;
    if (el.lblCoL3) el.lblCoL3.textContent = state.coConfig.l3Pct;
    if (el.lblCoL2) el.lblCoL2.textContent = state.coConfig.l2Pct;

    if (rebuildMapBar) renderCoQuestionMapBar();

    const { coStats, questions, coConsolidated, directCourseAt, overallCourseAt, poAttainment, indirect, secondaryCo, directWeightPct, indirectWeightPct } = computeCoAttainment(state.processedSheets, state.rosterDetails, state.coConfig);

    // Update MERN subtitle & overall attainment pill
    const uniqueT = new Set(questions.map(q => q.maxMarks));
    const tLabel = uniqueT.size === 1 ? String(questions[0].maxMarks) : `Custom (${questions.map(q => q.maxMarks).join('/')})`;
    if (el.coSubtitleSummary) {
      el.coSubtitleSummary.innerHTML =
        `Target Marks (T): <strong>${escapeHtml(tLabel)}</strong> &bull; Level 3: &gt;${state.coConfig.l3Pct}% &bull; Level 2: &ge;${state.coConfig.l2Pct}% &bull; Level 1: &lt;${state.coConfig.l2Pct}%`;
    }

    if (el.coOverallLevelBadge) {
      el.coOverallLevelBadge.textContent = overallCourseAt !== null ? `${overallCourseAt.toFixed(2)} / 3.0` : '-- / 3.0';
    }

    if (el.coPoSummaryStrip) {
      const mappedPos = (poAttainment || []).filter(p => p.mappedCount > 0 && p.attainment !== null);
      if (indirect.enabled || secondaryCo.enabled || mappedPos.length > 0) {
        el.coPoSummaryStrip.style.display = 'flex';
        const parts = [];
        if (directCourseAt !== null) {
          parts.push(`<span class="co-po-pill">Direct AT: ${directCourseAt.toFixed(2)}</span>`);
        }
        if (indirect.enabled && overallCourseAt !== null) {
          parts.push(`<span class="co-po-pill">Blended (${directWeightPct}/${indirectWeightPct}): ${overallCourseAt.toFixed(2)}</span>`);
        } else if (secondaryCo.enabled && overallCourseAt !== null) {
          parts.push(`<span class="co-po-pill">With ${escapeHtml(secondaryCo.label)}: ${overallCourseAt.toFixed(2)}</span>`);
        }
        mappedPos.slice(0, 6).forEach(po => {
          parts.push(`<span class="co-po-pill">${escapeHtml(po.key)}: ${po.attainment.toFixed(2)}</span>`);
        });
        if (mappedPos.length > 6) {
          parts.push(`<span class="text-muted">+${mappedPos.length - 6} more POs</span>`);
        }
        el.coPoSummaryStrip.innerHTML = parts.join('');
      } else {
        el.coPoSummaryStrip.style.display = 'none';
        el.coPoSummaryStrip.innerHTML = '';
      }
    }

    // Always-visible 5 CO Boxes (MERN BatchDetailPage:495-525 layout)
    if (el.coCardGrid) {
      el.coCardGrid.innerHTML = coStats.map((st, idx) => {
        const cons = coConsolidated && coConsolidated[idx] ? coConsolidated[idx] : null;
        const shownLevel = (cons && (indirect.enabled || secondaryCo.enabled) && cons.finalAt !== null) ? cons.finalAt : st.meanAt;
        const levelStr = shownLevel !== null ? shownLevel.toFixed(2) : '—';
        const avgObStr = st.avgMarks !== null ? `${st.avgMarks.toFixed(1)} / ${st.maxMarks}` : `— / ${st.maxMarks}`;
        const avgPctStr = st.avgPct !== null ? `${st.avgPct.toFixed(1)}%` : '—';
        return `
          <div class="co-box-card" id="coCard${idx + 1}">
            <div class="co-box-top">
              <span class="co-box-code">${st.co}</span>
              <span class="co-box-q">(${escapeHtml(st.question)})</span>
            </div>
            <div class="co-box-level">
              ${levelStr}${shownLevel !== null ? '<span class="co-level-denom">/ 3</span>' : ''}
            </div>
            <div class="co-box-bottom">
              <span>Avg: ${avgObStr}</span>
              <span class="co-box-pct">${avgPctStr}</span>
            </div>
            <div class="co-box-counts" title="Students per Attainment Level">
              <span class="co-badge co-badge-l3">L3:${st.l3}</span>
              <span class="co-badge co-badge-l2">L2:${st.l2}</span>
              <span class="co-badge co-badge-l1">L1:${st.l1}</span>
            </div>
          </div>
        `;
      }).join('');
    }

    el.coAttainmentBody.innerHTML = coStats.map(st => `
      <tr>
        <td>${st.co}</td>
        <td>${escapeHtml(st.question)}</td>
        <td class="font-mono">${st.maxMarks}</td>
        <td>${st.attempted}</td>
        <td>${st.avgMarks === null ? '--' : st.avgMarks.toFixed(2)}</td>
        <td>${st.avgPct === null ? '--' : st.avgPct.toFixed(1) + '%'}</td>
        <td><strong>${st.meanAt === null ? '--' : st.meanAt.toFixed(2)}</strong></td>
        <td><span class="co-badge co-badge-l3">${st.l3}</span></td>
        <td><span class="co-badge co-badge-l2">${st.l2}</span></td>
        <td><span class="co-badge co-badge-l1">${st.l1}</span></td>
      </tr>
    `).join('');
  }

  // MERN + MFCS CO Settings Modal logic (Questions / PO-PSO Matrix / Indirect & Blend)
  let coModalDraft = null;

  function switchCoModalTab(tabKey) {
    document.querySelectorAll('.co-tab-btn').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.cotab === tabKey);
    });
    if (el.coTabQuestions) el.coTabQuestions.style.display = tabKey === 'questions' ? 'block' : 'none';
    if (el.coTabMatrix) el.coTabMatrix.style.display = tabKey === 'matrix' ? 'block' : 'none';
    if (el.coTabIndirect) el.coTabIndirect.style.display = tabKey === 'indirect' ? 'block' : 'none';
    if (tabKey === 'matrix') renderModalPoMatrix();
  }

  document.querySelectorAll('.co-tab-btn').forEach(btn => {
    btn.addEventListener('click', () => switchCoModalTab(btn.dataset.cotab || 'questions'));
  });

  function readDraftFromModalInputs() {
    if (!coModalDraft) coModalDraft = normalizeCoConfig(state.coConfig);
    const defT = parseFloat(el.modalCoMaxMarks?.value) || 14;
    const l3 = parseFloat(el.modalCoL3Pct?.value) || 65;
    const l2Raw = parseFloat(el.modalCoL2Pct?.value);
    const l2 = Number.isFinite(l2Raw) ? l2Raw : 50;

    if (el.coModalQuestionsGrid) {
      const coSelects = el.coModalQuestionsGrid.querySelectorAll('.modal-q-co');
      const maxInputs = el.coModalQuestionsGrid.querySelectorAll('.modal-q-max');
      const qRows = [];
      for (let i = 0; i < 5; i++) {
        qRows.push({
          q: i + 1,
          co: coSelects[i] ? coSelects[i].value : `CO${i + 1}`,
          maxMarks: maxInputs[i] ? (parseFloat(maxInputs[i].value) || defT) : defT,
        });
      }
      if (qRows.length === 5) coModalDraft.questions = qRows;
    }
    coModalDraft.maxMarks = defT;
    coModalDraft.l3Pct = l3;
    coModalDraft.l2Pct = l2;

    if (el.chkEnableIndirect) coModalDraft.indirect.enabled = Boolean(el.chkEnableIndirect.checked);
    if (el.modalDirectWeightPct) {
      const dw = Number(el.modalDirectWeightPct.value);
      coModalDraft.directWeightPct = Number.isFinite(dw) ? Math.max(0, Math.min(100, dw)) : (coModalDraft.indirect.enabled ? 80 : 100);
    }
    if (el.modalIndirectCoGrid) {
      const indInputs = el.modalIndirectCoGrid.querySelectorAll('.modal-indirect-co-inp');
      if (indInputs.length === 5) {
        coModalDraft.indirect.coLevels = [0, 1, 2, 3, 4].map(i => {
          const rawV = indInputs[i].value.trim();
          if (rawV === '') return null;
          const n = Number(rawV);
          return Number.isFinite(n) ? Math.max(0, Math.min(3, n)) : null;
        });
      }
    }

    if (el.chkEnableSecondaryCo) coModalDraft.secondaryCo.enabled = Boolean(el.chkEnableSecondaryCo.checked);
    if (el.modalSecondaryLabel) coModalDraft.secondaryCo.label = el.modalSecondaryLabel.value.trim() || 'Internal Exam';
    if (el.modalSecondaryWeightPct) {
      const sw = Number(el.modalSecondaryWeightPct.value);
      coModalDraft.secondaryCo.weightPct = Number.isFinite(sw) ? Math.max(0, Math.min(100, sw)) : 30;
    }
    if (el.modalSecondaryCoGrid) {
      const secInputs = el.modalSecondaryCoGrid.querySelectorAll('.modal-secondary-co-inp');
      if (secInputs.length === 5) {
        coModalDraft.secondaryCo.coLevels = [0, 1, 2, 3, 4].map(i => {
          const rawV = secInputs[i].value.trim();
          if (rawV === '') return null;
          const n = Number(rawV);
          return Number.isFinite(n) ? Math.max(0, Math.min(3, n)) : null;
        });
      }
    }
    return normalizeCoConfig(coModalDraft);
  }

  function renderModalPoMatrix() {
    if (!el.poMatrixHead || !el.poMatrixBody) return;
    const cfg = readDraftFromModalInputs();
    const previewData = computeCoAttainment(state.processedSheets, state.rosterDetails, cfg);
    if (el.modalOverallCourseAtBadge) {
      el.modalOverallCourseAtBadge.textContent =
        previewData.overallCourseAt !== null ? `Course AT: ${previewData.overallCourseAt.toFixed(3)}` : 'Course AT: --';
    }

    el.poMatrixHead.innerHTML = `<tr><th>CO</th>${PO_KEYS.map(k => `<th>${k}</th>`).join('')}</tr>`;
    const bodyRows = [];
    for (let i = 1; i <= 5; i++) {
      const coKey = `CO${i}`;
      const cells = PO_KEYS.map(poKey => {
        const val = cfg.poMatrix[coKey][poKey];
        const disp = val ? String(val) : '—';
        const cls = val ? `lv-${val}` : '';
        return `<td><button type="button" class="po-matrix-cell-btn ${cls}" data-co="${coKey}" data-po="${poKey}">${disp}</button></td>`;
      }).join('');
      bodyRows.push(`<tr><th>${coKey}</th>${cells}</tr>`);
    }

    const avgRowCells = previewData.poAttainment.map(po =>
      `<td>${po.avgMapping !== null ? po.avgMapping.toFixed(2) : '—'}</td>`
    ).join('');
    const atRowCells = previewData.poAttainment.map(po =>
      `<td>${po.attainment !== null ? po.attainment.toFixed(2) : '—'}</td>`
    ).join('');
    bodyRows.push(`<tr class="po-matrix-summary-row"><th>Avg Map</th>${avgRowCells}</tr>`);
    bodyRows.push(`<tr class="po-matrix-summary-row"><th>PO AT</th>${atRowCells}</tr>`);

    el.poMatrixBody.innerHTML = bodyRows.join('');
    el.poMatrixBody.querySelectorAll('.po-matrix-cell-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const coKey = btn.dataset.co;
        const poKey = btn.dataset.po;
        const cur = coModalDraft.poMatrix[coKey][poKey];
        coModalDraft.poMatrix[coKey][poKey] = cur === null ? 1 : (cur === 1 ? 2 : (cur === 2 ? 3 : null));
        renderModalPoMatrix();
      });
    });
  }

  function renderModalIndirectAndSecondary(cfg) {
    if (el.chkEnableIndirect) el.chkEnableIndirect.checked = Boolean(cfg.indirect.enabled);
    if (el.modalDirectWeightPct) {
      el.modalDirectWeightPct.value = cfg.indirect.enabled ? cfg.directWeightPct : 80;
    }
    if (el.modalIndirectWeightLabel) {
      const rawDwStr = el.modalDirectWeightPct ? String(el.modalDirectWeightPct.value).trim() : '';
      const dw = rawDwStr !== '' && Number.isFinite(Number(rawDwStr))
        ? Math.max(0, Math.min(100, Number(rawDwStr)))
        : 80;
      el.modalIndirectWeightLabel.textContent = `Indirect Weight: ${Math.max(0, 100 - dw)}%`;
    }
    if (el.modalSurveyRowsStatus) {
      const cnt = cfg.indirect.surveyRows ? cfg.indirect.surveyRows.length : 0;
      el.modalSurveyRowsStatus.textContent = cnt > 0 ? `Loaded ${cnt} survey response(s)` : 'No survey CSV loaded (manual inputs below)';
    }
    if (el.modalIndirectCoGrid) {
      el.modalIndirectCoGrid.innerHTML = [1, 2, 3, 4, 5].map((n, idx) => {
        const v = cfg.indirect.coLevels[idx];
        return `
          <div class="co-indirect-cell">
            <span>Indirect CO${n}</span>
            <input type="number" step="0.01" min="0" max="3" placeholder="0–3" class="form-input mono modal-indirect-co-inp" value="${v !== null ? Number(v.toFixed(3)) : ''}" />
          </div>
        `;
      }).join('');
    }
    if (el.chkEnableSecondaryCo) el.chkEnableSecondaryCo.checked = Boolean(cfg.secondaryCo.enabled);
    if (el.modalSecondaryLabel) el.modalSecondaryLabel.value = cfg.secondaryCo.label || 'Internal Exam';
    if (el.modalSecondaryWeightPct) el.modalSecondaryWeightPct.value = cfg.secondaryCo.weightPct;
    if (el.modalSecondaryCoGrid) {
      el.modalSecondaryCoGrid.innerHTML = [1, 2, 3, 4, 5].map((n, idx) => {
        const v = cfg.secondaryCo.coLevels[idx];
        return `
          <div class="co-indirect-cell">
            <span>Internal CO${n}</span>
            <input type="number" step="0.01" min="0" max="3" placeholder="0–3" class="form-input mono modal-secondary-co-inp" value="${v !== null ? Number(v.toFixed(3)) : ''}" />
          </div>
        `;
      }).join('');
    }
  }

  function openCoSettingsModal() {
    if (!el.coSettingsModal) return;
    coModalDraft = normalizeCoConfig(state.coConfig);
    if (el.modalCoMaxMarks) el.modalCoMaxMarks.value = coModalDraft.maxMarks;
    if (el.modalCoL3Pct) el.modalCoL3Pct.value = coModalDraft.l3Pct;
    if (el.modalCoL2Pct) el.modalCoL2Pct.value = coModalDraft.l2Pct;
    renderModalCoGrid(coModalDraft.questions);
    renderModalIndirectAndSecondary(coModalDraft);
    switchCoModalTab('questions');
    el.coSettingsModal.style.display = 'flex';
  }

  function renderModalCoGrid(questionsList) {
    if (!el.coModalQuestionsGrid) return;
    el.coModalQuestionsGrid.innerHTML = (questionsList || []).map((qm, idx) => {
      const opts = [1, 2, 3, 4, 5].map(c => {
        const coVal = `CO${c}`;
        return `<option value="${coVal}" ${qm.co === coVal ? 'selected' : ''}>${coVal}</option>`;
      }).join('');
      return `
        <div class="co-modal-q-row">
          <strong style="font-size:0.8rem;color:#0f172a;">Q${qm.q}</strong>
          <select class="co-map-select modal-q-co" data-qidx="${idx}">${opts}</select>
          <div style="display:flex;align-items:center;gap:4px;font-size:0.7rem;color:#64748b;">
            <span>T</span>
            <input type="number" class="form-input mono co-qmax-input modal-q-max" data-qidx="${idx}" value="${qm.maxMarks}" min="1" max="100" step="0.5" />
          </div>
        </div>
      `;
    }).join('');
  }

  function closeCoSettingsModal() {
    if (el.coSettingsModal) el.coSettingsModal.style.display = 'none';
  }

  [el.btnOpenCoSettings, el.btnCoCardSettings].forEach(btn => {
    if (btn) btn.addEventListener('click', openCoSettingsModal);
  });
  [el.btnCloseCoSettings, el.btnCancelCoSettings].forEach(btn => {
    if (btn) btn.addEventListener('click', closeCoSettingsModal);
  });
  if (el.modalCoMaxMarks) {
    el.modalCoMaxMarks.addEventListener('input', () => {
      const v = parseFloat(el.modalCoMaxMarks.value);
      if (v > 0 && el.coModalQuestionsGrid) {
        el.coModalQuestionsGrid.querySelectorAll('.modal-q-max').forEach(inp => { inp.value = v; });
      }
    });
  }
  if (el.btnResetCoDefaults) {
    el.btnResetCoDefaults.addEventListener('click', () => {
      if (el.modalCoMaxMarks) el.modalCoMaxMarks.value = 14;
      if (el.modalCoL3Pct) el.modalCoL3Pct.value = 65;
      if (el.modalCoL2Pct) el.modalCoL2Pct.value = 50;
      renderModalCoGrid(defaultCoQuestions(14));
    });
  }
  if (el.btnClearPoMatrix) {
    el.btnClearPoMatrix.addEventListener('click', () => {
      if (!coModalDraft) coModalDraft = normalizeCoConfig(state.coConfig);
      coModalDraft.poMatrix = createEmptyPoMatrix();
      renderModalPoMatrix();
    });
  }
  if (el.modalDirectWeightPct) {
    el.modalDirectWeightPct.addEventListener('input', () => {
      const dw = Math.max(0, Math.min(100, Number(el.modalDirectWeightPct.value) || 0));
      if (el.modalIndirectWeightLabel) el.modalIndirectWeightLabel.textContent = `Indirect Weight: ${100 - dw}%`;
    });
  }
  if (el.btnUploadIndirectCsv && el.inputIndirectCsvFile) {
    el.btnUploadIndirectCsv.addEventListener('click', () => el.inputIndirectCsvFile.click());
    el.inputIndirectCsvFile.addEventListener('change', (e) => {
      const file = e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (evt) => {
        const parsed = parseIndirectSurveyCsv(evt.target.result);
        if (!coModalDraft) coModalDraft = normalizeCoConfig(state.coConfig);
        coModalDraft.indirect.surveyRows = parsed.surveyRows;
        coModalDraft.indirect.coLevels = parsed.coLevels;
        coModalDraft.indirect.enabled = true;
        if (coModalDraft.directWeightPct === 100) coModalDraft.directWeightPct = 80;
        renderModalIndirectAndSecondary(coModalDraft);
        showToast(`Loaded ${parsed.surveyRows.length} indirect survey response(s).`);
      };
      reader.readAsText(file);
      e.target.value = '';
    });
  }
  if (el.btnUploadSecondaryCoCsv && el.inputSecondaryCoCsvFile) {
    el.btnUploadSecondaryCoCsv.addEventListener('click', () => el.inputSecondaryCoCsvFile.click());
    el.inputSecondaryCoCsvFile.addEventListener('change', (e) => {
      const file = e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = (evt) => {
        const levels = parseSecondaryCoCsv(evt.target.result);
        if (!coModalDraft) coModalDraft = normalizeCoConfig(state.coConfig);
        coModalDraft.secondaryCo.coLevels = levels;
        coModalDraft.secondaryCo.enabled = true;
        renderModalIndirectAndSecondary(coModalDraft);
        showToast('Imported internal/secondary CO levels.');
      };
      reader.readAsText(file);
      e.target.value = '';
    });
  }
  if (el.btnApplyCoSettings) {
    el.btnApplyCoSettings.addEventListener('click', () => {
      state.coConfig = readDraftFromModalInputs();
      persistCoConfig(state.coConfig);
      syncCoInputs(state.coConfig);
      renderCoAttainmentSummary(true);
      scheduleSaveBatchToHistory(500);
      closeCoSettingsModal();
      showToast('CO / PO Attainment parameters updated.');
    });
  }

  if (el.btnToggleCoTable) {
    el.btnToggleCoTable.addEventListener('click', () => {
      state.coExpanded = !state.coExpanded;
      if (el.coTableWrap) el.coTableWrap.style.display = state.coExpanded ? 'block' : 'none';
      el.btnToggleCoTable.innerHTML = state.coExpanded ? 'Hide Details &#9652;' : 'Details &#9662;';
    });
  }

  if (el.inputCoMaxMarks) {
    el.inputCoMaxMarks.addEventListener('input', () => {
      const val = parseFloat(el.inputCoMaxMarks.value);
      if (val > 0) {
        state.coConfig = normalizeCoConfig(state.coConfig);
        state.coConfig.maxMarks = val;
        state.coConfig.questions.forEach(q => { q.maxMarks = val; });
        persistCoConfig(state.coConfig);
        renderCoAttainmentSummary(true);
      }
    });
    el.inputCoMaxMarks.addEventListener('change', () => saveCurrentBatchToHistory());
  }

  [el.inputCoL3Pct, el.inputCoL2Pct].forEach(inp => {
    if (inp) {
      inp.addEventListener('input', () => {
        state.coConfig.l3Pct = parseFloat(el.inputCoL3Pct?.value) || 65;
        state.coConfig.l2Pct = parseFloat(el.inputCoL2Pct?.value) || 50;
        persistCoConfig(state.coConfig);
        renderCoAttainmentSummary(false);
      });
      inp.addEventListener('change', () => saveCurrentBatchToHistory());
    }
  });

  function renderAlertBanners() {
    el.alertContainer.innerHTML = '';

    // Consensus Mismatch Alert
    if (state.batchConsensusMismatch) {
      const banner = document.createElement('div');
      banner.className = 'alert-banner alert-warning';
      banner.innerHTML = `
        <svg class="alert-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line></svg>
        <div>
          <strong>Subject Code Warning:</strong> Scanned sheets show a different subject code than declared (<code>${state.subjectCodeDeclared}</code>). Please double-check the exam bundle.
        </div>
      `;
      el.alertContainer.appendChild(banner);
    }

    // Duplicates Alert
    const duplicateSheets = state.processedSheets.filter(s => s.review_reasons.includes('DUPLICATE_ENROLMENT'));
    if (duplicateSheets.length > 0) {
      const banner = document.createElement('div');
      banner.className = 'alert-banner alert-danger';
      banner.innerHTML = `
        <svg class="alert-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>
        <div>
          <strong>Duplicate Roll Numbers Detected:</strong> ${duplicateSheets.length} sheets share the same roll number in this batch. Inspect and verify highlighted rows below.
        </div>
      `;
      el.alertContainer.appendChild(banner);
    }
  }

  function statusRank(sheet) {
    const disp = getSheetDisplayStatus(sheet);
    if (disp === 'RESCAN') return 0;
    if (disp === 'CHECK') return 1;
    if (disp === 'ALRIGHT') return 2;
    return 3;
  }

  function updateSortIndicators() {
    document.querySelectorAll('.sortable-th').forEach(th => {
      const ind = th.querySelector('.sort-indicator');
      if (!ind) return;
      if (th.dataset.sort === state.sortBy) {
        ind.textContent = state.sortDir === 'asc' ? '▲' : '▼';
      } else {
        ind.textContent = '';
      }
    });
  }

  document.querySelectorAll('.sortable-th').forEach(th => {
    th.addEventListener('click', () => {
      const col = th.dataset.sort;
      if (!col) return;
      if (state.sortBy === col) {
        state.sortDir = state.sortDir === 'asc' ? 'desc' : 'asc';
      } else {
        state.sortBy = col;
        state.sortDir = 'asc';
      }
      renderReviewTable();
    });
  });

  function renderReviewTable() {
    el.reviewTableBody.innerHTML = '';
    updateSortIndicators();

    const query = state.searchQuery.toLowerCase().trim();
    const rollCounts = buildOtherRollsMap(state.processedSheets);
    const filtered = state.processedSheets.filter(sheet => {
      const rollStr = String(sheet.final_enrolment || '').toLowerCase();
      const rKey = String(sheet.final_enrolment || '').trim().toUpperCase();
      const nameStr = String((sheet.student_name || (state.rosterDetails[rKey] && state.rosterDetails[rKey].name) || '')).toLowerCase();
      // 1. Search Query Filter (roll or student name)
      if (query && !rollStr.includes(query) && !nameStr.includes(query)) {
        return false;
      }
      const disp = getSheetDisplayStatus(sheet, { rollCounts });
      // 2. Status Chip Filter
      if (state.activeFilter === 'VERIFIED' || state.activeFilter === 'OK') {
        return disp === 'VERIFIED';
      }
      if (state.activeFilter === 'ALRIGHT') {
        return disp === 'ALRIGHT';
      }
      if (state.activeFilter === 'CHECK') {
        return disp === 'CHECK';
      }
      if (state.activeFilter === 'RESCAN') {
        return disp === 'RESCAN';
      }
      return true; // 'ALL'
    });

    const dir = state.sortDir === 'desc' ? -1 : 1;
    filtered.sort((a, b) => {
      if (state.sortBy === 'roll') {
        return compareSheetsByEnrolment(a, b) * dir;
      }
      if (state.sortBy === 'marks') {
        const ma = parseMarkNum(a.final_total_marks);
        const mb = parseMarkNum(b.final_total_marks);
        const va = ma === null ? -Infinity : ma;
        const vb = mb === null ? -Infinity : mb;
        return (va - vb) * dir;
      }
      if (state.sortBy === 'status') {
        return (statusRank(a) - statusRank(b)) * dir;
      }
      return ((a.id || 0) - (b.id || 0)) * dir;
    });

    if (el.tableShowingCount) {
      el.tableShowingCount.textContent = `Showing ${filtered.length} of ${state.processedSheets.length} sheets`;
    }

    if (filtered.length === 0) {
      const tr = document.createElement('tr');
      tr.innerHTML = `<td colspan="8" style="text-align: center; color: var(--neutral-500); padding: 2.5rem;">No sheets match the selected filter.</td>`;
      el.reviewTableBody.appendChild(tr);
      return;
    }

    filtered.forEach(sheet => {
      const tr = createReviewTableRow(sheet, rollCounts);
      el.reviewTableBody.appendChild(tr);
    });
  }

  function createReviewTableRow(sheet, rollCounts) {
    const tr = document.createElement('tr');
    tr.style.cursor = 'pointer';
    tr.dataset.sheetId = String(sheet.id);
    const isDuplicate = sheet.review_reasons.includes('DUPLICATE_ENROLMENT');
    const dispStatus = getSheetDisplayStatus(sheet, { rollCounts });

    if (dispStatus === 'RESCAN') tr.className = 'row-rescan';
    else if (dispStatus === 'CHECK') tr.className = 'row-check';
    else tr.className = '';

    const dotCls = (dispStatus === 'RESCAN' || dispStatus === 'CHECK')
      ? 'review-dot-inspect'
      : (dispStatus === 'VERIFIED' ? 'review-dot-verified' : 'review-dot-alright');
    const dotTitle = dispStatus === 'VERIFIED'
      ? 'Verified by teacher'
      : (dispStatus === 'ALRIGHT' ? 'Alright (Auto-clean) — click to verify' : 'Needs inspection');

    let statusHtml = '';
    if (dispStatus === 'RESCAN') {
      statusHtml = '<span class="status-chip status-chip-danger"><span class="chip-dot"></span><span>Rescan</span></span>';
    } else if (dispStatus === 'CHECK') {
      statusHtml = '<span class="status-chip status-chip-warn"><span class="chip-dot"></span><span>Check</span></span>';
    } else if (dispStatus === 'VERIFIED') {
      statusHtml = '<span class="status-chip status-chip-verified"><span class="chip-dot"></span><span>Verified</span></span>';
    } else {
      statusHtml = '<span class="status-chip status-chip-alright"><span class="chip-dot"></span><span>Alright</span></span>';
    }

    const reasonSummary = summarizeSheetReasons(sheet.review_reasons, sheet.rescan_recommended, 4);
    let reasonTags = '';
    if (dispStatus === 'VERIFIED' && reasonSummary.unique.length === 0) {
      reasonTags = `<div class="reason-tags-wrap"><span class="reason-tag reason-verified">Verified</span></div>`;
    } else if (dispStatus === 'ALRIGHT' && reasonSummary.unique.length === 0) {
      reasonTags = `<div class="reason-tags-wrap"><span class="reason-tag reason-alright">Alright</span></div>`;
    } else if (reasonSummary.isCollapsed) {
      const cls = reasonSummary.summaryCat === 'rescan' ? 'reason-rescan' : (reasonSummary.summaryCat === 'check' ? 'reason-check' : 'reason-info');
      reasonTags = `<div class="reason-tags-wrap"><span class="reason-tag reason-summary ${cls}" title="${escapeHtml(reasonSummary.fullTooltip)}">${escapeHtml(reasonSummary.summaryText)}</span></div>`;
    } else if (reasonSummary.unique.length > 0) {
      reasonTags = `<div class="reason-tags-wrap">` + reasonSummary.unique.map(u => {
        const cls = u.cat === 'rescan' ? 'reason-rescan' : (u.cat === 'check' ? 'reason-check' : 'reason-info');
        return `<span class="reason-tag ${cls}">${escapeHtml(u.text)}</span>`;
      }).join('') + `</div>`;
    }

    const rollKey = String(sheet.final_enrolment || '').trim().toUpperCase();
    const studentName = (sheet.student_name || (state.rosterDetails[rollKey] && state.rosterDetails[rollKey].name) || '').trim();
    const confBadge = (sheet.enrolment && Number.isFinite(Number(sheet.enrolment.confidence)) && sheet.enrolment.confidence > 0)
      ? `<span class="text-muted" style="font-size:0.65rem;font-weight:500;">${Math.round(sheet.enrolment.confidence * 100)}% conf</span>`
      : '';
    const studentSubHtml = studentName
      ? `<div class="roster-student-sub is-clickable-name" data-name-id="${sheet.id}" title="Click to edit name (${escapeHtml(studentName)})">${escapeHtml(studentName)}</div>`
      : `<div class="inline-name-empty-row">${confBadge} <button type="button" class="inline-add-name-btn" data-addname-id="${sheet.id}" title="Add student name">+ Add name</button></div>`;

    const sumBadge = computeSheetSumBadge(sheet);
    const sumBadgeHtml = sumBadge
      ? `<span class="sum-pill ${sumBadge.cls}" title="${escapeHtml(sumBadge.title)}">${escapeHtml(sumBadge.text)}</span>`
      : '';

    const qList = Array.isArray(sheet.q_marks) ? sheet.q_marks : [];
    const qBoxesHtml = [1, 2, 3, 4, 5].map(qNum => {
      const qObj = qList.find(qm => (qm.q === qNum || qm.q_number === qNum || qm.question === qNum)) || {};
      const qFlags = Array.isArray(qObj.flags) ? qObj.flags : [];
      const qValRaw = (sheet[`q${qNum}`] !== undefined && sheet[`q${qNum}`] !== null) ? sheet[`q${qNum}`] : '';
      const qChk = sanitizeAndValidateQMark(qValRaw, 14);
      let flagCls = '';
      if (!qChk.valid || qFlags.some(f => f === 'NON_NUMERIC' || f === 'OUT_OF_RANGE' || f === 'POOR_GRID_ALIGNMENT' || f === 'TABLE_DETECTION_FAILED')) {
        flagCls = 'q-flag-err';
      } else if (qFlags.length > 0 && dispStatus !== 'VERIFIED' && dispStatus !== 'ALRIGHT') {
        flagCls = 'q-flag-warn';
      }
      return `
        <div class="qmark-chip-box ${flagCls}" title="Q${qNum}${qFlags.length ? ' (' + qFlags.join(', ') + ')' : ''}">
          <span class="qmark-chip-lbl">Q${qNum}</span>
          <input type="number" step="0.5" min="0" max="14" value="${qValRaw}" class="qmark-chip-input inline-q-input${qChk.valid ? '' : ' q-input-invalid'}" data-id="${sheet.id}" data-q="${qNum}" placeholder="—" />
        </div>
      `;
    }).join('');

    tr.innerHTML = `
      <td class="font-mono text-muted">${sheet.id}</td>
      <td class="no-print">
        <img src="${sheet.thumbUrl}" class="table-thumb" title="Click to inspect" data-id="${sheet.id}" />
      </td>
      <td class="roll-cell ${isDuplicate ? 'roll-duplicate' : ''}">
        <input type="text" value="${escapeHtml(sheet.final_enrolment)}" class="form-input form-input-slate mono uppercase inline-roll-input" data-id="${sheet.id}" style="width: 148px; padding: 4px 7px; font-size:0.84rem;" />
        ${studentSubHtml}
      </td>
      <td style="text-align: center;">
        <div class="qmarks-inline-grid">${qBoxesHtml}</div>
      </td>
      <td class="marks-cell">
        <div class="marks-cell-wrap">
          <input type="number" value="${sheet.final_total_marks}" min="0" max="100" step="0.5" class="form-input form-input-slate mono inline-marks-input" data-id="${sheet.id}" style="width: 82px; padding: 4px 6px; font-size:0.86rem;" />
          ${sumBadgeHtml}
        </div>
      </td>
      <td class="no-print">${statusHtml}</td>
      <td class="reason-cell">${reasonTags || '<span class="text-muted" style="font-size: 0.78rem;">Alright</span>'}</td>
      <td class="no-print" style="white-space: nowrap; text-align: right;">
        <div class="row-actions-group">
          ${sheet.rescan_recommended ? `<button class="btn btn-warning btn-sm btn-rescan" data-id="${sheet.id}" title="Rescan sheet">Rescan</button>` : ''}
          <button class="btn btn-indigo-soft btn-sm btn-inspect" data-id="${sheet.id}" title="${dotTitle}">
            <span class="review-dot ${dotCls}"></span>
            Inspect
          </button>
          <button type="button" class="btn btn-danger-outline btn-sm btn-row-delete" data-id="${sheet.id}" title="Delete sheet">&times;</button>
        </div>
      </td>
    `;

    bindReviewTableRowEvents(tr);
    return tr;
  }

  function bindReviewTableRowEvents(tr) {
    tr.addEventListener('click', (e) => {
      if (e.target.closest('input') || e.target.closest('button')) return;
      const id = parseInt(tr.dataset.sheetId, 10);
      const idx = state.processedSheets.findIndex(item => item.id === id);
      if (idx !== -1) openInspector(idx);
    });

    const rescanBtn = tr.querySelector('.btn-rescan');
    if (rescanBtn) {
      rescanBtn.addEventListener('click', () => {
        const id = parseInt(rescanBtn.dataset.id, 10);
        const s = state.processedSheets.find(item => item.id === id);
        if (s) triggerRescanForSheet(s);
      });
    }

    const rollInp = tr.querySelector('.inline-roll-input');
    if (rollInp) {
      rollInp.addEventListener('change', (e) => {
        const id = parseInt(e.target.dataset.id, 10);
        const s = state.processedSheets.find(item => item.id === id);
        if (s) {
          s.final_enrolment = e.target.value.trim().toUpperCase();
          s.is_confirmed = true;
          s.verified_by_user = false;
          evaluateBatchLevelQuality();
          renderReviewDashboard();
          scheduleSaveBatchToHistory(1500);
        }
      });
    }

    const marksInp = tr.querySelector('.inline-marks-input');
    if (marksInp) {
      marksInp.addEventListener('change', (e) => {
        const id = parseInt(e.target.dataset.id, 10);
        const s = state.processedSheets.find(item => item.id === id);
        if (s) {
          s.final_total_marks = e.target.value.trim();
          s.is_confirmed = true;
          s.verified_by_user = false;
          evaluateBatchLevelQuality();
          renderReviewDashboard();
          scheduleSaveBatchToHistory(1500);
        }
      });
    }

    tr.querySelectorAll('.inline-q-input').forEach(input => {
      input.addEventListener('input', (e) => {
        const chk = sanitizeAndValidateQMark(e.target.value, 14);
        e.target.classList.toggle('q-input-invalid', !chk.valid);
      });
      input.addEventListener('change', (e) => {
        const id = parseInt(e.target.dataset.id, 10);
        const qNum = e.target.dataset.q;
        const s = state.processedSheets.find(item => item.id === id);
        if (s && qNum) {
          const chk = sanitizeAndValidateQMark(e.target.value, 14);
          if (!chk.valid) {
            e.target.value = (s[`q${qNum}`] !== undefined && s[`q${qNum}`] !== null) ? s[`q${qNum}`] : '';
            e.target.classList.remove('q-input-invalid');
            showToast(chk.reason || 'Q1–Q5 marks cannot exceed 14.');
            return;
          }
          s[`q${qNum}`] = chk.str;
          s.is_confirmed = true;
          s.verified_by_user = false;
          evaluateBatchLevelQuality();
          renderReviewDashboard();
          scheduleSaveBatchToHistory(1500);
        }
      });
    });

    tr.querySelectorAll('.inline-add-name-btn, .roster-student-sub.is-clickable-name').forEach(triggerEl => {
      triggerEl.addEventListener('click', (e) => {
        e.stopPropagation();
        const id = parseInt(triggerEl.dataset.addnameId || triggerEl.dataset.nameId, 10);
        const sheet = state.processedSheets.find(item => item.id === id);
        if (!sheet) return;
        const rollKey = String(sheet.final_enrolment || '').trim().toUpperCase();
        const curName = (sheet.student_name || (state.rosterDetails[rollKey] && state.rosterDetails[rollKey].name) || '').trim();
        const hostCell = triggerEl.closest('.roll-cell');
        if (!hostCell || hostCell.querySelector('.inline-student-name-input')) return;

        const editWrap = document.createElement('div');
        editWrap.className = 'inline-name-edit-wrap';
        const inp = document.createElement('input');
        inp.type = 'text';
        inp.className = 'inline-student-name-input';
        inp.value = curName;
        inp.placeholder = 'Student name...';
        editWrap.appendChild(inp);
        triggerEl.replaceWith(editWrap);
        inp.focus();
        inp.select();

        let done = false;
        const finishEdit = (commit) => {
          if (done) return;
          done = true;
          if (commit) {
            const nextName = inp.value.trim();
            sheet.student_name = nextName;
            sheet.verified_by_user = false;
            sheet.is_confirmed = true;
            if (rollKey) syncStudentNameToState(rollKey, nextName);
            evaluateBatchLevelQuality();
            renderReviewDashboard();
            scheduleSaveBatchToHistory(1500);
            if (nextName) showToast(`Updated name for ${rollKey || 'Sheet #' + sheet.id}.`);
          } else {
            renderReviewTable();
          }
        };
        inp.addEventListener('keydown', (ke) => {
          if (ke.key === 'Enter') { ke.preventDefault(); finishEdit(true); }
          else if (ke.key === 'Escape') { ke.preventDefault(); finishEdit(false); }
        });
        inp.addEventListener('blur', () => finishEdit(true));
      });
    });

    const delBtn = tr.querySelector('.btn-row-delete');
    if (delBtn) {
      delBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const id = parseInt(delBtn.dataset.id, 10);
        const idx = state.processedSheets.findIndex(item => item.id === id);
        if (idx !== -1) deleteSheetAtIndex(idx, { reopenInspector: false });
      });
    }

    tr.querySelectorAll('.btn-inspect, .table-thumb').forEach(btn => {
      btn.addEventListener('click', () => {
        const id = parseInt(btn.dataset.id, 10);
        const idx = state.processedSheets.findIndex(item => item.id === id);
        if (idx !== -1) openInspector(idx);
      });
    });
  }

  async function deleteSheetAtIndex(idx, { reopenInspector = false } = {}) {
    const sheet = state.processedSheets[idx];
    if (!sheet) return false;
    if (!confirm(`Delete Sheet #${sheet.id} (${sheet.filename || sheet.final_enrolment || 'this sheet'}) from this batch?`)) {
      return false;
    }
    state.processedSheets.splice(idx, 1);
    evaluateBatchLevelQuality();
    renderReviewDashboard();
    if (state.processedSheets.length === 0) {
      if (state.currentBatchId) {
        try {
          await fetch(`${state.apiBaseUrl}/v2/history/${encodeURIComponent(state.currentBatchId)}`, {
            method: 'DELETE',
            headers: { 'X-API-Key': state.apiKey },
          });
        } catch (err) {}
        state.currentBatchId = null;
        loadRecentBatches();
      }
      showToast(`Deleted Sheet #${sheet.id}; empty batch removed from history.`);
      if (el.inspectorModal) el.inspectorModal.style.display = 'none';
    } else {
      await saveCurrentBatchToHistory();
      showToast(`Deleted Sheet #${sheet.id} from batch.`);
      if (reopenInspector && el.inspectorModal) {
        const nextIdx = Math.min(idx, state.processedSheets.length - 1);
        openInspector(nextIdx);
      }
    }
    return true;
  }

  function triggerRescanForSheet(sheet) {
    const fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.accept = 'image/png,image/jpeg,image/webp';
    fileInput.onchange = async (e) => {
      const file = e.target.files[0];
      if (!file) return;
      sheet.file = file;
      sheet.filename = file.name;
      if (sheet.thumbUrl && typeof sheet.thumbUrl === 'string' && sheet.thumbUrl.startsWith('blob:')) {
        try { URL.revokeObjectURL(sheet.thumbUrl); } catch (err) {}
      }
      sheet.thumbUrl = URL.createObjectURL(file);
      sheet.status = 'READING';
      showToast(`Rescanning Sheet #${sheet.id} (${file.name})...`);
      renderReviewDashboard();

      const ok = await processSingleSheetItem(sheet, true);
      showToast(ok ? `Rescan complete for Sheet #${sheet.id}` : `Rescan failed: ${sheet.error}`);
      evaluateBatchLevelQuality();
      renderReviewDashboard();
      await saveCurrentBatchToHistory();
    };
    fileInput.click();
  }

  // Filter Chips and Metric Cards Click Handlers
  document.querySelectorAll('.metric-card, .chip-btn[data-filter]').forEach(button => {
    button.addEventListener('click', () => {
      const filter = button.dataset.filter;
      state.activeFilter = filter;

      document.querySelectorAll('.metric-card').forEach(b => b.classList.toggle('active', b.dataset.filter === filter));
      document.querySelectorAll('.chip-btn[data-filter]').forEach(b => b.classList.toggle('active', b.dataset.filter === filter));

      renderReviewTable();
    });
  });

  el.inputSearchRoll.addEventListener('input', (e) => {
    state.searchQuery = e.target.value;
    renderReviewTable();
  });

  // Missing roster toggle
  el.missingRosterToggle.addEventListener('click', () => {
    const isVisible = el.missingRosterBody.style.display !== 'none';
    el.missingRosterBody.style.display = isVisible ? 'none' : 'block';
  });

  // ============================================================================
  // Sheet Inspector Modal (View 4) + Zoom/Pan + Overlays + Suggestions + Hotkeys
  // ============================================================================
  function isSheetFlagged(s) {
    return Boolean(s && (s.rescan_recommended || (s.needs_review && !s.is_confirmed)));
  }

  function findNextFlaggedIndex(afterIdx) {
    const len = state.processedSheets.length;
    if (len === 0) return -1;
    for (let offset = 1; offset < len; offset++) {
      const idx = (afterIdx + offset) % len;
      if (isSheetFlagged(state.processedSheets[idx])) return idx;
    }
    return -1;
  }

  function countFlaggedExcluding(excludeIdx) {
    return state.processedSheets.reduce((cnt, s, idx) => {
      return (idx !== excludeIdx && isSheetFlagged(s)) ? cnt + 1 : cnt;
    }, 0);
  }

  function renderEnrolmentCharConfidence(rawText, finalVal, charConfs) {
    const txt = String(rawText || finalVal || '--');
    if (!el.rawEnrolmentText) return;
    if (!Array.isArray(charConfs) || charConfs.length === 0) {
      el.rawEnrolmentText.textContent = txt;
      return;
    }
    const chars = Array.from(txt);
    el.rawEnrolmentText.innerHTML = chars.map((ch, i) => {
      const c = i < charConfs.length ? Number(charConfs[i]) : null;
      if (c === null || !Number.isFinite(c)) return escapeHtml(ch);
      const pct = Math.round(c * 100);
      if (c < 0.75) {
        return `<span class="digit-conf-char digit-conf-low" title="Char '${escapeHtml(ch)}': ${pct}% conf">${escapeHtml(ch)}</span>`;
      }
      if (c < 0.88) {
        return `<span class="digit-conf-char digit-conf-med" title="Char '${escapeHtml(ch)}': ${pct}% conf">${escapeHtml(ch)}</span>`;
      }
      return `<span class="digit-conf-char" title="${pct}%">${escapeHtml(ch)}</span>`;
    }).join('');
  }

  function renderInspectorOverlays(sheet) {
    if (!el.overlayBoxes) return;
    el.overlayBoxes.innerHTML = '';
    const boxes = (sheet && sheet.field_boxes) ? sheet.field_boxes : null;
    if (!boxes || typeof boxes !== 'object') return;

    const qList = Array.isArray(sheet.q_marks) ? sheet.q_marks : [];
    const flaggedSet = new Set();
    if (sheet.enrolment && sheet.enrolment.needs_review) flaggedSet.add('enrolment');
    if (sheet.total_marks && Array.isArray(sheet.total_marks.flags) && sheet.total_marks.flags.includes('needs_review')) {
      flaggedSet.add('total_marks');
    }
    qList.forEach((qm, idx) => {
      const num = qm.q || (idx + 1);
      if (Array.isArray(qm.flags) && qm.flags.length > 0) flaggedSet.add(`q${num}`);
    });

    Object.entries(boxes).forEach(([fieldKey, norm]) => {
      if (!Array.isArray(norm) || norm.length !== 4) return;
      const [x1, y1, x2, y2] = norm;
      const div = document.createElement('div');
      div.className = 'field-overlay-box';
      if (flaggedSet.has(fieldKey)) div.classList.add('is-flagged');
      if (state.activeOverlayField === fieldKey) div.classList.add('is-active');
      div.dataset.field = fieldKey;
      div.style.left = `${(x1 * 100).toFixed(2)}%`;
      div.style.top = `${(y1 * 100).toFixed(2)}%`;
      div.style.width = `${Math.max(1, (x2 - x1) * 100).toFixed(2)}%`;
      div.style.height = `${Math.max(1, (y2 - y1) * 100).toFixed(2)}%`;
      el.overlayBoxes.appendChild(div);
    });
  }

  function focusOverlayField(fieldKey, scrollIfZoomed = true) {
    state.activeOverlayField = fieldKey;
    if (!el.overlayBoxes) return;
    let activeBoxEl = null;
    el.overlayBoxes.querySelectorAll('.field-overlay-box').forEach(box => {
      const isMatch = box.dataset.field === fieldKey;
      box.classList.toggle('is-active', isMatch);
      if (isMatch) activeBoxEl = box;
    });
    if (scrollIfZoomed && activeBoxEl && state.inspectorZoom > 1.0 && el.imageWrapper) {
      const wrap = el.imageWrapper;
      const targetLeft = activeBoxEl.offsetLeft - (wrap.clientWidth / 2) + (activeBoxEl.offsetWidth / 2);
      const targetTop = activeBoxEl.offsetTop - (wrap.clientHeight / 2) + (activeBoxEl.offsetHeight / 2);
      wrap.scrollTo({
        left: Math.max(0, targetLeft),
        top: Math.max(0, targetTop),
        behavior: 'smooth',
      });
    }
  }

  function setInspectorZoom(newZoom, focalClient = null) {
    const prevZoom = state.inspectorZoom || 1.0;
    const z = Math.min(4.0, Math.max(0.5, Math.round(newZoom * 100) / 100));
    state.inspectorZoom = z;
    if (el.zoomLevelLabel) el.zoomLevelLabel.textContent = `${Math.round(z * 100)}%`;
    if (!el.inspectorImg || !el.imageWrapper) return;

    const wrap = el.imageWrapper;
    let relX = 0.5;
    let relY = 0.5;
    let pointerOffsetX = wrap.clientWidth / 2;
    let pointerOffsetY = wrap.clientHeight / 2;
    if (focalClient && wrap.scrollWidth > 0 && wrap.scrollHeight > 0) {
      const rect = wrap.getBoundingClientRect();
      pointerOffsetX = Math.max(0, Math.min(wrap.clientWidth, focalClient.x - rect.left));
      pointerOffsetY = Math.max(0, Math.min(wrap.clientHeight, focalClient.y - rect.top));
      const contentX = wrap.scrollLeft + pointerOffsetX;
      const contentY = wrap.scrollTop + pointerOffsetY;
      relX = contentX / Math.max(1, wrap.scrollWidth);
      relY = contentY / Math.max(1, wrap.scrollHeight);
    }

    if (Math.abs(z - 1.0) < 0.01) {
      el.imageWrapper.classList.remove('is-zoomed');
      el.inspectorImg.style.width = '';
      el.inspectorImg.style.maxWidth = '';
      el.inspectorImg.style.maxHeight = '';
      wrap.scrollTop = 0;
      wrap.scrollLeft = 0;
    } else {
      el.imageWrapper.classList.toggle('is-zoomed', z > 1.0);
      const baseW = state.inspectorBaseW > 40 ? state.inspectorBaseW : 380;
      el.inspectorImg.style.maxWidth = 'none';
      el.inspectorImg.style.maxHeight = 'none';
      el.inspectorImg.style.width = `${Math.round(baseW * z)}px`;
      if (focalClient && prevZoom !== z) {
        wrap.scrollLeft = Math.max(0, (relX * wrap.scrollWidth) - pointerOffsetX);
        wrap.scrollTop = Math.max(0, (relY * wrap.scrollHeight) - pointerOffsetY);
      }
    }
  }

  if (el.inspectorImg) {
    el.inspectorImg.addEventListener('load', () => {
      if (Math.abs(state.inspectorZoom - 1.0) < 0.01) {
        state.inspectorBaseW = el.inspectorImg.clientWidth || 380;
      }
    });
  }

  if (el.btnZoomIn) el.btnZoomIn.addEventListener('click', () => setInspectorZoom(state.inspectorZoom + 0.25));
  if (el.btnZoomOut) el.btnZoomOut.addEventListener('click', () => setInspectorZoom(state.inspectorZoom - 0.25));
  if (el.btnZoomReset) el.btnZoomReset.addEventListener('click', () => setInspectorZoom(1.0));

  // Highlight region box & scroll when focusing Inspector inputs
  const overlayFieldInputMap = [
    [el.editEnrolment, 'enrolment'],
    [el.editTotalMarks, 'total_marks'],
    [el.editQ1, 'q1'],
    [el.editQ2, 'q2'],
    [el.editQ3, 'q3'],
    [el.editQ4, 'q4'],
    [el.editQ5, 'q5'],
  ];
  overlayFieldInputMap.forEach(([inp, fieldKey]) => {
    if (inp) {
      inp.addEventListener('focus', () => focusOverlayField(fieldKey, true));
    }
  });

  if (el.imageWrapper) {
    let zoomRafPending = false;
    let targetPinchZoom = 1.0;
    let lastFocalClient = null;

    el.imageWrapper.addEventListener('wheel', (e) => {
      // Only intercept pinch-to-zoom (ctrlKey/metaKey); let regular 2-finger pan scroll natively at 60fps
      if (!(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      const base = zoomRafPending ? targetPinchZoom : state.inspectorZoom;
      targetPinchZoom = Math.min(4.0, Math.max(0.5, base * Math.exp(-e.deltaY * 0.008)));
      lastFocalClient = { x: e.clientX, y: e.clientY };
      if (!zoomRafPending) {
        zoomRafPending = true;
        requestAnimationFrame(() => {
          zoomRafPending = false;
          setInspectorZoom(targetPinchZoom, lastFocalClient);
        });
      }
    }, { passive: false });

    let isPanning = false;
    let panStartX = 0;
    let panStartY = 0;
    let scrollStartX = 0;
    let scrollStartY = 0;

    el.imageWrapper.addEventListener('mousedown', (e) => {
      if (state.inspectorZoom <= 1.0) return;
      isPanning = true;
      panStartX = e.clientX;
      panStartY = e.clientY;
      scrollStartX = el.imageWrapper.scrollLeft;
      scrollStartY = el.imageWrapper.scrollTop;
      el.imageWrapper.classList.add('is-dragging');
    });

    window.addEventListener('mousemove', (e) => {
      if (!isPanning || !el.imageWrapper) return;
      el.imageWrapper.scrollLeft = scrollStartX - (e.clientX - panStartX);
      el.imageWrapper.scrollTop = scrollStartY - (e.clientY - panStartY);
    });

    window.addEventListener('mouseup', () => {
      if (!isPanning) return;
      isPanning = false;
      if (el.imageWrapper) el.imageWrapper.classList.remove('is-dragging');
    });
  }

  let activeInspectorFocusedQ = 1;
  let lastRangeToastAt = 0;

  function computeCandidateValuesForQ(qObj, qNum, qNums, totNum, maxLimit = 14) {
    const curVal = qNums[qNum - 1];
    const cands = [];
    const addCand = (v) => {
      const n = Number(v);
      if (!Number.isFinite(n) || n < 0 || n > maxLimit) return;
      const rounded = Math.round(n * 2) / 2;
      if (Math.abs(n - rounded) > 0.02) return;
      if (curVal !== null && Math.abs(rounded - curVal) < 0.01) return;
      if (!cands.includes(rounded)) cands.push(rounded);
    };

    if (qObj) {
      if (Array.isArray(qObj.suggestions)) qObj.suggestions.forEach(addCand);
      if (qObj.suggestion !== undefined && qObj.suggestion !== null) addCand(qObj.suggestion);
      const rawDigits = String(qObj.raw_text || '').replace(/[^0-9]/g, '');
      if (rawDigits.length === 3 && rawDigits.endsWith('1')) {
        addCand(Number(rawDigits.slice(0, 2)));
        addCand(Number(rawDigits.slice(0, 2)) + 0.5);
      } else if (rawDigits.length === 2) {
        const d1 = Number(rawDigits[0]);
        const d2 = Number(rawDigits[1]);
        if (d2 === 2 || d2 === 5) addCand(d1 + 0.5);
      }
    }

    if (totNum !== null) {
      let otherSum = 0;
      let otherMissing = 0;
      for (let i = 0; i < 5; i++) {
        if (i === qNum - 1) continue;
        if (qNums[i] === null) otherMissing++;
        else otherSum += qNums[i];
      }
      if (otherMissing === 0) {
        const exactNeed = totNum - otherSum;
        addCand(exactNeed);
        addCand(exactNeed - 0.5);
      }
    }

    return cands.slice(0, 3);
  }

  function openInspector(index) {
    if (index < 0 || index >= state.processedSheets.length) return;
    state.currentInspectIndex = index;
    state.activeOverlayField = null;
    activeInspectorFocusedQ = 1;
    const sheet = state.processedSheets[index];

    el.inspectorTitle.textContent = `Sheet #${sheet.id} Details`;
    el.inspectorFilename.textContent = sheet.filename;
    setInspectorZoom(1.0);
    el.inspectorImg.src = sheet.thumbUrl || '';
    renderInspectorOverlays(sheet);

    el.editEnrolment.value = sheet.final_enrolment;
    const initRollKey = String(sheet.final_enrolment || '').trim().toUpperCase();
    if (el.editStudentName) {
      el.editStudentName.value = (sheet.student_name || (state.rosterDetails[initRollKey] && state.rosterDetails[initRollKey].name) || '').trim();
    }
    el.editTotalMarks.value = sheet.final_total_marks;

    renderEnrolmentCharConfidence(
      sheet.enrolment ? sheet.enrolment.raw_text : '',
      sheet.final_enrolment,
      sheet.enrolment ? sheet.enrolment.char_confidences : null
    );
    el.confEnrolment.textContent = sheet.enrolment && sheet.enrolment.confidence !== undefined
      ? `${Math.round(sheet.enrolment.confidence * 100)}%`
      : '--%';
    el.rawMarksText.textContent = sheet.total_marks ? (sheet.total_marks.raw_text || '--') : '--';

    const qList = Array.isArray(sheet.q_marks) ? sheet.q_marks : [];
    const getQObj = (num) => qList.find(qm => (qm.q === num || qm.q_number === num || qm.question === num)) || null;
    const getRawQ = (num) => {
      const match = getQObj(num);
      return match ? (match.raw_text || (match.value !== undefined ? String(match.value) : '--')) : '--';
    };

    if (el.editQ1) el.editQ1.value = (sheet.q1 !== undefined && sheet.q1 !== null) ? sheet.q1 : '';
    if (el.editQ2) el.editQ2.value = (sheet.q2 !== undefined && sheet.q2 !== null) ? sheet.q2 : '';
    if (el.editQ3) el.editQ3.value = (sheet.q3 !== undefined && sheet.q3 !== null) ? sheet.q3 : '';
    if (el.editQ4) el.editQ4.value = (sheet.q4 !== undefined && sheet.q4 !== null) ? sheet.q4 : '';
    if (el.editQ5) el.editQ5.value = (sheet.q5 !== undefined && sheet.q5 !== null) ? sheet.q5 : '';

    if (el.rawQ1Text) el.rawQ1Text.textContent = getRawQ(1);
    if (el.rawQ2Text) el.rawQ2Text.textContent = getRawQ(2);
    if (el.rawQ3Text) el.rawQ3Text.textContent = getRawQ(3);
    if (el.rawQ4Text) el.rawQ4Text.textContent = getRawQ(4);
    if (el.rawQ5Text) el.rawQ5Text.textContent = getRawQ(5);

    const remainingFlagged = countFlaggedExcluding(index);

    const updateInspectorLiveState = (announceRangeErr = false) => {
      const qChecks = [1, 2, 3, 4, 5].map(n => {
        const inp = el[`editQ${n}`];
        const chk = sanitizeAndValidateQMark(inp ? inp.value : '', 14);
        if (inp) inp.classList.toggle('q-input-invalid', !chk.valid);
        return chk;
      });
      const invalidQ = qChecks.find(c => !c.valid);
      if (invalidQ && announceRangeErr && Date.now() - lastRangeToastAt > 1500) {
        lastRangeToastAt = Date.now();
        showToast(invalidQ.reason || 'Q1–Q5 marks cannot exceed 14');
      }

      const qNums = qChecks.map(c => (c.valid ? c.num : null));
      const hasAnyQ = qNums.some(v => v !== null);
      const allQValidPresent = qChecks.every(c => c.valid && c.num !== null);
      const sum = qNums.reduce((a, b) => a + (b || 0), 0);
      const sumLabel = sum.toFixed(1).replace(/\.0$/, '');
      const totRaw = el.editTotalMarks ? el.editTotalMarks.value.trim() : '';
      const tot = totRaw === '' ? NaN : parseFloat(totRaw);
      const totValid = Number.isFinite(tot);
      const roundedSum = Math.floor(sum + 0.5);
      const totIsInt = totValid && Math.abs(tot - Math.round(tot)) < 0.01;

      let sumAgrees = false;
      let sumIsGrace = false;
      let sumIsMismatch = false;
      if (el.inspectorSumStatusBadge) {
        if (!hasAnyQ || !totValid) {
          el.inspectorSumStatusBadge.textContent = hasAnyQ ? `Sum ${sumLabel} • UNAVAILABLE` : 'Sum -- • UNAVAILABLE';
          el.inspectorSumStatusBadge.className = 'sum-header-badge sum-unavailable font-mono';
        } else if (Math.abs(sum - tot) < 0.01) {
          el.inspectorSumStatusBadge.textContent = `Sum ${sumLabel} • AGREE`;
          el.inspectorSumStatusBadge.className = 'sum-header-badge sum-agree font-mono';
          sumAgrees = true;
        } else if (Math.abs(roundedSum - tot) < 0.01) {
          el.inspectorSumStatusBadge.textContent = `Sum ${sumLabel} • AGREE (Rounded .5)`;
          el.inspectorSumStatusBadge.className = 'sum-header-badge sum-agree font-mono';
          sumAgrees = true;
        } else if (totIsInt && (Math.abs((tot - roundedSum) - 1) < 0.01 || Math.abs((tot - roundedSum) - 2) < 0.01)) {
          el.inspectorSumStatusBadge.textContent = `Sum ${sumLabel} • +${Math.round(tot - roundedSum)} Grace`;
          el.inspectorSumStatusBadge.className = 'sum-header-badge sum-grace font-mono';
          sumIsGrace = true;
        } else {
          el.inspectorSumStatusBadge.textContent = `Sum ${sumLabel} • MISMATCH (Diff ${Math.abs(sum - tot).toFixed(1)})`;
          el.inspectorSumStatusBadge.className = 'sum-header-badge sum-mismatch font-mono';
          sumIsMismatch = true;
        }
      }

      // Live duplicate, format & completeness checks for non-clickable nobtnStatus (OK vs Not OK)
      const liveRoll = (el.editEnrolment ? el.editEnrolment.value : '').trim().toUpperCase();
      const liveName = el.editStudentName ? el.editStudentName.value.trim() : (sheet.student_name || '');
      const otherRolls = state.processedSheets
        .filter(other => other.id !== sheet.id)
        .map(other => (other.final_enrolment || '').trim().toUpperCase())
        .filter(Boolean);
      const hasDupRoll = Boolean(liveRoll && liveRoll !== 'UNKNOWN' && liveRoll !== 'NONE' && otherRolls.includes(liveRoll));
      if (el.editEnrolment) el.editEnrolment.classList.toggle('roll-duplicate', hasDupRoll);

      const sheetSubj = sheet.subject_code ? (sheet.subject_code.matched_code || sheet.subject_code.value || '') : '';
      const health = evaluateInspectorSheetHealth({
        roll: liveRoll,
        studentName: liveName,
        qRawValues: [1, 2, 3, 4, 5].map(n => (el[`editQ${n}`] ? el[`editQ${n}`].value : '')),
        totalRaw: totRaw,
        otherRolls,
        rosterList: state.rosterList,
        declaredSubjectCode: state.subjectCodeDeclared,
        sheetSubjectCode: sheetSubj,
        rescanRecommended: Boolean(sheet.rescan_recommended),
        isConfirmed: Boolean(sheet.is_confirmed),
        maxPerQ: 14,
      });

      if (el.nobtnStatus) {
        if (health.isOk) {
          el.nobtnStatus.className = 'status-display-box status-display-ok';
          el.nobtnStatus.textContent = 'OK';
          el.nobtnStatus.title = 'All fields validated cleanly';
        } else {
          el.nobtnStatus.className = 'status-display-box status-display-danger';
          el.nobtnStatus.textContent = 'Not OK';
          el.nobtnStatus.title = health.reasons.join(' | ');
        }
      }
      if (el.inspectorStatusHint) {
        if (health.isOk) {
          el.inspectorStatusHint.style.display = 'none';
          el.inspectorStatusHint.textContent = '';
        } else {
          el.inspectorStatusHint.style.display = 'block';
          el.inspectorStatusHint.textContent = health.reasons.join(' • ');
        }
      }

      // Suppress suggestions completely when everything is valid and sum agrees
      const allValidAndAgree = Boolean(!invalidQ && allQValidPresent && totValid && sumAgrees);

      if (el.totalMarksSuggestion) {
        el.totalMarksSuggestion.innerHTML = '';
        const tmSug = sheet.total_marks && sheet.total_marks.suggestion;
        const tmNum = tmSug !== undefined && tmSug !== null && tmSug !== '' ? Number(tmSug) : NaN;
        const showTotalSug = !allValidAndAgree && !sumAgrees && Number.isFinite(tmNum) && (!totValid || Math.abs(tmNum - tot) > 0.01);
        if (showTotalSug) {
          el.totalMarksSuggestion.style.display = 'flex';
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'suggestion-chip';
          btn.textContent = `Suggested from Q1–Q5: Use ${tmSug}`;
          btn.addEventListener('click', () => {
            if (el.editTotalMarks) {
              el.editTotalMarks.value = tmSug;
              el.editTotalMarks.focus();
              updateInspectorLiveState(false);
            }
          });
          el.totalMarksSuggestion.appendChild(btn);
        } else {
          el.totalMarksSuggestion.style.display = 'none';
        }
      }

      // Adaptive Q1..Q5 column vs tray suggestions
      for (let qn = 1; qn <= 5; qn++) {
        const box = el[`sugQ${qn}`];
        if (box) {
          box.innerHTML = '';
          box.style.display = 'none';
        }
      }
      if (el.qMarksSuggestions) {
        el.qMarksSuggestions.innerHTML = '';
        el.qMarksSuggestions.style.display = 'none';
      }

      if (!allValidAndAgree && !sumIsGrace) {
        const colCands = {};
        const affectedCols = [];
        for (let qn = 1; qn <= 5; qn++) {
          const list = computeCandidateValuesForQ(getQObj(qn), qn, qNums, totValid ? tot : null, 14);
          if (list.length > 0) {
            colCands[qn] = list;
            affectedCols.push(qn);
          }
        }

        const applySuggestedQ = (qn, val) => {
          const inp = el[`editQ${qn}`];
          if (inp) {
            inp.value = val;
            activeInspectorFocusedQ = qn;
            inp.focus();
            updateInspectorLiveState(false);
          }
        };

        if (affectedCols.length >= 1 && affectedCols.length <= 2) {
          // Case A: 1-2 columns -> clean compact pills right inside that exact Q column
          affectedCols.forEach(qn => {
            const colEl = el[`sugQ${qn}`];
            if (!colEl) return;
            colEl.style.display = 'flex';
            colCands[qn].slice(0, 2).forEach(cand => {
              const btn = document.createElement('button');
              btn.type = 'button';
              btn.className = 'qmark-col-chip';
              btn.textContent = String(cand);
              btn.title = `Apply Q${qn} = ${cand}`;
              btn.addEventListener('click', () => applySuggestedQ(qn, cand));
              colEl.appendChild(btn);
            });
          });
        } else if (affectedCols.length >= 3) {
          // Case B: 3-5 columns -> indicator dots on each affected column + focus-linked bottom tray
          const trayQ = affectedCols.includes(activeInspectorFocusedQ) ? activeInspectorFocusedQ : affectedCols[0];
          affectedCols.forEach(qn => {
            const colEl = el[`sugQ${qn}`];
            if (!colEl) return;
            colEl.style.display = 'flex';
            const ind = document.createElement('button');
            ind.type = 'button';
            ind.className = 'qmark-dot-ind';
            ind.textContent = `${colCands[qn].length} tip${colCands[qn].length > 1 ? 's' : ''}`;
            ind.title = `Show suggestions for Q${qn}`;
            ind.addEventListener('click', () => {
              activeInspectorFocusedQ = qn;
              if (el[`editQ${qn}`]) el[`editQ${qn}`].focus();
              updateInspectorLiveState(false);
            });
            colEl.appendChild(ind);
          });
          if (el.qMarksSuggestions && colCands[trayQ]) {
            el.qMarksSuggestions.style.display = 'flex';
            colCands[trayQ].forEach(cand => {
              const btn = document.createElement('button');
              btn.type = 'button';
              btn.className = 'suggestion-chip';
              btn.textContent = `Q${trayQ}: ${cand}`;
              btn.addEventListener('click', () => applySuggestedQ(trayQ, cand));
              el.qMarksSuggestions.appendChild(btn);
            });
          }
        }
      }
    };

    updateInspectorLiveState(false);

    [el.editEnrolment, el.editStudentName, el.editTotalMarks].forEach(inp => {
      if (inp) inp.oninput = () => updateInspectorLiveState(false);
    });
    [1, 2, 3, 4, 5].forEach(qn => {
      const inp = el[`editQ${qn}`];
      if (inp) {
        inp.onfocus = () => {
          activeInspectorFocusedQ = qn;
          focusOverlayField(`q${qn}`, true);
          updateInspectorLiveState(false);
        };
        inp.oninput = () => updateInspectorLiveState(true);
      }
    });

    // Reasons list (Verified by teacher vs Alright vs active reasons)
    el.inspectorReasonsList.innerHTML = '';
    const inspectorReasons = summarizeSheetReasons(sheet.review_reasons, sheet.rescan_recommended, 4);
    const dispStatus = getSheetDisplayStatus(sheet);
    if (dispStatus === 'VERIFIED' && inspectorReasons.unique.length === 0) {
      const div = document.createElement('div');
      div.className = 'reason-tag reason-verified';
      div.style.padding = '6px 10px';
      div.textContent = 'Verified by teacher';
      el.inspectorReasonsList.appendChild(div);
    } else if (inspectorReasons.unique.length > 0) {
      inspectorReasons.unique.forEach(item => {
        const div = document.createElement('div');
        const cls = item.cat === 'rescan' ? 'reason-rescan' : (item.cat === 'check' ? 'reason-check' : 'reason-info');
        div.className = `reason-tag ${cls}`;
        div.style.padding = '6px 10px';
        div.textContent = item.text;
        el.inspectorReasonsList.appendChild(div);
      });
    } else {
      const div = document.createElement('div');
      div.className = 'reason-tag reason-alright';
      div.style.padding = '6px 10px';
      div.textContent = 'All fields look alright — click Save & Next to mark Verified';
      el.inspectorReasonsList.appendChild(div);
    }

    el.sheetNavIndex.textContent = `${index + 1} / ${state.processedSheets.length}`;
    el.btnPrevSheet.disabled = index === 0;
    el.btnNextSheet.disabled = index === state.processedSheets.length - 1;

    el.inspectorModal.style.display = 'flex';
  }

  function closeInspectorModal() {
    if (el.inspectorModal) el.inspectorModal.style.display = 'none';
    evaluateBatchLevelQuality();
    renderReviewDashboard();
    flushPendingBatchHistorySave({ refreshRecent: false });
  }

  function commitInspectorChanges({ deferHeavyRefresh = false } = {}) {
    const sheet = state.processedSheets[state.currentInspectIndex];
    if (!sheet) return false;
    for (let n = 1; n <= 5; n++) {
      const inp = el[`editQ${n}`];
      const chk = sanitizeAndValidateQMark(inp ? inp.value : '', 14);
      if (!chk.valid) {
        if (inp) {
          inp.classList.add('q-input-invalid');
          inp.focus();
        }
        showToast(chk.reason || `Fix Q${n} marks (0–14) before saving.`);
        return false;
      }
    }

    sheet.final_enrolment = el.editEnrolment.value.trim().toUpperCase();
    const editedName = el.editStudentName ? el.editStudentName.value.trim() : (sheet.student_name || '');
    sheet.student_name = editedName;
    if (sheet.final_enrolment && editedName) {
      syncStudentNameToState(sheet.final_enrolment, editedName);
    }
    sheet.final_total_marks = el.editTotalMarks.value.trim();
    if (el.editQ1) sheet.q1 = el.editQ1.value.trim();
    if (el.editQ2) sheet.q2 = el.editQ2.value.trim();
    if (el.editQ3) sheet.q3 = el.editQ3.value.trim();
    if (el.editQ4) sheet.q4 = el.editQ4.value.trim();
    if (el.editQ5) sheet.q5 = el.editQ5.value.trim();
    sheet.is_confirmed = true;
    sheet.verified_by_user = true;
    sheet.needs_review = false;
    sheet.rescan_recommended = false;

    const savedId = sheet.id;
    const prevSignatures = deferHeavyRefresh
      ? new Map(state.processedSheets.map(s => [
          s.id,
          `${Boolean(s.needs_review)}:${Array.isArray(s.review_reasons) ? s.review_reasons.join('|') : ''}`,
        ]))
      : null;

    evaluateBatchLevelQuality();
    scheduleSaveBatchToHistory(1500);

    if (deferHeavyRefresh) {
      const changedIds = [savedId];
      if (prevSignatures) {
        state.processedSheets.forEach(s => {
          if (s.id === savedId) return;
          const sig = `${Boolean(s.needs_review)}:${Array.isArray(s.review_reasons) ? s.review_reasons.join('|') : ''}`;
          if (prevSignatures.get(s.id) !== sig) changedIds.push(s.id);
        });
      }
      const applyDomPatch = () => {
        if (changedIds.length > 10) {
          renderReviewDashboard();
        } else {
          patchReviewRowsByIds(changedIds);
        }
      };
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(applyDomPatch);
      } else {
        applyDomPatch();
      }
    } else {
      renderReviewDashboard();
    }
    showToast(`Sheet #${sheet.id} verified and saved.`);
    return true;
  }

  function saveAndAdvanceFlagged() {
    const curIdx = state.currentInspectIndex;
    const curSheet = state.processedSheets[curIdx];
    const nextFlagged = findNextFlaggedIndex(curIdx);
    if (!commitInspectorChanges({ deferHeavyRefresh: true })) return;
    const targetNext = nextFlagged !== -1 && nextFlagged !== curIdx && state.processedSheets[nextFlagged] && state.processedSheets[nextFlagged] !== curSheet
      ? nextFlagged
      : -1;
    if (targetNext !== -1) {
      openInspector(targetNext);
    } else {
      closeInspectorModal();
    }
  }

  el.btnSaveInspector.addEventListener('click', () => {
    const nextIdx = state.currentInspectIndex + 1;
    if (!commitInspectorChanges({ deferHeavyRefresh: true })) return;
    if (nextIdx < state.processedSheets.length) {
      openInspector(nextIdx);
    } else {
      closeInspectorModal();
    }
  });

  if (el.btnDeleteSheetInspector) {
    el.btnDeleteSheetInspector.addEventListener('click', async () => {
      await deleteSheetAtIndex(state.currentInspectIndex, { reopenInspector: true });
    });
  }

  el.btnPrevSheet.addEventListener('click', () => {
    if (state.currentInspectIndex > 0) {
      openInspector(state.currentInspectIndex - 1);
    }
  });

  el.btnNextSheet.addEventListener('click', () => {
    if (state.currentInspectIndex < state.processedSheets.length - 1) {
      openInspector(state.currentInspectIndex + 1);
    }
  });

  el.btnCloseInspector.addEventListener('click', () => {
    closeInspectorModal();
  });

  // ============================================================================
  // Export Actions: CSV & Batch PDF
  // ============================================================================

  // Pending export action type ('CSV' | 'PDF')
  let pendingExportAction = null;

  function countUnreviewedSheets() {
    const rollCounts = buildOtherRollsMap(state.processedSheets);
    return state.processedSheets.filter(s => {
      const disp = getSheetDisplayStatus(s, { rollCounts });
      return disp === 'CHECK' || disp === 'RESCAN';
    }).length;
  }

  async function checkReviewBeforeExport(actionType, callback) {
    await flushPendingBatchHistorySave({ refreshRecent: false });
    const unreviewed = countUnreviewedSheets();
    if (unreviewed > 0) {
      pendingExportAction = callback;
      el.exportConfirmMessage.textContent = `${unreviewed} sheets still need checking. Export anyway?`;
      el.exportConfirmModal.style.display = 'flex';
    } else {
      callback();
    }
  }

  el.btnReviewFirst.addEventListener('click', () => {
    el.exportConfirmModal.style.display = 'none';
    pendingExportAction = null;
    // Switch filter to 'CHECK' or 'RESCAN' to assist teacher
    const checkBtn = document.querySelector('.chip-btn[data-filter="CHECK"]');
    if (checkBtn) checkBtn.click();
  });

  el.btnExportAnyway.addEventListener('click', () => {
    el.exportConfirmModal.style.display = 'none';
    if (pendingExportAction) {
      const act = pendingExportAction;
      pendingExportAction = null;
      act();
    }
  });

  el.btnCloseExportConfirm.addEventListener('click', () => {
    el.exportConfirmModal.style.display = 'none';
    pendingExportAction = null;
  });

  function triggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(url);
  }

  function closeExportDropdown() {
    if (el.exportDropdownMenu) el.exportDropdownMenu.style.display = 'none';
    if (el.btnExportDropdownToggle) el.btnExportDropdownToggle.setAttribute('aria-expanded', 'false');
  }

  if (el.btnExportDropdownToggle && el.exportDropdownMenu) {
    el.btnExportDropdownToggle.addEventListener('click', (e) => {
      e.stopPropagation();
      const isOpen = el.exportDropdownMenu.style.display !== 'none';
      el.exportDropdownMenu.style.display = isOpen ? 'none' : 'block';
      el.btnExportDropdownToggle.setAttribute('aria-expanded', String(!isOpen));
    });
    document.addEventListener('click', (e) => {
      if (el.exportDropdownWrap && !el.exportDropdownWrap.contains(e.target)) {
        closeExportDropdown();
      }
    });
    window.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeExportDropdown();
    });
  }

  function syncCoConfigFromInputs() {
    if (el.inputCoMaxMarks) state.coConfig.maxMarks = parseFloat(el.inputCoMaxMarks.value) || 14;
    if (el.inputCoL3Pct) state.coConfig.l3Pct = parseFloat(el.inputCoL3Pct.value) || 65;
    if (el.inputCoL2Pct) state.coConfig.l2Pct = parseFloat(el.inputCoL2Pct.value) || 50;
    state.coConfig = normalizeCoConfig(state.coConfig);
    persistCoConfig(state.coConfig);
  }

  function performExportCsv() {
    if (state.processedSheets.length === 0) { showToast('No records to export.'); return; }
    const subject = (state.subjectCodeDeclared || 'SUBJECT').replace(/[^a-zA-Z0-9_-]/g, '_');
    const csvContent = '\uFEFF' + buildResultsCSV(state.processedSheets, state.subjectCodeDeclared, state.rosterDetails);
    const dateStr = new Date().toISOString().slice(0, 10);
    triggerBlobDownload(new Blob([csvContent], { type: 'text/csv;charset=utf-8;' }), `${subject}_${dateStr}.csv`);
    showToast(`Exported ${state.processedSheets.length} records to Marks CSV.`);
  }

  function performExportMarksXlsx() {
    if (state.processedSheets.length === 0) { showToast('No records to export.'); return; }
    const bytes = buildMarksWorkbookXlsx(state.processedSheets, state.subjectCodeDeclared, state.rosterDetails, state.examName);
    const subject = (state.subjectCodeDeclared || 'SUBJECT').replace(/[^a-zA-Z0-9_-]/g, '_');
    const dateStr = new Date().toISOString().slice(0, 10);
    triggerBlobDownload(
      new Blob([bytes], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }),
      `${subject}_Marks_Register_${dateStr}.xlsx`
    );
    showToast(`Exported Marks Excel register for ${state.processedSheets.length} students.`);
  }

  function performExportMarksPdf() {
    if (state.processedSheets.length === 0) { showToast('No records to export.'); return; }
    const pdfBytes = buildMarksReportPdf(state.processedSheets, state.subjectCodeDeclared, state.rosterDetails, state.examName);
    const subject = (state.subjectCodeDeclared || 'SUBJECT').replace(/[^a-zA-Z0-9_-]/g, '_');
    const dateStr = new Date().toISOString().slice(0, 10);
    triggerBlobDownload(new Blob([pdfBytes], { type: 'application/pdf' }), `${subject}_Marks_Report_${dateStr}.pdf`);
    showToast(`Exported Marks Register PDF for ${state.processedSheets.length} students.`);
  }

  async function resolveSheetJpegForPdf(sheet) {
    const srcObj = sheet.file || sheet.thumbUrl;
    if (!srcObj) return null;
    let objUrl = null;
    let revokeObjUrl = false;
    try {
      if (typeof srcObj === 'string') {
        objUrl = srcObj;
      } else if (srcObj && srcObj.isStagedPdfPage && srcObj.image_url) {
        const resp = await fetch(`${state.apiBaseUrl}${srcObj.image_url}`, {
          method: 'GET',
          headers: { 'X-API-Key': state.apiKey },
        });
        if (!resp.ok) {
          objUrl = sheet.thumbUrl || null;
        } else {
          const blob = await resp.blob();
          objUrl = URL.createObjectURL(blob);
          revokeObjUrl = true;
        }
      } else if (typeof Blob !== 'undefined' && srcObj instanceof Blob) {
        objUrl = URL.createObjectURL(srcObj);
        revokeObjUrl = true;
      } else if (sheet.thumbUrl) {
        objUrl = sheet.thumbUrl;
      }
      if (!objUrl) return null;
      const img = await new Promise((resolve, reject) => {
        const im = new Image();
        im.onload = () => resolve(im);
        im.onerror = reject;
        im.src = objUrl;
      });
      const canvas = document.createElement('canvas');
      canvas.width = img.naturalWidth || img.width || 1200;
      canvas.height = img.naturalHeight || img.height || 1600;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0);
      const dataUri = canvas.toDataURL('image/jpeg', 0.88);
      const b64 = dataUri.split(',')[1] || '';
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return {
        filename: sheet.filename || `sheet_${sheet.id}.jpg`,
        roll: sheet.final_enrolment || '-',
        total: sheet.final_total_marks ?? '-',
        jpegBytes: bytes,
        width: canvas.width,
        height: canvas.height,
      };
    } catch (e) {
      return null;
    } finally {
      if (revokeObjUrl && objUrl) {
        try { URL.revokeObjectURL(objUrl); } catch (e) {}
      }
    }
  }

  async function performExportSheetsPdf() {
    if (state.processedSheets.length === 0) { showToast('No cover sheets to export.'); return; }
    showToast(`Building scanned cover sheets PDF (${state.processedSheets.length} pages)...`);
    const resolved = [];
    for (const sheet of sortSheetsByEnrolmentAsc(state.processedSheets)) {
      const item = await resolveSheetJpegForPdf(sheet);
      if (item) resolved.push(item);
    }
    if (resolved.length === 0) {
      showToast('No sheet images available to include in binder PDF.');
      return;
    }
    const pdfBytes = buildCoverSheetBinderPdf(resolved, state.examName, state.subjectCodeDeclared);
    const subject = (state.subjectCodeDeclared || 'SUBJECT').replace(/[^a-zA-Z0-9_-]/g, '_');
    const dateStr = new Date().toISOString().slice(0, 10);
    triggerBlobDownload(new Blob([pdfBytes], { type: 'application/pdf' }), `${subject}_Cover_Sheets_${dateStr}.pdf`);
    showToast(`Exported ${resolved.length}-page cover sheets binder PDF.`);
  }

  function confirmCoDuplicateExportGuard() {
    const rollCounts = buildOtherRollsMap(state.processedSheets);
    const dupRolls = [];
    rollCounts.forEach((cnt, r) => { if (cnt > 1) dupRolls.push(r); });
    if (dupRolls.length > 0) {
      return confirm(
        `Warning: Duplicate roll numbers detected (${dupRolls.slice(0, 4).join(', ')}${dupRolls.length > 4 ? '...' : ''}). Exporting CO averages with duplicate sheets may skew class statistics. Export anyway?`
      );
    }
    return true;
  }

  function performExportCoXlsx() {
    if (state.processedSheets.length === 0) { showToast('No records to export.'); return; }
    if (!confirmCoDuplicateExportGuard()) return;
    syncCoConfigFromInputs();
    const xlsxBytes = buildCOWorkbookXlsx(state.processedSheets, state.subjectCodeDeclared, state.rosterDetails, state.coConfig, state.examName);
    const subject = (state.subjectCodeDeclared || 'SUBJECT').replace(/[^a-zA-Z0-9_-]/g, '_');
    const dateStr = new Date().toISOString().slice(0, 10);
    triggerBlobDownload(
      new Blob([xlsxBytes], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }),
      `${subject}_CO_Attainment_${dateStr}.xlsx`
    );
    showToast(`Exported CO/PO Attainment workbook for ${state.processedSheets.length} students.`);
  }

  function performExportCoCsv() {
    if (state.processedSheets.length === 0) { showToast('No records to export.'); return; }
    if (!confirmCoDuplicateExportGuard()) return;
    syncCoConfigFromInputs();
    const csvContent = '\uFEFF' + buildCoAttainmentCsv(state.processedSheets, state.subjectCodeDeclared, state.rosterDetails, state.coConfig, state.examName);
    const subject = (state.subjectCodeDeclared || 'SUBJECT').replace(/[^a-zA-Z0-9_-]/g, '_');
    const dateStr = new Date().toISOString().slice(0, 10);
    triggerBlobDownload(new Blob([csvContent], { type: 'text/csv;charset=utf-8;' }), `${subject}_CO_Attainment_${dateStr}.csv`);
    showToast('Exported CO Attainment summary & student CSV.');
  }

  function performExportCoPdf() {
    if (state.processedSheets.length === 0) { showToast('No records to export.'); return; }
    if (!confirmCoDuplicateExportGuard()) return;
    syncCoConfigFromInputs();
    const pdfBytes = buildCoReportPdf(state.processedSheets, state.subjectCodeDeclared, state.rosterDetails, state.coConfig, state.examName);
    const subject = (state.subjectCodeDeclared || 'SUBJECT').replace(/[^a-zA-Z0-9_-]/g, '_');
    const dateStr = new Date().toISOString().slice(0, 10);
    triggerBlobDownload(new Blob([pdfBytes], { type: 'application/pdf' }), `${subject}_CO_Report_${dateStr}.pdf`);
    showToast('Exported CO Attainment PDF report.');
  }

  [
    [el.btnExportCsv, 'CSV', performExportCsv],
    [el.btnExportMarksXlsx, 'MARKS_XLSX', performExportMarksXlsx],
    [el.btnExportMarksPdf, 'MARKS_PDF', performExportMarksPdf],
    [el.btnExportSheetsPdf, 'SHEETS_PDF', performExportSheetsPdf],
    [el.btnExportCoXlsx, 'CO_XLSX', performExportCoXlsx],
    [el.btnExportCoCsv, 'CO_CSV', performExportCoCsv],
    [el.btnExportCoPdf, 'CO_PDF', performExportCoPdf],
  ].forEach(([btn, tag, handler]) => {
    if (btn) {
      btn.addEventListener('click', () => {
        closeExportDropdown();
        checkReviewBeforeExport(tag, handler);
      });
    }
  });

  // "New Batch" Nav button handler
  el.btnNewBatchNav.addEventListener('click', async () => {
    if (confirm('Return to home screen? Saved batch remains in Recent Batches.')) {
      if (state.processedSheets && state.processedSheets.length > 0) {
        await flushPendingBatchHistorySave({ refreshRecent: false });
      }
      revokeStagedObjectUrls();
      state.stagedFiles = [];
      state.processedSheets = [];
      state.currentBatchId = null;
      state.subjectCodeDeclared = '';
      state.rosterList = [];
      state.rosterDetails = {};
      state.sortBy = 'roll';
      state.sortDir = 'asc';
      state.activeFilter = 'ALL';
      state.coConfig = loadSavedCoConfig();
      syncCoInputs(state.coConfig);
      el.inputSubjectCode.value = '';
      if (el.inputRosterFile) el.inputRosterFile.value = '';
      if (el.rosterStatusLabel) el.rosterStatusLabel.textContent = 'Click to select roster CSV (roll, or roll,name,email)';
      if (el.rosterSummary) el.rosterSummary.style.display = 'none';
      renderStagedFiles();
      updateStartButtonState();
      switchView('NEW_BATCH');
    }
  });

  // "Home" Nav button handler (keeps saved history intact)
  if (el.btnHomeNav) {
    el.btnHomeNav.addEventListener('click', async () => {
      if (state.isProcessing) {
        if (!confirm('OCR processing is currently active. Stop and return to Home screen?')) return;
        state.cancelRequested = true;
      } else if (state.processedSheets && state.processedSheets.length > 0) {
        await saveCurrentBatchToHistory({ refreshRecent: false });
      }
      switchView('NEW_BATCH');
    });
  }

  // "Exit App" button handler (saves history, calls POST /v2/system/exit)
  if (el.btnExitAppNav) {
    el.btnExitAppNav.addEventListener('click', async () => {
      if (!confirm('Save current batch and close ExamScan Desktop completely?')) return;
      if (state.processedSheets && state.processedSheets.length > 0) {
        await saveCurrentBatchToHistory({ refreshRecent: false });
      }

      const sendExitRequest = async (forceFlag) => fetch(`${state.apiBaseUrl}/v2/system/exit`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-API-Key': state.apiKey,
        },
        body: JSON.stringify({ force: Boolean(forceFlag) }),
      });

      try {
        let resp = await sendExitRequest(false);
        if (resp.status === 409) {
          const data = await resp.json().catch(() => ({}));
          if (!confirm((data.detail || 'Active OCR jobs are running.') + ' Force quit anyway?')) return;
          resp = await sendExitRequest(true);
        }
        if (resp.ok) {
          if (el.serverStatusBtn) el.serverStatusBtn.className = 'status-pill status-offline';
          if (el.serverStatusText) el.serverStatusText.textContent = 'Server Closed';
          if (el.appExitedOverlay) el.appExitedOverlay.style.display = 'flex';
          try { window.close(); } catch (e) {}
        } else {
          showToast('Could not stop ExamScan Desktop cleanly.');
        }
      } catch (e) {
        if (el.appExitedOverlay) el.appExitedOverlay.style.display = 'flex';
      }
    });
  }

  // Inspector Keyboard Shortcuts (Ctrl+Enter, Esc, Alt+Arrows, +/-/0 Zoom)
  window.addEventListener('keydown', (e) => {
    const inspectorOpen = el.inspectorModal && el.inspectorModal.style.display !== 'none';
    if (!inspectorOpen) {
      if (e.key === 'Escape') {
        if (el.studentListModal && el.studentListModal.style.display !== 'none') {
          closeStudentListModal();
        } else if (el.coSettingsModal && el.coSettingsModal.style.display !== 'none') {
          closeCoSettingsModal();
        } else if (el.exportConfirmModal && el.exportConfirmModal.style.display !== 'none') {
          el.exportConfirmModal.style.display = 'none';
          pendingExportAction = null;
        }
      }
      return;
    }

    if (e.key === 'Escape') {
      e.preventDefault();
      closeInspectorModal();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      saveAndAdvanceFlagged();
      return;
    }
    if (e.altKey && e.key === 'ArrowLeft') {
      e.preventDefault();
      if (el.btnPrevSheet && !el.btnPrevSheet.disabled) el.btnPrevSheet.click();
      return;
    }
    if (e.altKey && e.key === 'ArrowRight') {
      e.preventDefault();
      if (el.btnNextSheet && !el.btnNextSheet.disabled) el.btnNextSheet.click();
      return;
    }

    const activeTag = document.activeElement ? document.activeElement.tagName : '';
    const isTyping = activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT';
    if (!isTyping) {
      if (e.key === '+' || e.key === '=') {
        e.preventDefault();
        setInspectorZoom(state.inspectorZoom + 0.25);
      } else if (e.key === '-' || e.key === '_') {
        e.preventDefault();
        setInspectorZoom(state.inspectorZoom - 0.25);
      } else if (e.key === '0') {
        e.preventDefault();
        setInspectorZoom(1.0);
      }
    }
  });

  // Close modals when clicking backdrop
  window.addEventListener('click', (e) => {
    if (e.target === el.inspectorModal) closeInspectorModal();
    if (e.target === el.coSettingsModal) closeCoSettingsModal();
    if (e.target === el.studentListModal) closeStudentListModal();
    if (e.target === el.releaseNotesModal) el.releaseNotesModal.style.display = 'none';
  });

  window.addEventListener('beforeunload', () => {
    if (historyDirty && state.processedSheets && state.processedSheets.length > 0) {
      flushPendingBatchHistorySave({ refreshRecent: false, keepalive: true });
    }
  });

  // ============================================================================
  // Desktop Auto-Update Banner & Release Notes Coordinator
  // ============================================================================
  let latestUpdateStatus = null;

  function renderUpdateStatusUI(st) {
    latestUpdateStatus = st;
    if (!el.updateBanner || !st) return;

    const showBanner = Boolean(st.update_available) && !Boolean(st.banner_dismissed);
    if (!showBanner) {
      el.updateBanner.style.display = 'none';
    } else {
      el.updateBanner.style.display = 'block';
      const stateMsg = st.download_state === 'downloading'
        ? 'Downloading & verifying installer...'
        : st.download_state === 'ready_to_install'
        ? 'Verified installer ready'
        : st.download_state === 'installing'
        ? 'Restarting to install update...'
        : st.download_state === 'error'
        ? `Update error: ${st.error || 'failed'}`
        : `you have v${st.current_version}`;
      if (el.updateBannerText) {
        el.updateBannerText.textContent = `ExamScan v${st.latest_version} available (${stateMsg})`;
      }
      if (el.btnInstallUpdateNow) {
        const busy = st.download_state === 'downloading' || st.download_state === 'installing';
        el.btnInstallUpdateNow.disabled = busy || !st.can_install_now;
        el.btnInstallUpdateNow.textContent = !st.can_install_now
          ? 'Finish Jobs First'
          : busy
          ? 'Updating...'
          : 'Update Now';
      }
    }

    if (el.releaseNotesModal && el.releaseNotesModal.style.display !== 'none') {
      populateReleaseNotesModal(st);
    }
  }

  function populateReleaseNotesModal(st) {
    if (!st) return;
    if (el.releaseNotesTitle) {
      el.releaseNotesTitle.textContent = `ExamScan Desktop v${st.latest_version || st.current_version}`;
    }
    if (el.releaseNotesVersionMeta) {
      const sizeMb = st.size_bytes ? ` (${(st.size_bytes / (1024 * 1024)).toFixed(1)} MB)` : '';
      el.releaseNotesVersionMeta.textContent =
        `Installed: v${st.current_version} -> Available: v${st.latest_version || st.current_version}${sizeMb}`;
    }
    if (el.releaseNotesList) {
      const notes = Array.isArray(st.release_notes) && st.release_notes.length > 0
        ? st.release_notes
        : ['Maintenance and reliability improvements.'];
      el.releaseNotesList.innerHTML = notes.map(n => `<li>${escapeHtml(String(n))}</li>`).join('');
    }
    if (el.releaseUpdateStateBox) {
      if (!st.can_install_now) {
        el.releaseUpdateStateBox.style.display = 'block';
        el.releaseUpdateStateBox.textContent =
          `Waiting for ${st.active_jobs} active OCR job(s) to finish before installing.`;
      } else if (st.error) {
        el.releaseUpdateStateBox.style.display = 'block';
        el.releaseUpdateStateBox.textContent = `Last update error: ${st.error}`;
      } else if (st.download_state === 'downloading' || st.download_state === 'installing') {
        el.releaseUpdateStateBox.style.display = 'block';
        el.releaseUpdateStateBox.textContent = 'Downloading & verifying SHA-256 signature...';
      } else {
        el.releaseUpdateStateBox.style.display = 'none';
      }
    }
    if (el.btnReleaseInstallNow) {
      const busy = st.download_state === 'downloading' || st.download_state === 'installing';
      el.btnReleaseInstallNow.disabled = busy || !st.can_install_now;
    }
  }

  async function pollUpdateStatus() {
    try {
      const resp = await fetch(`${state.apiBaseUrl}/v2/system/update-status`, {
        method: 'GET',
        cache: 'no-store',
      });
      if (resp.ok) {
        const st = await resp.json();
        renderUpdateStatusUI(st);
      }
    } catch (e) {}
  }

  async function sendUpdateAction(action) {
    try {
      const resp = await fetch(`${state.apiBaseUrl}/v2/system/update-action`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-API-Key': state.apiKey,
        },
        body: JSON.stringify({
          action,
          version: latestUpdateStatus ? latestUpdateStatus.latest_version : null,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(data.detail || `Update action '${action}' blocked.`);
        return;
      }
      if (data.status) {
        renderUpdateStatusUI(data.status);
      }
      if (action === 'install') {
        showToast('Downloading verified update in background. App will restart shortly.');
        setTimeout(pollUpdateStatus, 1500);
        setTimeout(pollUpdateStatus, 4000);
      } else if (action === 'skip') {
        showToast('Skipped this version. You can still update later from the tray menu.');
      }
    } catch (e) {
      showToast('Failed to send update command to local server.');
    }
  }

  if (el.btnViewReleaseNotes) {
    el.btnViewReleaseNotes.addEventListener('click', () => {
      if (!latestUpdateStatus) return;
      populateReleaseNotesModal(latestUpdateStatus);
      if (el.releaseNotesModal) el.releaseNotesModal.style.display = 'flex';
    });
  }
  if (el.btnCloseReleaseNotes) {
    el.btnCloseReleaseNotes.addEventListener('click', () => {
      if (el.releaseNotesModal) el.releaseNotesModal.style.display = 'none';
    });
  }
  if (el.btnInstallUpdateNow) {
    el.btnInstallUpdateNow.addEventListener('click', () => sendUpdateAction('install'));
  }
  if (el.btnReleaseInstallNow) {
    el.btnReleaseInstallNow.addEventListener('click', () => sendUpdateAction('install'));
  }
  if (el.btnSkipUpdate) {
    el.btnSkipUpdate.addEventListener('click', () => sendUpdateAction('skip'));
  }
  if (el.btnReleaseSkipVersion) {
    el.btnReleaseSkipVersion.addEventListener('click', () => {
      if (el.releaseNotesModal) el.releaseNotesModal.style.display = 'none';
      sendUpdateAction('skip');
    });
  }
  if (el.btnDismissUpdateBanner) {
    el.btnDismissUpdateBanner.addEventListener('click', () => sendUpdateAction('dismiss'));
  }

  setTimeout(pollUpdateStatus, 1200);
  setInterval(pollUpdateStatus, 15000);

  if (typeof window !== 'undefined') {
    window.buildResultsCSV = buildResultsCSV;
    window.buildMarksWorkbookXlsx = buildMarksWorkbookXlsx;
    window.buildCoAttainmentCsv = buildCoAttainmentCsv;
    window.buildMarksReportPdf = buildMarksReportPdf;
    window.buildCoReportPdf = buildCoReportPdf;
    window.buildCoverSheetBinderPdf = buildCoverSheetBinderPdf;
    window.buildCOWorkbookXlsx = buildCOWorkbookXlsx;
    window.computeCoAttainment = computeCoAttainment;
    window.normalizeCoConfig = normalizeCoConfig;
    window.sanitizeAndValidateQMark = sanitizeAndValidateQMark;
    window.evaluateInspectorSheetHealth = evaluateInspectorSheetHealth;
  }
})();
