import unittest
from uuid import uuid4

from app.services.ai.contracts import EncounterContext
from app.services.ai.providers import MockDischargeSummaryProvider


class AIProviderContractTests(unittest.TestCase):
    def test_mock_provider_never_claims_to_generate_clinical_content(self):
        context = EncounterContext(
            tenant_id=uuid4(),
            encounter_id=uuid4(),
            patient_id=uuid4(),
            encounter_number="ENC-TEST",
            template_type="standard",
            clinical_notes="Synthetic test note",
        )
        result = MockDischargeSummaryProvider().generate(context)
        self.assertEqual(result.provider, "mock")
        self.assertEqual(result.draft.status, "mock")
        self.assertTrue(result.draft.requires_clinician_review)
        self.assertEqual(result.draft.sections, {})
        self.assertTrue(result.draft.global_warnings)


if __name__ == "__main__":
    unittest.main()
