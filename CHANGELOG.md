# Changelog

All notable changes to the Exam Paper OCR Extractor project will be documented in this file.

## [2.8.3] - 2026-12-27 (Cross-Dataset Integrity Guards, Batch Triage & Clean Exit)

### Fixed & Improved
- **Plugged Silent Data Corruption Across `AI` & `IS` Datasets (`ocr_v2/reader.py`, `ocr_v2/review.py`, `frontend/app.js`)**:
  - Blocked leading-alpha Grand Total misreads (`'G8'`, `'G2'`, `'G9'`) with `UNMAPPED_ALPHA` in both `=` and non-`=` branches of `parse_grand_total_m7` while preserving `'S8'->58` and `'4s'->45`.
  - Added batch `COHORT_OUTLIER` (`>= 5` sheets, modal admission year `>= 60%`, flagging impossible past/future years such as `'05'` / `'28'` while keeping carry-over `'24'` seniors clean) and robust IQR (`Q3 - Q1`) `ROLL_OUTLIER` checks (`abs(tail - med) > max(200, 3 * IQR)`) identically in `BatchReviewManager` and JS `evaluateBatchSheetTriage`.
- **Unlocked Clean `AGREE` Sheets & Deterministic Parsers (`frontend/app.js`, `ocr_v2/review.py`, `ocr_v2/cell_reader.py`, `ocr_v2/normalise.py`)**:
  - Promoted batch-corroborated `AGREE` sheets (`conf >= 0.72`, `>= 5` sheets, valid cohort & IQR serial cluster, zero structural/alignment/marks errors) to `ALRIGHT`, boosting auto-clean yields (`+47.4%` on `AI`, `+39.7%` on `IS`) while preserving conservative single-sheet `/v2/predict` flags.
  - Added `'Q'->'2'` & `'D'->'0'` lookalike recovery in `SUBJ_DIGIT_MAP`, border-stripped lazy retries for `OUT_OF_RANGE` Totals, `'i'->'1'` inside `'+'` Q-cell expressions (`'11+oi'->12.0`), suppressed spurious `LOW_CONFIDENCE`/`UNCERTAIN_READ` on explicit `'一'`/`'—'` `EMPTY_CELL` blanks, tightened cover-gate rejection for `COMB_NOT_FULLY_DETECTED` non-cover award lists before ONNX, and aligned skew warnings to `4.0°`.
- **Clean Desktop Shutdown (`packaging/desktop_launcher.py`)**:
  - Removed blocking self-HTTP `/v2/jobs/drain-shutdown` from `POST /v2/system/exit`'s event-loop shutdown callback (`_request_stop(drain_http=False)`), eliminating the shutdown stall (`exit` completes with `rc = 0` in `< 0.5s`).

## [2.8.2] - 2026-12-25 (Detector Removal, Accuracy Fixes & ~3x Throughput Optimization)

### Changed & Fixed
- **Remove `FormatDetector` & Unify Single-Pass Gate (`ocr_v2/normalise.py`, `app/routers_v2.py`)**:
  - Removed `ocr_v2/formats.py` (`FormatDetector`), `ocr_v2/assets/tmpl_crest_a.png`, and duplicate morphology passes; replaced with `<1 ms` canvas/aspect gate `PageNormaliser.validate_canvas` plus single-pass orientation/comb alignment and cover check while keeping API schema and keys backward-compatible.
  - Fixed `PageNormaliser.align_page` deskew rotation sign (`-rot_angle` -> `+rot_angle`) while preserving `INTER_CUBIC` interpolation.
- **Template, Crop & Parser Accuracy Fixes (`ocr_v2/templates/tmpl_subj_a.png`, `ocr_v2/assets/tmpl_total_hdr_a.png`, `ocr_v2/fields.py`, `ocr_v2/table.py`, `ocr_v2/cell_reader.py`, `ocr_v2/reader.py`)**:
  - Regenerated borderless `0°` `tmpl_subj_a.png` (`45×170`), trimmed the top `12 px` border from `tmpl_total_hdr_a.png` (`40×150`), comb-clamped Subject Code search above `Subject Nomenclature` (`y1=-14, y2=th+12, x1=-10`), enforced `hdr_x >= gt_x + 340`, and enforced `bot_gap` unconditionally in `check_grid_consistency`.
  - Moved `apply_crop_remedy(..., remove_border=True)` ahead of `detect_visual_stacked_fraction` with horizontal width/arc guards; fixed `'CT2002T'`/`'eCT2002'`/`'CTOOOOT'` rejection, concatenated & space-separated right-to-left Subject selection, `fix_enrollment_no` lowercase `'g'`/`'q'->'9'` mapping, `'1[0-3]05'` decimal parsing without `UNCERTAIN_READ`, `'OG'`/`'—'`/`'10.5—'`/`'10。'`/`'4s'` handling, and `'5g'`/`'27.528'`/`'42.5=434318'`/`'SY-S =SS'` Grand Total handling.
- **~3x Runtime Speedups & POSIX Crash Fix (`ocr_v2/cell_reader.py`, `ocr_v2/reader.py`, `app/config.py`, `app/routers_v2.py`)**:
  - Enabled ONNX CPU memory arena (`enable_cpu_mem_arena=True`) and desktop multi-thread defaults, slimmed Pass-1 header batching to 3 crops with lazy fallbacks, and added `0°` template/Hough fast paths.
  - Added missing `import sys` in `app/routers_v2.py` fixing POSIX `_get_update_state_dir` `NameError` and enabled `-rA --tb=short` in `scripts/run_ci.py`.

## [2.8.1] - 2026-12-25 (CI Runner & Cross-OS Release Workflow Fixes)

### Fixed
- **GitHub Actions Workflows (`.github/workflows/ci.yml`, `release.yml`, `release-macos.yml`)**:
  - Migrated Apple Silicon macOS runner labels from retired `macos-14` (retired Nov 2, 2026) to `macos-15` for `arm64` CI and release builds while keeping `macos-15-intel` for `x86_64`.
  - Fixed Windows release Step `Check if release is already published` in `release.yml` resetting `$global:LASTEXITCODE = 0` when `gh release view` probes an unpublished tag.
- **macOS CI Test Safety (`tests_v2/test_autoupdate.py`, `tests_v2/test_control_panel.py`)**:
  - Explicitly scoped Windows `.exe`/`.ps1` self-update tests to `win32` / `_is_windows=True` so they do not fail on real `darwin` hosts.
  - Enqueued `tray_exit` through the thread-safe UI queue instead of invoking `panel.root.after` from a worker thread on macOS Cocoa Tk.

## [2.8.0] - 2026-12-25 (Streamlined Color-Agnostic Format 1 & Batched ONNX Pipeline)

### Added & Changed
- **Format 1 Only & Legacy Removal (`ocr/`, `tests/`, `format_v2.yaml`, `app/`)**:
  - Removed deprecated Format B (`format_v2`), legacy v1 (`ocr/`, `tests/`, `app/services/ocr_service.py`, `scripts/run_ocr.py`, `scripts/reextract_format_v2_fallbacks.py`), and unused Format B templates/assets (`-2,627` legacy LOC, `36` tracked files in production `manifest.json`).
- **Color-Agnostic Format, Orientation & Comb Detection (`ocr_v2/formats.py`, `ocr_v2/normalise.py`, `ocr_v2/fields.py`, `ocr_v2/table.py`, `ocr_v2/reader.py`)**:
  - Replaced RGB red-ink detection masks with grayscale template matching (`GRAND TOTAL`, `Subject Code`, crest) and morphological 12-cell grid geometry (`v_bars >= 8`) plus conditional `180°` orientation recovery, lifting 2026 black-ink M.C.A. cover-sheet accuracy from `25%` format / `0%` fields to `100%` Format, Enrolment, Subject Code (`CT20005`), and Grand Total.
  - Generalized enrolment cohort normalization (`0801CA24xxxx`, `CA25xxxx`, `CA26xxxx`, etc.), removed closed `known_codes` snapping (`CT10718`/`CT10715`), and handled dual slash-separated subject codes (`CT20005/CT20004` -> `CT20005`).
- **Single Resize, 2-Pass Batched ONNX & Review Propagation (`app/routers_v2.py`, `configs/formats/format_original.yaml`, `frontend/app.js`)**:
  - Consolidated canonical `1600px` resize across detection/normalisation/alignment and batched all header crops into 1 ONNX pass + Q-cells into 1 ONNX pass (`2.00` ORT calls/sheet; `2.17x` faster mean sheet latency on Format A Tune `n=34`).
  - Removed artificial 4% Q-cell border padding (`crop_pad_pct: 0.0`) with clean border removal (`95.0%` Q-cell accuracy on M.C.A. 2026 photos; `92.94%` on Tune `n=34`), and propagated uncertain/failed Q-cell flags (`Q_MARKS_REVIEW_Q*`) to `overall_needs_review`.
  - Synchronized `models/manifest.json`, `models/registry.json`, `.gitattributes` LF/CRLF manifest hashing, and added `[InstallDelete]` `_internal` cleanup to `packaging/ExamScanInstaller.iss`.

## [2.7.0] - 2026-12-04 (macOS App Bundle `.dmg` & Cross-Platform Release Isolation)

### Added & Fixed
- **Unified Cross-OS Data Directories & macOS Control Panel (`app/config.py`, `app/routers_v2.py`, `packaging/`)**:
  - Standardized writable state directories across all 5 runtime/packaging entrypoints (`darwin`: `~/Library/Application Support/ExamScan`, `nt`: `%LOCALAPPDATA%\ExamScan`, POSIX: `~/.local/share/ExamScan`, honoring `EXAMSCAN_STATE_DIR`).
  - Added POSIX `fcntl.flock` single-instance locking, macOS Finder `open` log helpers, frozen `.app` CWD fix, and `::tk::mac::Quit` / `ReopenApplication` Dock hooks in `ExamScanControlPanel`.
- **Platform-Isolated Updater & Metadata (`packaging/updater.py`, `scripts/generate_release_metadata.py`)**:
  - Routed macOS updates exclusively to `latest-macos.json` / `SHA256SUMS-macos.txt`, verified `size_bytes` + SHA-256, and opened verified `.dmg` installers in Finder without touching Windows `.exe` / `latest.json` flows.
- **macOS `.app` & `.dmg` Packaging (`packaging/examscan.spec`, `packaging/examscan.icns`, `packaging/macos/`)**:
  - Generated Apple `.icns` app icon, added macOS `BUNDLE(ExamScan OCR.app)` configuration with HiDPI plist flags, and added `build_mac_dmg.sh` + `Start ExamScan.command` / `Stop ExamScan.command` with ad-hoc `codesign`.
- **Isolated CI, macOS Release & Shared Layer 2 Binary Verification (`.github/workflows/`, `scripts/smoke_test_packaged_app.py`, `tests_v2/`)**:
  - Expanded `.github/workflows/ci.yml` matrix to `[ubuntu-latest, windows-latest, macos-14, macos-15-intel]`.
  - Kept `.github/workflows/release.yml` Windows-only and added independent `.github/workflows/release-macos.yml` building both Apple Silicon (`arm64` / `macos-14`) and Intel (`x86_64` / `macos-15-intel`) `.dmg` bundles, running `smoke_test_packaged_app.py` against both `.app` and mounted `.dmg`, and uploading combined `SHA256SUMS-macos.txt` + `latest-macos.json` strictly last.
  - Enforced shared `smoke_test_packaged_app.py` (Windows `.exe` & mounted macOS `.dmg`) and added CPU-pinned ONNX / synthetic parity tests (`test_cross_platform_parity.py`).

## [2.6.1] - 2026-12-02 (Instant Control Panel & Tray Exit Fix)

### Fixed
- **Tkinter Queue-Drain Exit Hang & Fast Teardown (`packaging/control_panel.py`, `packaging/win_tray.py`, `packaging/desktop_launcher.py`, `tests_v2/test_control_panel.py`)**:
  - Fixed `_drain_ui_queue` stopping early when `request_exit` set `_stop_event` before `stop_server` finished, which could orphan `"force_quit"` and leave `examscan_ocr.exe` hung in `root.mainloop()` after the worker terminated.
  - Added `_begin_exiting()` to withdraw the Control Panel window and delete/stop the tray icon immediately on exit, tightened worker shutdown polling (`0.05s` step / `1.5s` terminate budget) inside a `try/finally` with a `2.5s` `"force_quit"` safety watchdog, and added clean `root.destroy()` on `mainloop()` exit.
  - Prioritized `update_command.json` (`_consume_command_file`) ahead of `/health` polls in `_background_monitor_loop`, prevented hidden confirmation dialogs when exiting from a withdrawn tray state, added `PostThreadMessageW(WM_QUIT)` fallback in `WindowsTrayApp.stop()`, and reduced `--supervised` keep-alive exit watchdog to `1.0s`.

## [2.6.0] - 2026-12-02 (MFCS CO/PO Attainment, Strict Status, Sorting & Streaming PDF Speed)

### Added & Fixed
- **Strict `Verified` vs Auto-Clean `Alright` Status System (`frontend/`, `app/jobs.py`)**:
  - Split review status cleanly across 5 Review metric cards (`Total`, `Verified`, `Alright`, `Needs Review`, `Rescan`), filter chips, Review table badges, Inspector indicator, Home Recent Batches cards (`verified_count` / `alright_count`), and `Marks XLSX` / `Marks PDF` exports via `getSheetDisplayStatus()`.
  - Only Inspector **Save & Next** / **Save & Next Flagged** (`commitInspectorChanges`) sets `verified_by_user = true` (**`Verified`**); clean OCR sheets show **`Alright`** and inline Review table edits keep/set **`Alright`** (or **`Check`** if invalid) without auto-promoting to **`Verified`**.
- **Default Natural Ascending Enrolment Sort (`frontend/app.js`)**:
  - Defaulted `sortBy` to ascending natural enrolment order (`compareSheetsByEnrolment`) on batch load/reset and sorted `Marks CSV`, `Marks XLSX`, `Marks PDF`, `Cover Sheets PDF`, `Detailed CO`, `Summary CO`, `CO PDF`, and `CO CSV` exports uniformly.
- **Instant "Save & Next" & Debounced History Saves (`frontend/app.js`)**:
  - Evaluates lightweight in-memory quality synchronously, advances immediately to the next Inspector sheet, patches only changed table rows + counters on `requestAnimationFrame`, debounces `/v2/history` snapshots (`scheduleSaveBatchToHistory(1500)`), and flushes pending saves cleanly on modal close, Home, New Batch, Exit App, Exports, and `beforeunload`.
- **Faster Parallel OCR & `200 MB` Streaming PDF Pipeline (`app/config.py`, `app/routers_v2.py`, `ocr_v2/`, `docs/API.md`, `frontend/app.js`)**:
  - Moved `/v2/predict`, `/v2/batch`, `/v2/predict-staged`, and `/v2/convert-pdf` CPU work into `run_in_threadpool`, added thread locks on ONNX singleton & table template caches, tuned default `ORT_THREADS=2` when `WORKERS > 1`, amortized GC/heap trimming every 10 sheets, and bumped frontend worker concurrency to `2–4`.
  - Streamed `/v2/convert-pdf` in 1 MB chunks to temp disk (supporting `MAX_PDF_UPLOAD_MB=200` / `MAX_PDF_PAGES=250`) and added `mode="staged"` (`GET /v2/pdf-sessions/{session_id}/{filename}`, `POST /v2/predict-staged`) for zero-copy PDF scanning without browser base64 bloat.
- **MFCS CO, Indirect Survey & PO/PSO Attainment Suite (`frontend/`)**:
  - Upgraded `#coSettingsModal` with tabs for `Questions & Thresholds`, interactive `5 × 15` `CO × PO1–PO12, PSO1–PSO3` Matrix (`—/1/2/3`), and `Indirect Survey & Blend` (Likert CSV upload + optional Secondary/Internal Exam CO blend + Direct/Indirect weighting).
  - Upgraded `CO XLSX` export with `Detailed CO Attainment` `Class Average` formulas, consolidated **`CO-PO & PSO Attainment`** tab referencing exact unrounded Overall Course Attainment (`$H$10`), optional **`Indirect Survey`** tab, full multi-row `PO1–PO12, PSO1–PSO3` + Consolidated Direct/Indirect summary in `CO Report PDF`, and Duplicate Enrolment export guard.

## [2.5.0] - 2026-12-01 (XAMPP-Style Control Panel & Permanent Auto-Updater Fix)

### Added & Fixed
- **Permanent Auto-Updater Spawn Fix (`packaging/updater.py`, `packaging/ExamScanInstaller.iss`, `tests_v2/test_autoupdate.py`)**:
  - Replaced `DETACHED_PROCESS` with `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` + `DEVNULL` stdio in `trigger_safe_self_upgrade()` so hidden PowerShell upgrade helpers survive windowless GUI exit on Windows.
  - Added Inno Setup `/LOG=.../updates/last_install.log`, worker + supervisor PID unlock wait, `-WorkingDirectory` relaunch, and `DirExistsWarning=no` in `ExamScanInstaller.iss`.
- **XAMPP-Style Desktop Control Panel (`packaging/control_panel.py`, `packaging/desktop_launcher.py`, `packaging/win_tray.py`, `packaging/examscan.spec`)**:
  - Added HiDPI `tkinter` supervisor window (`ExamScan OCR Control Panel`) displaying live `STOPPED / STARTING / RUNNING` status, portal URL, PID, active OCR jobs count, one-click `Start / Stop / Restart`, `Open Portal`, `Logs Folder`, `Check Updates / Release Notes / Update Now`, live tail console for `desktop_server.log`, `Hide to Tray`, and `[X]` / `Exit App` quit confirmation.
  - Added Win32 single-instance mutex (`Local\ExamScanControlPanelMutex`), tray **Show Control Panel** restore, unified browser `Exit App` ↔ Control Panel IPC shutdown, and clean `--server` / `EXAMSCAN_NO_TRAY=1` headless mode for CI & CLI use.

## [2.4.0] - 2026-12-01 (Strict Inspector Status, Roster Editor, PDF Alignment & App Exit)

### Added & Fixed
- **Non-Clickable Fixed-Width Inspector Status (`nobtnStatus`) & Expanded Validation (`frontend/`)**:
  - Replaced clickable Inspector status button with a fixed-width read-only badge (`112x38px`) strictly displaying green `OK` or red `Not OK` with inline blocking hints (`#inspectorStatusHint`), enforcing complete `0..14` half-mark `Q1..Q5`, `0..70` Total, unique alphanumeric enrolment, sum agreement, declared subject consistency, and required student name when a roster is loaded.
  - Restored missing Inspector `<div class="inspector-section">` closing tag and removed dead `inspectorFormatBadge` reference.
- **Navbar Home Navigation & Full App Shutdown (`app/routers_v2.py`, `packaging/`, `frontend/`, `docs/API.md`)**:
  - Added navbar **Home** (`#btnHomeNav`) and **Exit App** (`#btnExitAppNav`) controls backed by `POST /v2/system/exit` (refuses while active jobs exist unless forced, drains jobs, stops Win32 tray + Uvicorn with 3s watchdog).
- **Interactive Student List Editor, Inline Names, CSV Schema & Aligned PDFs (`frontend/`)**:
  - Added inline `+ Add name` / click-to-edit student name controls in the Review table, `#editStudentName` in Inspector (persisting `student_name`/`student_email` into SQLite history), and full interactive **Student List** modal (`All`, `Missing Name`, `Missing Sheet`, add/edit/remove rows, merge CSV, export updated roster CSV).
  - Removed `filename` from Marks CSV export (`subject_code,enrolment_no,student_name,marks,q1,q2,q3,q4,q5`) and upgraded Marks/CO PDFs to use absolute `Tm` column positioning (`1 0 0 1 x y Tm`).

## [2.3.0] - 2026-12-01 (UX Polish, Validation, Unified Export Dropdown & Auto-Update)

### Added & Fixed
- **Review Dashboard & Table Improvements (`frontend/`)**:
  - Streamlined metric strip to 4 actionable cards (`Total Sheets`, `Verified (OK)`, `Needs Review`, `Rescan Required`), removing `Average Total` and `Avg OCR Conf`.
  - Added per-row `Delete` action alongside `Inspect` using shared batch history sync, enforced `0 <= Q1..Q5 <= 14` limits inline and in Inspector, and collapsed stale OCR warnings into a clean green `Verified` tag once teacher-confirmed with zero remaining structural issues.
- **Sheet Inspector & Trackpad Ergonomics (`frontend/`)**:
  - Moved live Sum agreement badge (`Sum X • AGREE / MISMATCH`) into the `Question Marks (Q1 – Q5)` header row and added dynamic Green/Red `Status: OK (Save)` / `Status: Fix It` feedback on duplicate roll numbers, out-of-range Q marks, or sum mismatches.
  - Added adaptive per-column Q1–Q5 suggestion pills (automatically suppressed when valid & agreed) and separated pinch-to-zoom (`Ctrl/Meta + Wheel` anchored at cursor) from native 60fps two-finger scrolling.
- **Unified Export / Download Dropdown (`frontend/app.js`, `frontend/index.html`)**:
  - Consolidated exports under one `Export / Download` dropdown offering **Marks** (`.csv`, `.xlsx`, Register `.pdf`, and offline Scanned Cover Sheets Binder `.pdf` supporting history batches) and **CO Attainment** (`.xlsx`, `.csv`, Report `.pdf`).

## [2.2.1] - 2026-11-30 (Automated CI/CD Releases & Safe Self-Updater)

### Added & Fixed
- **Windows CI & Automated Release Pipeline (`.github/workflows/ci.yml`, `.github/workflows/release.yml`, `tests_v2/`)**:
  - Guarded benchmark tests when gitignored `data/` images are absent and added `pypdfium2==5.13.0` to `requirements-prod.txt` so GitHub Actions CI passes cleanly.
  - Added automated Windows build & publish workflow generating `ExamScanSetup-<ver>.exe`, `SHA256SUMS.txt`, and `latest.json`.
- **Air-Gap-Safe Desktop Update Checker & In-Place Self-Updater (`packaging/updater.py`, `packaging/desktop_launcher.py`, `packaging/win_tray.py`, `packaging/ExamScanInstaller.iss`, `frontend/`)**:
  - Background check against GitHub Releases `latest.json` (fails silently offline; respects `EXAMSCAN_DISABLE_UPDATE_CHECK=1`).
  - Added Web Portal update banner & Release Notes modal backed by local-disk-only `/v2/system/update-status` and `/v2/system/update-action` routes (preserving 0 outbound calls in `app/` and `ocr_v2/`).
  - Enforced active-job drain, SHA-256 verification before silent installer launch, and Inno Setup `PrepareToInstall` shutdown hook preserving `%LOCALAPPDATA%\ExamScan\jobs.db`.
- **Version Synchronization & Release Scripts (`scripts/bump_version.py`, `scripts/check_version_sync.py`, `scripts/generate_release_metadata.py`)**:
  - Added single-command version bumping and CI enforcement across `VERSION`, `app/config.py`, installer `.iss`, `frontend/index.html`, and `manifest.json`.

## [2.2.0] - 2026-11-29 (MERN Portal Parity, Interactive Field Overlays & Keyboard Navigation)

### Added & Fixed
- **MERN UX Parity & Verification Ergonomics (`frontend/index.html`, `frontend/styles.css`, `frontend/app.js`, `app/routers_v2.py`)**:
  - Added normalized `field_boxes` output in `/v2/predict` and interactive Sheet Inspector bounding-box overlays + hover sync.
  - Matched MERN card/badge styling, CO configuration modal (`T`, `L3`, `L2`, Q1–Q5 CO mapping), roster CSV templates & search, inline table edits, keyboard shortcuts (`Ctrl+Enter`, `Alt+Left/Right`, `+/-`/`0`, `Esc`), and SQLite batch history preview pruning (`/v2/history/prune-previews`).

## [2.1.2] - 2026-11-29 (VM UX Polish, Batch History, Inspector Zoom/Delete)

### Added & Fixed
- **Instant Startup Splash & Console Progress (`packaging/desktop_launcher.py`, `packaging/Start ExamScan.bat`)**:
  - Added immediate `[1/4]..[4/4]` console progress output and an offline `examscan_loading_<port>.html` splash page that polls `/health` and auto-redirects to `/ui/` when ready (eliminating premature `"Page not found"` tabs during cold VM startup).
- **Persistent Batch History (`app/jobs.py`, `app/main.py`, `frontend/`)**:
  - Added `batch_history` SQLite table in `jobs.db` with `/v2/history` CRUD endpoints (API-key isolated, zero-PII logging).
  - Added **Recent Batches** sidebar on the Home screen to reopen or delete past processed batches.
- **UI & Inspector Refinements (`frontend/index.html`, `frontend/styles.css`, `frontend/app.js`)**:
  - Removed Print Summary, Export Batch PDF, and connection URL/API key Settings modal (`serverStatusBtn` now reflects local server status directly).
  - Made the CO Attainment card compact and collapsible by default (`Show Table` toggle + inline CO1–CO5 mean summary pills).
  - Added **Zoom In / Zoom Out / Fit** (+ scroll-wheel zoom and drag-to-pan) and **Delete Sheet** button inside the Sheet Inspector modal.

## [2.1.1] - 2026-11-28 (W3: Q-Cell Polish, CO Attainment XLSX & Installer)

### Added & Fixed
- **Format A Q-Cell Accuracy (`ocr_v2/cell_reader.py`)**:
  - Guarded trailing `.` half-mark inference with `max_marks` (`'14.'` -> `14.0` instead of `14.5 OUT_OF_RANGE`).
  - Added `+0.` -> `+0.5` inference (`'06.S+0:'` -> `7.0`), flagged `+0` (`INCOMPLETE_EXPRESSION`), preserved `.5` on trailing `+` (`'02.5+'` -> `3.0`), and normalized `\d+\.8[-.]*` tails (`'11.8'`, `'8.8'`, `'11.8-'`).
  - Applied safe lookalike mapping (`O/o->0, S/s->5, I/l/|/L->1, g->9`) before `[A-Za-z]{2,}` rejection (`'SS'`, `'OS'`, `'LO'`, `'og'`, `'oo'`) while keeping printed words rejected.
  - Tightened left border removal scan in `apply_crop_remedy()` from `0.10*w` to `0.04*w`.
- **Teacher Portal & CO Attainment (`frontend/index.html`, `frontend/styles.css`, `frontend/app.js`)**:
  - Raised portrait A4 upload `maxEdge` from `1600` to `2400` and JPEG quality from `0.85` to `0.92`.
  - Matched Inspector sum agreement with backend `.5` rounding (`Math.floor(sum + 0.5)`).
  - Kept `buildResultsCSV()` exact 9-column schema unchanged while adding optional `roll,name,email` roster parsing, live View 3 **Course Outcome (CO) Attainment Summary** (`T`, `L3`, `L2`, `L1`), and zero-dependency pure-JS 2-sheet `.xlsx` export (`Detailed CO Attainment` + `Summary CO Attainment`).
- **Desktop Packaging (`packaging/`) & Cleanup**:
  - Removed unused `models/best.onnx` from `examscan.spec` and added test/experiment modules to `excludes`.
  - Upgraded `desktop_launcher.py` with HTTP `/health` (`engine_name == "v2"`) identity check and `8000-8010` port auto-selection; paired `Start ExamScan.bat` and graceful `/v2/jobs/drain-shutdown` in `Stop ExamScan.bat`.
  - Updated `.gitignore` (`.venv-build/`, `build/`, `dist/`, `share_games_server.py`), `VERSION` (`2.1.1`), manifests, and Inno Setup installer build (`ExamScanSetup-2.1.1.exe`).

## [2.1.0] - 2026-11-27 (W2: Format A Recovery & Pre-Freeze Packaging)

### Fixed (Format A / Shared Pipeline)
- **B1 (`app/config.py`)**: Defaulted `ENABLE_PAGE_LOCALISER` to `false` to prevent accuracy degradation on clean scans.
- **B8 (`configs/formats/format_original.yaml`, `ocr_v2/fields.py`, `ocr_v2/reader.py`, `app/routers_v2.py`)**: Wired YAML `clip_*` thresholds (`clip_edge_min_pixels: 28`, `clip_inner_min_pixels: 32`) and `fallback_subcrop_x_offset_px`, and checked true full-width edge strips in `check_total_clipped()` while keeping `0.995*w` OCR crop — fixing false `TOTAL_CLIPPED` rejections (`page_000004`, `page_000097` no longer silent-clipped) without regressing border-margin digits.
- **P1/P2 (`ocr_v2/reader.py`)**: Allowed parenthesized 2-digit totals followed by trailing stamps (`85-49(54)AP`) in `is_digit_like_total()`, separated bracket/paren tokens with spaces instead of concatenation, added guarded single-digit-match `LHS_RHS_DIFF_RECOVERED` recovery (`needs_review`), and allowed clean sub-crop results to override `LHS_RHS_DIFF_RECOVERED`.
- **B2 (`app/routers_v2.py`)**: Honored configured `crop_pad_pct` (`0.04`) on Format A question-cell crops instead of hardcoded `0.0`.
- **B3 (`app/routers_v2.py`)**: Added smart aligned-image fallback for Format A grand total when unaligned crop returns `None` or `< 10` (`page_000090` recovered).
- **B4 (`configs/formats/format_original.yaml`, `ocr_v2/table.py`)**: Converted Format A `header` search window to normalized fractions (`[0.48, 0.67, 0.70, 0.99]`) and tightened `grand_total` windows (`y2=0.83`) to reject footer false matches.
- **B5 (`ocr_v2/formats.py`)**: Normalized width to 1600 px prior to comb color band check when input width `< 1600`.
- **B6 (`ocr_v2/cell_reader.py`)**: Added middle-dot (`·` -> `.`) and `'l'/'I'/'|'` -> `'1'` normalisation in question-cell parsing.
- **B7 (`ocr_v2/cell_reader.py`)**: Added `dark_ink_ratio < 0.012` foreground ink floor on `0.0` predictions in `check_unreadable_signals()`.

### Added & Changed (Packaging, Offline UI & Versioning)
- **PyInstaller `_MEIPASS` & Writable Data Paths (`app/config.py`, `app/main.py`, `app/routers_v2.py`, `app/manifest_helper.py`, `ocr_v2/*`, `packaging/examscan.spec`)**: Made bundled asset/config/template/model paths `_MEIPASS`-aware, routed uploads/DB/temp writes to `%LOCALAPPDATA%\ExamScan` when frozen, updated offline UI CSP (`img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'`), and added `/` redirect to `/ui/` (when `ENABLE_UI=true`) or `/docs`.
- **Release Versioning & Manifests**: Updated `VERSION` and `Settings.APP_VERSION` to `2.1.0`; regenerated `models/manifest.json`, `experiments/m7b/manifest.json`, and `manifest.json`.
- **Format B Support Policy (`LIMITATIONS.md`, `W1_FAILURE_REPORT.md`)**: Marked Format B (`format_v2`) frozen and documented baseline/post-W2 empirical results.

## [2.1.0-deploy2] - 2026-10-21 (Milestone DEPLOY-2)

### Added
- **Authentication & Role-Based Access Control**:
  - Implemented `app/auth.py` with `X-API-Key` verification header.
  - Hashed API key storage (SHA-256) in SQLite (`api_keys` table); zero plaintext keys stored.
  - Admin-only key management endpoints (`POST /v2/admin/keys`, `GET /v2/admin/keys`, `DELETE /v2/admin/keys/{id}`).
  - Cross-key job isolation: jobs can only be accessed or deleted by their owner or an administrator.
- **Upload Validation & Limits**:
  - Content-type validation (`415 Unsupported Media Type`).
  - Magic-byte verification for JPEG, PNG, WEBP (`422 Unprocessable Content`).
  - File size validation up to 25 MB (`413 Content Too Large`).
  - Dimension and pixel limits: maximum 8000x8000 px and 40 Megapixels (`422 Unprocessable Content`).
  - Corrupt image payload rejection (`422 Unprocessable Content`).
  - Maximum batch file count cap of 200 sheets (`413 Content Too Large`).
  - Per-key sliding-window rate limiting (`429 Too Many Requests`).
  - Per-key active concurrent jobs cap (`429 Too Many Requests`).
- **Privacy & Security**:
  - Zero-PII logging: server logs redact roll numbers, marks, subject codes, and original filenames.
  - Air-gap / offline verification: automated AST static scanner `scripts/scan_outbound_network.py` confirms 0 outbound network calls.
  - Comprehensive privacy guide `docs/PRIVACY.md`.
  - Retention lifecycle management: automatic purge of jobs and files older than `RETENTION_DAYS`.
- **Operations & Observability**:
  - Standardized `/metrics` endpoint exposing request counts, latencies (mean, p95), active queue length, job statuses, and diagnostic flag counts without PII.
  - Request ID tracking middleware injecting `X-Request-ID` across all HTTP responses.
  - SQLite online backup and restore functionality (`app.operations.backup_database` and `restore_database`).
  - Free disk storage pre-check preventing submission when free space < 500 MB.
  - Operations runbook `docs/RUNBOOK.md` and release checklist `docs/RELEASE_CHECKLIST.md`.
  - Unified CI verification script `scripts/run_ci.py` and GitHub Actions workflow `.github/workflows/ci.yml`.

### Changed
- Refactored `app/jobs.py` to enforce authentication, job ownership, and upload validation.
- Updated `Dockerfile` base image to `python:3.13-slim` matching the host Python 3.13.15 runtime.

---

## [2.0.0] - 2026-10-20 (Milestone DEPLOY-1)

### Added
- Asynchronous batch jobs API `/v2/jobs` with SQLite WAL persistence.
- Monotonic progress polling and batch review evaluation.
- Partial sheet detection (`PARTIAL_SHEET` flag).
- Declared subject code support (`subject_code_declared`).
- Dual anchor table detection and CTC margin lookalike disambiguation.
