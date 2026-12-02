"""
app.jobs: Asynchronous Jobs API implementation for high-throughput batch processing.
- Multi-sheet background processing with thread-safe worker pool.
- SQLite-backed state persistence (WAL mode) with atomic updates.
- Role-based access control and job ownership enforcement.
- Per-key concurrent job caps and rate limiting.
- Zero-PII logging: no roll numbers, marks, subject codes, or original filenames in logs.
- Automatic server restart recovery (marks interrupted jobs as failed).
- Batch review analysis on completion (duplicates, ROLL_OUTLIER, subject code consensus).
"""

import os
import json
import uuid
import shutil
import sqlite3
import logging
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Body, File, UploadFile, Form, HTTPException, Depends, Request, status
from fastapi.responses import JSONResponse

from app.config import settings
from app.auth import KeyInfo, get_current_key, require_admin
from app.validators import (
    validate_content_type,
    validate_magic_bytes,
    validate_file_size,
    validate_image_dimensions_and_decode,
    validate_batch_file_count,
    rate_limiter,
)
from app.operations import check_free_disk
from app.metrics import metrics
from app.routers_v2 import get_pipeline, process_sheet_bytes, ALLOWED_EXTENSIONS
from ocr_v2.batch import BatchSubjectCodeConsensus
from ocr_v2.review import BatchReviewManager

logger = logging.getLogger("api.jobs")
router = APIRouter(prefix="/v2/jobs", tags=["Jobs API"])
history_router = APIRouter(prefix="/v2/history", tags=["Batch History"])

PROJECT_ROOT = Path(__file__).resolve().parent.parent
JOBS_DIR = Path(settings.UPLOAD_DIR)
JOBS_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(settings.DB_PATH)


class JobStore:
    def __init__(self, db_path: Path, storage_dir: Path):
        self.db_path = db_path
        self.storage_dir = storage_dir
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._is_shutting_down = False
        self._init_db()

    def initiate_shutdown(self):
        """Initiates application-level graceful shutdown: refuses new uploads and terminates workers cleanly."""
        self._is_shutting_down = True
        logger.info("Application drain/shutdown initiated: new jobs will be refused (503).")

    def reset_shutdown(self):
        """Resets shutdown state (used for testing)."""
        self._is_shutting_down = False

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self):
        with self._get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    key_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_sheets INTEGER NOT NULL,
                    processed_sheets INTEGER DEFAULT 0,
                    progress REAL DEFAULT 0.0,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    error TEXT,
                    upload_dir TEXT NOT NULL,
                    meta_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS batch_history (
                    batch_id TEXT PRIMARY KEY,
                    key_id TEXT NOT NULL,
                    exam_name TEXT NOT NULL,
                    subject_code TEXT NOT NULL,
                    sheet_count INTEGER NOT NULL,
                    ok_count INTEGER DEFAULT 0,
                    review_count INTEGER DEFAULT 0,
                    verified_count INTEGER DEFAULT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(batch_history)")
            hist_cols = {row[1] for row in cursor.fetchall()}
            if "verified_count" not in hist_cols:
                conn.execute("ALTER TABLE batch_history ADD COLUMN verified_count INTEGER DEFAULT NULL")
            conn.commit()

    def get_job_dir(self, job_id: str) -> Path:
        return self.storage_dir / job_id

    def list_active_count(self) -> int:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'processing')")
            return cursor.fetchone()[0]

    def count_active_jobs_for_key(self, key_id: str) -> int:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM jobs WHERE key_id = ? AND status IN ('queued', 'processing')", (key_id,))
            return cursor.fetchone()[0]

    def recover_interrupted_jobs(self):
        """Marks any job interrupted by a server restart as failed."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE jobs 
                SET status = 'failed', 
                    error = 'SERVER_RESTARTED_DURING_EXECUTION',
                    completed_at = ?
                WHERE status IN ('queued', 'processing')
                """,
                (now_iso,),
            )
            recovered = cursor.rowcount
            conn.commit()
            if recovered > 0:
                logger.info(f"Startup recovery: marked {recovered} interrupted jobs as failed.")

    def create_job(
        self,
        key_id: str,
        files_data: List[tuple],
        subject_code_declared: Optional[str] = None,
        extract_total_marks: bool = True,
        extract_question_marks: bool = True,
        roster: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        # Check graceful shutdown drain
        if self._is_shutting_down:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Service Unavailable: Server is shutting down.",
                headers={"Retry-After": "30"},
            )

        # Enforce global queue limit
        active_count = self.list_active_count()
        if active_count >= settings.MAX_QUEUED_JOBS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Job queue is full ({active_count}/{settings.MAX_QUEUED_JOBS} active jobs). Please retry later.",
                headers={"Retry-After": "10"},
            )

        job_id = f"job_{uuid.uuid4().hex[:16]}"
        job_folder = self.get_job_dir(job_id)
        job_folder.mkdir(parents=True, exist_ok=True)

        saved_files = []
        for idx, (orig_filename, content) in enumerate(files_data):
            ext = Path(orig_filename).suffix.lower()
            safe_name = f"sheet_{idx:04d}{ext}"
            file_path = job_folder / safe_name
            file_path.write_bytes(content)
            saved_files.append((safe_name, str(file_path)))

        now_iso = datetime.now(timezone.utc).isoformat()
        meta = {
            "job_id": job_id,
            "key_id": key_id,
            "status": "queued",
            "total_sheets": len(saved_files),
            "processed_sheets": 0,
            "progress": 0.0,
            "created_at": now_iso,
            "completed_at": None,
            "error": None,
            "subject_code_declared": subject_code_declared,
            "extract_total_marks": extract_total_marks,
            "extract_question_marks": extract_question_marks,
            "roster": roster or [],
            "files": saved_files,
        }

        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO jobs 
                (job_id, key_id, status, total_sheets, processed_sheets, progress, created_at, upload_dir, meta_json)
                VALUES (?, ?, ?, ?, 0, 0.0, ?, ?, ?)
                """,
                (job_id, key_id, "queued", len(saved_files), now_iso, str(job_folder), json.dumps(meta)),
            )
            conn.commit()

        # Launch background processing
        threading.Thread(
            target=self._run_job_worker,
            args=(job_id,),
            daemon=True,
        ).start()

        logger.info(f"Enqueued job '{job_id}' ({len(saved_files)} sheets) for key_id='{key_id}'.")
        return {
            "job_id": job_id,
            "status": "queued",
            "total_sheets": len(saved_files),
            "status_url": f"/v2/jobs/{job_id}",
            "created_at": now_iso,
        }

    def _run_job_worker(self, job_id: str):
        job_folder = self.get_job_dir(job_id)
        results_file = job_folder / "results.json"

        # Read job metadata
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT meta_json FROM jobs WHERE job_id = ?", (job_id,))
            row = cursor.fetchone()
            if not row:
                return
            meta = json.loads(row[0])

            conn.execute("UPDATE jobs SET status = 'processing' WHERE job_id = ?", (job_id,))
            conn.commit()

        try:
            pipeline = get_pipeline()
            results = []
            total = meta["total_sheets"]
            last_progress = 0.0

            for idx, (safe_filename, file_path_str) in enumerate(meta["files"]):
                # Check if server shutdown was initiated
                if self._is_shutting_down:
                    logger.info(f"Shutdown requested; marking job '{job_id}' as failed/aborted.")
                    now_iso = datetime.now(timezone.utc).isoformat()
                    with self._get_connection() as conn:
                        conn.execute(
                            """
                            UPDATE jobs 
                            SET status = 'failed', error = 'SERVER_SHUTTING_DOWN', completed_at = ?
                            WHERE job_id = ?
                            """,
                            (now_iso, job_id),
                        )
                        conn.commit()
                    return

                # Check if job was deleted mid-run
                if not job_folder.exists():
                    logger.info(f"Job '{job_id}' directory removed; aborting worker execution.")
                    return

                content = Path(file_path_str).read_bytes()
                sheet_res = process_sheet_bytes(
                    content,
                    safe_filename,
                    pipeline,
                    extract_total_marks=meta.get("extract_total_marks", True),
                    extract_question_marks=meta.get("extract_question_marks", True),
                    subject_code_declared=meta.get("subject_code_declared"),
                )
                results.append(sheet_res)

                # Monotonic progress calculation
                curr_progress = min(1.0, max(last_progress, round((idx + 1) / float(total), 4)))
                last_progress = curr_progress

                # Record metrics for diagnostic flags
                flags = sheet_res.get("all_flags") or []
                metrics.record_flags_batch(flags)

                with self._get_connection() as conn:
                    conn.execute(
                        """
                        UPDATE jobs 
                        SET processed_sheets = ?, progress = ? 
                        WHERE job_id = ?
                        """,
                        (idx + 1, curr_progress, job_id),
                    )
                    conn.commit()

            # Mark complete
            completed_iso = datetime.now(timezone.utc).isoformat()
            meta["status"] = "completed"
            meta["progress"] = 1.0
            meta["completed_at"] = completed_iso

            with open(results_file, "w", encoding="utf-8") as fp:
                json.dump(results, fp, indent=2)

            with self._get_connection() as conn:
                conn.execute(
                    """
                    UPDATE jobs 
                    SET status = 'completed', progress = 1.0, completed_at = ?, meta_json = ?
                    WHERE job_id = ?
                    """,
                    (completed_iso, json.dumps(meta), job_id),
                )
                conn.commit()

            logger.info(f"Completed processing job '{job_id}' ({total} sheets processed).")

        except Exception as e:
            logger.error(f"Error processing job '{job_id}': {e}", exc_info=True)
            failed_iso = datetime.now(timezone.utc).isoformat()
            with self._get_connection() as conn:
                conn.execute(
                    """
                    UPDATE jobs 
                    SET status = 'failed', error = ?, completed_at = ?
                    WHERE job_id = ?
                    """,
                    (str(e), failed_iso, job_id),
                )
                conn.commit()

    def get_job_status(self, job_id: str, caller_key: KeyInfo) -> Dict[str, Any]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT job_id, key_id, status, total_sheets, processed_sheets, progress, created_at, completed_at, error, meta_json
                FROM jobs WHERE job_id = ?
                """,
                (job_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")

            owner_key = row[1]
            if caller_key.role != "admin" and caller_key.key_id != owner_key:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: job owned by another key.")

            # Load any partial results available so far
            job_folder = self.get_job_dir(job_id)
            results_file = job_folder / "results.json"
            partial_results = []
            if results_file.exists():
                try:
                    partial_results = json.loads(results_file.read_text(encoding="utf-8"))
                except Exception:
                    pass

            return {
                "job_id": row[0],
                "status": row[2],
                "total_sheets": row[3],
                "processed_sheets": row[4],
                "progress": row[5],
                "created_at": row[6],
                "completed_at": row[7],
                "error": row[8],
                "sheets_available": len(partial_results),
            }

    def get_job_results(self, job_id: str, caller_key: KeyInfo) -> Dict[str, Any]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT job_id, key_id, status, meta_json FROM jobs WHERE job_id = ?",
                (job_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")

            owner_key = row[1]
            if caller_key.role != "admin" and caller_key.key_id != owner_key:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: job owned by another key.")

            job_status = row[2]
            meta = json.loads(row[3]) if row[3] else {}

        if job_status != "completed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Job '{job_id}' is not yet completed (current status: {job_status}).",
            )

        job_dir = self.get_job_dir(job_id)
        results_file = job_dir / "results.json"
        if not results_file.exists():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Results file not found.")

        results = json.loads(results_file.read_text(encoding="utf-8"))

        # Batch-level review
        review_mgr = BatchReviewManager()
        roster_list = meta.get("roster", [])
        batch_review = review_mgr.evaluate_batch(results, roster=roster_list)

        # Subject code consensus
        consensus_eval = BatchSubjectCodeConsensus()
        consensus_records = []
        for idx, r in enumerate(results):
            s_code = None
            if isinstance(r.get("subject_code"), dict):
                s_code = r["subject_code"].get("matched_code") or r["subject_code"].get("value")
            consensus_records.append({
                "sheet_name": r.get("filename", f"sheet_{idx}"),
                "matched_code": s_code,
                "fields": {
                    "subject_code": {
                        "parsed_value": s_code,
                        "raw_text": r.get("subject_code", {}).get("raw_text", "") if isinstance(r.get("subject_code"), dict) else "",
                        "confidence": r.get("subject_code", {}).get("confidence", 0.0) if isinstance(r.get("subject_code"), dict) else 0.0,
                    }
                }
            })
        consensus_res = consensus_eval.compute_consensus(
            consensus_records,
            subject_code_declared=meta.get("subject_code_declared"),
        )

        return {
            "job_id": job_id,
            "status": "completed",
            "total_sheets": len(results),
            "results": results,
            "review": {
                "flagged_sheets": batch_review.flagged_sheets,
                "rescan_count": batch_review.rescan_count,
                "duplicate_enrolments": batch_review.duplicate_enrolments,
                "missing_from_batch": batch_review.missing_from_batch,
                "subject_code_consensus": {
                    "consensus_code": consensus_res.consensus_code,
                    "agreement_ratio": consensus_res.agreement_ratio,
                    "status": consensus_res.status,
                    "vote_counts": consensus_res.vote_counts,
                },
            },
        }

    def delete_job(self, job_id: str, caller_key: KeyInfo) -> Dict[str, Any]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT key_id, upload_dir FROM jobs WHERE job_id = ?", (job_id,))
            row = cursor.fetchone()
            if not row:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")

            owner_key = row[0]
            upload_dir = row[1]
            if caller_key.role != "admin" and caller_key.key_id != owner_key:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: job owned by another key.")

            conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))
            conn.commit()

        # Delete physical artifacts
        if upload_dir and Path(upload_dir).exists():
            shutil.rmtree(upload_dir, ignore_errors=True)

        logger.info(f"Deleted job '{job_id}' and wiped storage directory.")
        return {"job_id": job_id, "deleted": True}

    def save_history_batch(self, key_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Persists or updates a UI processed batch snapshot inside SQLite batch_history."""
        now_iso = datetime.now(timezone.utc).isoformat()
        batch_id = str(payload.get("batch_id") or "").strip() or f"batch_{uuid.uuid4().hex[:12]}"
        exam_name = str(payload.get("exam_name") or "Exam Batch").strip()
        subject_code = str(payload.get("subject_code") or "").strip().upper()
        sheets = payload.get("sheets") if isinstance(payload.get("sheets"), list) else []
        sheet_count = len(sheets)
        rescan_count = sum(1 for s in sheets if s.get("rescan_recommended"))
        check_count = sum(1 for s in sheets if not s.get("rescan_recommended") and s.get("needs_review") and not s.get("is_confirmed"))
        review_count = rescan_count + check_count
        ok_count = max(0, sheet_count - review_count)
        verified_count = sum(
            1
            for s in sheets
            if not s.get("rescan_recommended")
            and not s.get("needs_review")
            and (
                bool(s.get("verified_by_user"))
                if s.get("verified_by_user") is not None
                else bool(s.get("is_confirmed"))
            )
        )
        alright_count = max(0, ok_count - verified_count)

        stored_payload = dict(payload)
        stored_payload["batch_id"] = batch_id
        stored_payload["exam_name"] = exam_name
        stored_payload["subject_code"] = subject_code
        payload_str = json.dumps(stored_payload, ensure_ascii=False)

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT key_id, created_at FROM batch_history WHERE batch_id = ?", (batch_id,))
            existing = cursor.fetchone()
            if existing:
                if existing[0] != key_id:
                    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: batch owned by another key.")
                created_at = existing[1]
            else:
                created_at = now_iso

            conn.execute(
                """
                INSERT OR REPLACE INTO batch_history
                (batch_id, key_id, exam_name, subject_code, sheet_count, ok_count, review_count, verified_count, created_at, updated_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (batch_id, key_id, exam_name, subject_code, sheet_count, ok_count, review_count, verified_count, created_at, now_iso, payload_str),
            )
            conn.commit()

        logger.info(f"Saved batch history '{batch_id}' ({sheet_count} sheets).")
        return {
            "batch_id": batch_id,
            "exam_name": exam_name,
            "subject_code": subject_code,
            "sheet_count": sheet_count,
            "ok_count": ok_count,
            "verified_count": verified_count,
            "alright_count": alright_count,
            "review_count": review_count,
            "created_at": created_at,
            "updated_at": now_iso,
        }

    def list_history_batches(
        self,
        caller_key: KeyInfo,
        limit: int = 50,
        query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        q_norm = str(query or "").strip().lower()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            sql = (
                "SELECT batch_id, exam_name, subject_code, sheet_count, ok_count, review_count, "
                "verified_count, created_at, updated_at, length(payload_json) FROM batch_history"
            )
            clauses: List[str] = []
            params: List[Any] = []
            if caller_key.role != "admin":
                clauses.append("key_id = ?")
                params.append(caller_key.key_id)
            if q_norm:
                like_q = f"%{q_norm}%"
                clauses.append("(lower(exam_name) LIKE ? OR lower(subject_code) LIKE ? OR lower(batch_id) LIKE ?)")
                params.extend([like_q, like_q, like_q])
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            sql += " ORDER BY updated_at DESC LIMIT ?"
            params.append(limit)
            cursor.execute(sql, tuple(params))
            rows = cursor.fetchall()
        results: List[Dict[str, Any]] = []
        for r in rows:
            ok_val = r[4]
            ver_val = r[6] if r[6] is not None else ok_val
            alr_val = max(0, ok_val - ver_val)
            results.append(
                {
                    "batch_id": r[0],
                    "exam_name": r[1],
                    "subject_code": r[2],
                    "sheet_count": r[3],
                    "ok_count": ok_val,
                    "verified_count": ver_val,
                    "alright_count": alr_val,
                    "review_count": r[5],
                    "created_at": r[7],
                    "updated_at": r[8],
                    "payload_kb": max(1, round((r[9] or 0) / 1024)),
                }
            )
        return results

    def get_history_batch(self, batch_id: str, caller_key: KeyInfo) -> Dict[str, Any]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT key_id, payload_json, created_at, updated_at FROM batch_history WHERE batch_id = ?",
                (batch_id,),
            )
            row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Batch '{batch_id}' not found.")
        if caller_key.role != "admin" and caller_key.key_id != row[0]:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: batch owned by another key.")
        data = json.loads(row[1])
        data["created_at"] = row[2]
        data["updated_at"] = row[3]
        return data

    def rename_history_batch(self, batch_id: str, exam_name: str, caller_key: KeyInfo) -> Dict[str, Any]:
        clean_name = str(exam_name or "").strip()
        if not clean_name:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="exam_name must not be empty.")
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT key_id, payload_json FROM batch_history WHERE batch_id = ?", (batch_id,))
            row = cursor.fetchone()
            if not row:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Batch '{batch_id}' not found.")
            if caller_key.role != "admin" and caller_key.key_id != row[0]:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: batch owned by another key.")
            payload = json.loads(row[1])
            payload["exam_name"] = clean_name
            conn.execute(
                "UPDATE batch_history SET exam_name = ?, updated_at = ?, payload_json = ? WHERE batch_id = ?",
                (clean_name, now_iso, json.dumps(payload, ensure_ascii=False), batch_id),
            )
            conn.commit()
        return {"batch_id": batch_id, "exam_name": clean_name, "updated_at": now_iso}

    def prune_history_previews(self, caller_key: KeyInfo, older_than_days: int = 30) -> Dict[str, Any]:
        """Strips base64 preview images from old batches while preserving numeric marks & rosters."""
        days = max(0, int(older_than_days))
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        pruned_batches = 0
        stripped_previews = 0
        bytes_saved = 0

        with self._get_connection() as conn:
            cursor = conn.cursor()
            if caller_key.role == "admin":
                cursor.execute("SELECT batch_id, updated_at, payload_json FROM batch_history")
            else:
                cursor.execute(
                    "SELECT batch_id, updated_at, payload_json FROM batch_history WHERE key_id = ?",
                    (caller_key.key_id,),
                )
            rows = cursor.fetchall()

            for b_id, upd_str, p_json in rows:
                if days > 0:
                    try:
                        upd_dt = datetime.fromisoformat(str(upd_str).replace("Z", "+00:00"))
                        if upd_dt.tzinfo is None:
                            upd_dt = upd_dt.replace(tzinfo=timezone.utc)
                        if upd_dt > cutoff:
                            continue
                    except Exception:
                        continue

                payload = json.loads(p_json)
                sheets = payload.get("sheets")
                if not isinstance(sheets, list):
                    continue
                changed = False
                for s in sheets:
                    if isinstance(s, dict):
                        turl = s.get("thumbUrl")
                        if isinstance(turl, str) and turl.startswith("data:"):
                            bytes_saved += len(turl)
                            s["thumbUrl"] = ""
                            stripped_previews += 1
                            changed = True
                if changed:
                    new_json = json.dumps(payload, ensure_ascii=False)
                    conn.execute(
                        "UPDATE batch_history SET payload_json = ? WHERE batch_id = ?",
                        (new_json, b_id),
                    )
                    pruned_batches += 1
            conn.commit()
            if pruned_batches > 0:
                conn.isolation_level = None
                conn.execute("VACUUM")

        return {
            "pruned_batches": pruned_batches,
            "stripped_previews": stripped_previews,
            "reclaimed_kb": round(bytes_saved / 1024, 1),
        }

    def delete_history_batch(self, batch_id: str, caller_key: KeyInfo) -> Dict[str, Any]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT key_id FROM batch_history WHERE batch_id = ?", (batch_id,))
            row = cursor.fetchone()
            if not row:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Batch '{batch_id}' not found.")
            if caller_key.role != "admin" and caller_key.key_id != row[0]:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: batch owned by another key.")
            conn.execute("DELETE FROM batch_history WHERE batch_id = ?", (batch_id,))
            conn.commit()
        logger.info(f"Deleted batch history '{batch_id}'.")
        return {"batch_id": batch_id, "deleted": True}


job_store = JobStore(DB_PATH, JOBS_DIR)


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def submit_job(
    files: List[UploadFile] = File(...),
    subject_code_declared: Optional[str] = Form(None),
    extract_total_marks: bool = Form(True),
    extract_question_marks: bool = Form(True),
    roster: Optional[str] = Form(None),  # Comma-separated or JSON list
    current_key: KeyInfo = Depends(get_current_key),
):
    """Enqueues an asynchronous multi-sheet processing job (authenticated)."""
    # 1. Rate limit check
    rate_limiter.check_rate_limit(current_key.key_id, current_key.rate_limit_rpm)

    # 2. Check per-key active job quota
    active_key_jobs = job_store.count_active_jobs_for_key(current_key.key_id)
    if active_key_jobs >= current_key.max_concurrent_jobs:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Concurrent job limit exceeded for this API key ({active_key_jobs}/{current_key.max_concurrent_jobs} active).",
            headers={"Retry-After": "10"},
        )

    # 3. Check free disk space
    has_space, free_mb = check_free_disk(min_free_mb=500)
    if not has_space:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Server storage full: only {free_mb} MB available.",
        )

    # 4. Validate file count
    validate_batch_file_count(len(files))

    # 5. Read and validate each file payload
    files_data = []
    for f in files:
        validate_content_type(f.content_type, f.filename or "unknown.jpg")
        content = await f.read()
        validate_file_size(len(content), f.filename or "unknown.jpg")
        validate_magic_bytes(content, f.filename or "unknown.jpg")
        validate_image_dimensions_and_decode(content, f.filename or "unknown.jpg")
        files_data.append((f.filename or "sheet.jpg", content))

    # Parse optional roster
    parsed_roster = []
    if roster:
        try:
            if roster.strip().startswith("["):
                parsed_roster = json.loads(roster)
            else:
                parsed_roster = [r.strip() for r in roster.split(",") if r.strip()]
        except Exception:
            parsed_roster = [r.strip() for r in roster.split(",") if r.strip()]

    return job_store.create_job(
        key_id=current_key.key_id,
        files_data=files_data,
        subject_code_declared=subject_code_declared,
        extract_total_marks=extract_total_marks,
        extract_question_marks=extract_question_marks,
        roster=parsed_roster,
    )


@router.get("/{job_id}")
async def get_job(job_id: str, current_key: KeyInfo = Depends(get_current_key)):
    """Retrieves current job status, total sheets, processed count, and progress."""
    return job_store.get_job_status(job_id, current_key)


@router.get("/{job_id}/results")
async def get_results(job_id: str, current_key: KeyInfo = Depends(get_current_key)):
    """Retrieves full extraction results and batch review for a completed job."""
    return job_store.get_job_results(job_id, current_key)


@router.delete("/{job_id}")
async def cancel_or_delete_job(job_id: str, current_key: KeyInfo = Depends(get_current_key)):
    """Cancels and purges a job and its outputs."""
    return job_store.delete_job(job_id, current_key)


@router.post("/drain-shutdown", summary="Initiate graceful server shutdown and worker drain", tags=["Operations"])
async def trigger_drain_shutdown(current_key: KeyInfo = Depends(require_admin)):
    """Initiates application-level drain: in-flight jobs abort cleanly, new uploads return 503."""
    job_store.initiate_shutdown()
    return {"status": "shutting_down", "message": "Server drain initiated. New uploads will be refused (503)."}


@history_router.get("")
async def list_batch_history(
    q: Optional[str] = None,
    limit: int = 50,
    current_key: KeyInfo = Depends(get_current_key),
):
    """Lists saved processed batches for the Recent Batches sidebar, with optional search filter."""
    return {"batches": job_store.list_history_batches(current_key, limit=limit, query=q)}


@history_router.post("")
async def save_batch_history(payload: Dict[str, Any] = Body(...), current_key: KeyInfo = Depends(get_current_key)):
    """Saves or updates a processed batch snapshot in SQLite."""
    return job_store.save_history_batch(current_key.key_id, payload)


@history_router.post("/prune-previews")
async def prune_batch_history_previews(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    current_key: KeyInfo = Depends(get_current_key),
):
    """Strips cached preview blobs from old batches to reclaim SQLite disk space."""
    days = int((payload or {}).get("older_than_days", 30))
    return job_store.prune_history_previews(current_key, older_than_days=days)


@history_router.get("/{batch_id}")
async def get_batch_history(batch_id: str, current_key: KeyInfo = Depends(get_current_key)):
    """Loads a saved processed batch for review."""
    return job_store.get_history_batch(batch_id, current_key)


@history_router.patch("/{batch_id}")
async def rename_batch_history(
    batch_id: str,
    payload: Dict[str, Any] = Body(...),
    current_key: KeyInfo = Depends(get_current_key),
):
    """Renames a saved batch in SQLite history."""
    return job_store.rename_history_batch(batch_id, payload.get("exam_name", ""), current_key)


@history_router.delete("/{batch_id}")
async def delete_batch_history(batch_id: str, current_key: KeyInfo = Depends(get_current_key)):
    """Deletes a saved processed batch from history."""
    return job_store.delete_history_batch(batch_id, current_key)
