"""Repeatable local PDF/DOCX generation benchmark using synthetic finalized data.

Run from ``backend`` with:
    PYTHONPATH=. .venv/bin/python scripts/benchmark_document_generation.py --runs 5

This intentionally uses an in-memory SQLite fixture and never contacts R2.
"""

from __future__ import annotations

import argparse
import json
import resource
import statistics
import sys
import time
from pathlib import Path

import pymupdf
from sqlalchemy.orm import Session

TESTS_DIR = Path(__file__).resolve().parents[1] / "tests"
sys.path.insert(0, str(TESTS_DIR))

from app.models import Encounter, Patient  # noqa: E402
from app.services.ai.extraction_schema import PDFTemplateData  # noqa: E402
from app.services.pdf import generate_discharge_summary_docx  # noqa: E402
from app.services.pdf_template import create_pdf_template  # noqa: E402
from test_word_download import TestWordDownloadRegression  # noqa: E402


def _timed_runs(function, runs: int) -> tuple[list[float], bytes]:
    timings: list[float] = []
    output = b""
    for _ in range(runs):
        started_at = time.perf_counter()
        output = function()
        timings.append(time.perf_counter() - started_at)
    return timings, output


def _summary(timings: list[float], output_bytes: int) -> dict[str, float | int]:
    return {
        "runs": len(timings),
        "mean_seconds": round(statistics.mean(timings), 4),
        "median_seconds": round(statistics.median(timings), 4),
        "output_bytes": output_bytes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be at least 1")

    asset_dir = Path(__file__).resolve().parents[1] / "app" / "static" / "images"
    data = PDFTemplateData(
        hospital_name="Synthetic Benchmark Hospital",
        hospital_address="9, Ulwe, Navi Mumbai, Maharashtra - 410206",
        hospital_logo=(asset_dir / "hospital_logo.png").read_bytes(),
        hospital_emblem=(asset_dir / "hospital_emblem.png").read_bytes(),
        patient_name="Synthetic Patient",
        diagnosis="Synthetic benchmark diagnosis",
        clinical_history="Synthetic clinical history.",
        treatment_given=[{"medicine": "Test medicine", "m_qty": "1", "duration": "5 days"}],
        treatment_advised=[{"medicine": "Test medicine", "m_qty": "1", "duration": "5 days"}],
    )
    pdf_timings, pdf_bytes = _timed_runs(lambda: create_pdf_template(data), args.runs)
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf:
        pdf_pages = len(pdf)

    fixture = TestWordDownloadRegression()
    fixture.setUp()
    try:
        with Session(fixture.engine) as db:
            _, _, _, encounter, _, draft, _, _ = fixture._create_workspace(
                db, "Synthetic Benchmark Hospital", "finalized"
            )
            from unittest.mock import patch

            with patch.object(
                Encounter,
                "patient",
                property(lambda item: db.get(Patient, item.patient_id)),
                create=True,
            ):
                docx_timings, docx_bytes = _timed_runs(
                    lambda: generate_discharge_summary_docx(
                        db_session=db, encounter=encounter, draft_version=draft
                    ),
                    args.runs,
                )
    finally:
        fixture.tearDown()

    print(json.dumps({
        "input": "synthetic finalized summary; in-memory SQLite; local hospital assets",
        "r2_access": False,
        "pdf_generation": {**_summary(pdf_timings, len(pdf_bytes)), "pages": pdf_pages},
        "docx_generation": _summary(docx_timings, len(docx_bytes)),
        "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }, indent=2))


if __name__ == "__main__":
    main()
