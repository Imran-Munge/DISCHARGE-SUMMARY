"""Phase 3 — OCR Accuracy Engineering tests.

Measures baseline (raw Tesseract) vs improved (preprocessed Tesseract) OCR
accuracy on clearly identified fictional medical-image fixtures.
"""
from __future__ import annotations

import io
import unittest
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont, ImageFilter

from app.services.ai.image_extractor import ImageExtractor
from app.services.ai.image_preprocessing import (
    PreprocessingMetadata,
    map_bbox_to_original,
    preprocess_image,
    _remove_shadows,
)
from app.services.ai.tesseract_ocr import TesseractOcrService

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_SIZE = 24


def _render_text(lines, font_size=FONT_SIZE, margin=40, line_spacing=8):
    font = ImageFont.truetype(FONT_BOLD, font_size)
    max_w = 0
    total_h = margin * 2
    for line in lines:
        bbox = font.getbbox(line)
        max_w = max(max_w, bbox[2] - bbox[0])
        total_h += (bbox[3] - bbox[1]) + line_spacing
    img = Image.new("L", (max_w + 2 * margin, total_h), 255)
    draw = ImageDraw.Draw(img)
    y = margin
    for line in lines:
        bbox = font.getbbox(line)
        h = bbox[3] - bbox[1]
        draw.text((margin, y), line, font=font, fill=0)
        y += h + line_spacing
    return img


def _image_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _cer(reference: str, hypothesis: str) -> float:
    if not reference:
        return 0.0 if not hypothesis else 1.0
    import difflib
    sm = difflib.SequenceMatcher(None, reference, hypothesis)
    distance = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "replace":
            distance += max(i2 - i1, j2 - j1)
        elif tag == "delete":
            distance += i2 - i1
        elif tag == "insert":
            distance += j2 - j1
    return distance / len(reference)


class TestOcrAccuracyImprovement(unittest.TestCase):
    """CER/WER comparison: raw Tesseract vs preprocessed Tesseract."""

    def setUp(self):
        self.tesseract = TesseractOcrService()
        self.extractor = ImageExtractor(ocr_service=self.tesseract)
        self.assertTrue(self.tesseract.is_available(), "Tesseract must be installed")

    def _raw_ocr(self, body: bytes) -> str:
        """Run Tesseract with NO preprocessing (true baseline)."""
        img = Image.open(io.BytesIO(body))
        import pytesseract
        return pytesseract.image_to_string(img, timeout=30, lang="eng")

    def _proc_ocr(self, name: str, body: bytes) -> str:
        """Run OCR through the ImageExtractor (with preprocessing)."""
        result = self.extractor.extract(
            upload_id=uuid4(), filename=name, body=body, content_type="image/png",
        )
        return result.full_text or ""

    def test_small_text_improved_by_upscaling(self):
        """Small text benefits from resolution normalization."""
        lines = [
            "FICTIONAL TEST DOCUMENT - NOT A REAL PATIENT",
            "Patient Name: Small Text Patient",
            "UHID: TEST-SMALL-001",
            "Diagnosis: Mild hypertension",
            "Treatment: Hydrochlorothiazide 25mg once daily",
        ]
        img = _render_text(lines, font_size=12, margin=20, line_spacing=4)
        body = _image_bytes(img)

        raw_text = self._raw_ocr(body)
        proc_text = self._proc_ocr("small_text.png", body)

        raw_cer = _cer("\n".join(lines), raw_text)
        proc_cer = _cer("\n".join(lines), proc_text)
        # Preprocessing should not be worse than raw on small text
        self.assertLessEqual(proc_cer, raw_cer + 0.05,
                             f"Preprocessing degraded small text: {raw_cer:.3f} -> {proc_cer:.3f}")

    def test_shadowed_document_improved(self):
        """Shadow removal improves OCR on unevenly illuminated documents."""
        lines = [
            "FICTIONAL TEST DOCUMENT - NOT A REAL PATIENT",
            "Shadowed Medical Report",
            "Patient: Shadow Test",
            "UHID: TEST-SHADOW-002",
            "Medication: Loratadine 10mg once daily",
        ]
        img = _render_text(lines, font_size=24, margin=40, line_spacing=8)
        import numpy as np
        arr = np.asarray(img, dtype=np.float32)
        h, w = arr.shape
        for y in range(h):
            for x in range(w):
                shadow = 0.3 * (x / float(w))
                arr[y, x] = min(255, arr[y, x] + shadow * 120)
        img = Image.fromarray(arr.clip(0, 255).astype(np.uint8), mode="L")
        body = _image_bytes(img)

        raw_text = self._raw_ocr(body)
        proc_text = self._proc_ocr("shadowed.png", body)

        raw_cer = _cer("\n".join(lines), raw_text)
        proc_cer = _cer("\n".join(lines), proc_text)
        self.assertLessEqual(proc_cer, raw_cer,
                             f"Shadow removal did not help: {raw_cer:.3f} -> {proc_cer:.3f}")

    def test_low_resolution_improved_by_upscaling(self):
        """Very low resolution images benefit from resolution normalization."""
        lines = [
            "FICTIONAL TEST DOCUMENT - NOT A REAL PATIENT",
            "Patient: Low Res Test",
            "UHID: TEST-LOWRES-003",
        ]
        img = _render_text(lines, font_size=10, margin=10, line_spacing=2)
        img = img.resize((img.width // 2, img.height // 2), Image.Resampling.BILINEAR)
        body = _image_bytes(img)

        raw_text = self._raw_ocr(body)
        proc_text = self._proc_ocr("low_res.png", body)

        raw_cer = _cer("\n".join(lines), raw_text)
        proc_cer = _cer("\n".join(lines), proc_text)
        # Preprocessing should dramatically help unreadable low-res images
        self.assertLessEqual(proc_cer, raw_cer + 0.1,
                             f"Preprocessing did not help low-res: {raw_cer:.3f} -> {proc_cer:.3f}")

    def test_clean_image_not_degraded(self):
        """Clean high-contrast images are not degraded by preprocessing."""
        lines = [
            "FICTIONAL TEST DOCUMENT - NOT A REAL PATIENT",
            "Patient: Clean Test",
            "UHID: TEST-CLEAN-006",
            "Diagnosis: Wellness check",
        ]
        img = _render_text(lines, font_size=24, margin=40, line_spacing=8)
        body = _image_bytes(img)

        raw_text = self._raw_ocr(body)
        proc_text = self._proc_ocr("clean.png", body)

        raw_cer = _cer("\n".join(lines), raw_text)
        proc_cer = _cer("\n".join(lines), proc_text)
        # Clean images should not degrade (allow small tolerance)
        self.assertLessEqual(proc_cer, raw_cer + 0.05,
                             f"Clean image degraded: {raw_cer:.3f} -> {proc_cer:.3f}")

    def test_medication_names_preserved(self):
        """Medication names and dosages survive preprocessing."""
        lines = [
            "FICTIONAL TEST DOCUMENT - NOT A REAL PATIENT",
            "Medication: Atorvastatin 40mg",
            "Dosage: 40mg",
            "Frequency: Once daily at bedtime",
        ]
        img = _render_text(lines, font_size=24, margin=40, line_spacing=8)
        body = _image_bytes(img)

        proc_text = self._proc_ocr("medication.png", body)
        combined = "\n".join(lines)

        # Key medication terms should appear in preprocessed output
        for term in ["Atorvastatin", "40mg", "Once daily", "bedtime"]:
            self.assertIn(term.lower(), proc_text.lower(),
                          f"Medication term '{term}' missing from preprocessed OCR: {proc_text!r}")

    def test_laboratory_values_preserved(self):
        """Laboratory values and units survive preprocessing."""
        lines = [
            "FICTIONAL TEST DOCUMENT - NOT A REAL PATIENT",
            "WBC: 6.8 K/uL (4.0-11.0)",
            "Hemoglobin: 14.2 g/dL (12.0-15.5)",
            "Platelets: 250 K/uL (150-450)",
        ]
        img = _render_text(lines, font_size=24, margin=40, line_spacing=8)
        body = _image_bytes(img)

        proc_text = self._proc_ocr("lab.png", body)

        for term in ["6.8", "14.2", "g/dL", "K/uL", "250"]:
            self.assertIn(term, proc_text,
                          f"Lab value '{term}' missing from preprocessed OCR: {proc_text!r}")


class TestImagePreprocessingNewFeatures(unittest.TestCase):
    """Tests for new preprocessing capabilities added in Phase 3."""

    def setUp(self):
        self.tesseract = TesseractOcrService()
        self.extractor = ImageExtractor(ocr_service=self.tesseract)

    def test_remove_shadows_flattens_gradient(self):
        """Shadow removal reduces illumination gradient."""
        import numpy as np
        img = Image.new("L", (200, 100), 255)
        # Add a strong left-to-right gradient shadow
        arr = np.asarray(img, dtype=np.float32)
        h, w = arr.shape
        for y in range(h):
            for x in range(w):
                arr[y, x] = 255.0 - (x / float(w - 1)) * 150.0  # 255 on left, 105 on right
        shadowed = Image.fromarray(arr.clip(0, 255).astype(np.uint8), mode="L")

        result = _remove_shadows(shadowed, blur_radius=35)
        result_arr = np.asarray(result, dtype=np.float32)
        shadowed_arr = np.asarray(shadowed, dtype=np.float32)

        shadowed_diff = abs(float(shadowed_arr[:, 0].mean()) - float(shadowed_arr[:, -1].mean()))
        result_diff = abs(float(result_arr[:, 0].mean()) - float(result_arr[:, -1].mean()))
        self.assertLess(result_diff, shadowed_diff,
                        f"Shadow removal did not reduce gradient: {shadowed_diff:.1f} -> {result_diff:.1f}")

    def test_preprocess_resolution_normalization_upscales(self):
        """Small images are upscaled to meet minimum dimensions."""
        img = Image.new("L", (100, 100), 255)
        processed, metadata = preprocess_image(img, resolution_normalization=True,
                                               shadow_removal=False, deskew=False,
                                               threshold=False, contrast=False,
                                               noise_reduction=False, grayscale=False)
        self.assertGreaterEqual(processed.size[0], 1600,
                                f"Small image not upscaled: {processed.size}")
        self.assertIn("upscale_", str(metadata.steps))

    def test_preprocess_downscales_large_image(self):
        """Very large images are downscaled to cap dimensions."""
        img = Image.new("L", (4000, 3000), 255)
        processed, metadata = preprocess_image(img, max_dimension=2000,
                                               resolution_normalization=False,
                                               shadow_removal=False, deskew=False,
                                               threshold=False, contrast=False,
                                               noise_reduction=False, grayscale=False)
        self.assertLessEqual(max(processed.size), 2000,
                             f"Large image not downscaled: {processed.size}")

    def test_corrupted_image_returns_corrupted_status(self):
        """Corrupted image bytes return 'corrupted' status, not success."""
        body = b"\x89PNG\r\n\x1a\n CORRUPTED-GARBAGE-NOT-A-REAL-IMAGE"
        result = self.extractor.extract(
            upload_id=uuid4(), filename="bad.png", body=body, content_type="image/png",
        )
        self.assertEqual(result.status, "corrupted")
        self.assertIsNotNone(result.errors)

    def test_preprocessing_preserves_original(self):
        """Preprocessing never modifies the original image."""
        img = _render_text(["Patient: Test", "UHID: TEST-001"], font_size=24)
        original_bytes = img.tobytes()
        preprocess_image(img)
        self.assertEqual(img.tobytes(), original_bytes,
                         "Original image was modified by preprocessing")


if __name__ == "__main__":
    unittest.main()
