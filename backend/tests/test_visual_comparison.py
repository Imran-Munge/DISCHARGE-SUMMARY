"""Visual comparison test for discharge summary PDF against reference."""

from __future__ import annotations

import pytest

# Only run if explicitly requested
pytestmark = pytest.mark.skip(reason="Run manually for visual comparison")


class TestVisualComparison:
    """Visual comparison of generated PDF vs reference PDF."""

    def test_generate_sample_pdf_for_comparison(self):
        """Generate a sample PDF matching the reference for visual inspection."""
        from app.services.ai.extraction_schema import PDFTemplateData
        from app.services.pdf_template import create_pdf_template

        # Data matching the reference PDF exactly
        data = PDFTemplateData(
            hospital_name="The Millennium Multispeciality Hospital & Diagnostic Center",
            hospital_address="9, Ulwe, Navi Mumbai, Maharashtra - 410206",
            hospital_phone="9004070463",
            uhid="7026-2027/210108",
            ipd_number="",  # Not in reference
            patient_name="Miss. INSHA ARIF MUNGE",
            address="A 304 ROSE APT PLOT NO 29 SECTOR 29 ULWE",
            age="32",
            gender="Female",
            treating_consultant="DR.KAPIL CHAWARE",
            referring_doctor="DR ANIKET PATIL",
            tpa="Family Health Plan Insurance TPA Limited",
            insurance="",
            admission_date="22-09-2025",
            admission_time="04:41 PM",
            discharge_date="26-09-2025",
            discharge_time="11:04 AM",
            chief_complaints="HIGH GRADE FEVER\nRIGHT EARACHE\nCOUGHING WITH EXPECTORATION\nGEN WEAKNESS WITH ABDOMINAL PAIN",
            condition_at_discharge="PATIENT IS CLINICALLY AND HAEMODYNAMICALLY STABLE",
            diagnosis="ENTERIC FEVER WITH LEUCOCYTOSIS WITH LRTI",
            investigation="ALL NECESSARY INVESTIGATIONS DONE AND ATTACHED WITH FILE",
            treatment_given=[
                {
                    "serial_number": "1",
                    "medicine": "MAGNEX FORTE 1.5GM",
                    "route": "IV",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "2",
                    "medicine": "SINTESSOM 40MG",
                    "route": "IV",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "3",
                    "medicine": "ONDANSETRON 4MG",
                    "route": "IV",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "4",
                    "medicine": "INJ PCM 1GM",
                    "route": "IV",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "5",
                    "medicine": "IV NS/RL + INJ MVI",
                    "route": "IV",
                    "m_qty": "80 ML/HR",
                    "a_qty": "—",
                    "e_qty": "—",
                    "n_qty": "—",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "6",
                    "medicine": "SYP MUCAINE GEL",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "1",
                    "e_qty": "1",
                    "n_qty": "1",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
            ],
            treatment_advised=[
                {
                    "serial_number": "1",
                    "medicine": "SYP MUCAINE GEL 10ML",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "1",
                    "n_qty": "0",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "2",
                    "medicine": "SYP BRONCHOSIP 10ML",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "1",
                    "n_qty": "0",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "3",
                    "medicine": "CLEAR WAX EAR DROP",
                    "route": "EAR",
                    "m_qty": "2",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "—",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "4",
                    "medicine": "TAB.PANTAPRAZOLE",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "BF",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "5",
                    "medicine": "TAB.GUDCEF 200",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "1",
                    "n_qty": "0",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
                {
                    "serial_number": "6",
                    "medicine": "TAB FEXAIR M",
                    "route": "PO",
                    "m_qty": "1",
                    "a_qty": "0",
                    "e_qty": "0",
                    "n_qty": "0",
                    "af_bf": "AF",
                    "duration": "5 Days",
                    "instructions": "",
                },
            ],
            follow_up_date="01-10-2025",
            advice_on_follow_up="F/UP AFTER 5 DAYS IN OPD WITH PRIOR APPOINTMENT",
            investigation_advised_on_fu="—",
            advice_at_discharge="DRINK PLENTY OF WATER\nAVOID OUTSIDE FOOD\nHAVE HEALTHY PROTEIN RICH DIET",
            discharge_summary_finalized_by="DR.KAPIL CHAWARE",
            emergency_instructions="IN CASE OF ANY EMERGENCY PLEASE CONTACT THE HOSPITAL IMMEDIATELY",
            emergency_contact="9004070463",
            hindi_instructions="पानी पिएं, बाहर का खाना न खाएं, स्वस्थ प्रोटीन युक्त आहार लें",
        )

        pdf_bytes = create_pdf_template(data)

        # Save for visual comparison
        output_path = "/tmp/discharge_summary_generated.pdf"
        with open(output_path, 'wb') as f:
            f.write(pdf_bytes)

        print(f"Generated PDF saved to {output_path}")
        print(f"PDF size: {len(pdf_bytes)} bytes")

        # Verify page count
        import pymupdf
        doc = pymupdf.open(output_path)
        assert len(doc) == 3, f"Expected 3 pages, got {len(doc)}"

        # Print text content for each page for manual verification
        for i, page in enumerate(doc):
            print(f"\n{'='*60}")
            print(f"PAGE {i+1}")
            print(f"{'='*60}")
            text = page.get_text('text')
            print(text)

        doc.close()


if __name__ == "__main__":
    test = TestVisualComparison()
    test.test_generate_sample_pdf_for_comparison()