import Link from "next/link";
import { LegalPageLayout, type LegalSection } from "@/app/lib/legal/LegalPageLayout";

const SECTIONS: LegalSection[] = [
  { id: "introduction", title: "1. Introduction and Acceptance" },
  { id: "definitions", title: "2. Definitions" },
  { id: "eligibility", title: "3. Eligibility and Account Registration" },
  { id: "user-responsibilities", title: "4. User Responsibilities" },
  { id: "hospital-responsibilities", title: "5. Hospital and Healthcare Organization Responsibilities" },
  { id: "authorized-access", title: "6. Authorized Access to Patient Information" },
  { id: "uploads", title: "7. Patient Document and Audio Uploads" },
  { id: "acceptable-use", title: "8. Acceptable Use" },
  { id: "prohibited", title: "9. Prohibited Activities" },
  { id: "intellectual-property", title: "10. Intellectual Property" },
  { id: "availability", title: "11. Service Availability and Maintenance" },
  { id: "data-processing", title: "12. Data Processing and Privacy" },
  { id: "ai-limitations", title: "13. AI-Assisted Features and Limitations" },
  { id: "clinical-review", title: "14. Clinical Review and Approval Responsibilities" },
  { id: "suspension", title: "15. Account Suspension and Termination" },
  { id: "liability", title: "16. Limitation of Liability" },
  { id: "indemnification", title: "17. Indemnification" },
  { id: "governing-law", title: "18. Governing Law and Jurisdiction" },
  { id: "changes", title: "19. Changes to These Terms" },
  { id: "contact", title: "20. Contact Information" },
];

export default function TermsPage() {
  return (
    <LegalPageLayout
      title="Terms &amp; Conditions"
      subtitle="Terms governing your use of DISCHARGE-SUMMARY"
      lastUpdated="[PLACEHOLDER: DATE]"
      sections={SECTIONS}
    >
      <section id="introduction" className="legal-section">
        <h2>1. Introduction and Acceptance</h2>
        <p>
          These Terms &amp; Conditions (&quot;Terms&quot;) govern your use of DISCHARGE-SUMMARY, a clinical documentation workspace
          provided by [PLACEHOLDER: COMPANY NAME] (&quot;we,&quot; &quot;us,&quot; or &quot;our&quot;). By accessing or using the application, you agree to
          these Terms.
        </p>
        <p>
          If you do not agree to these Terms, you may not use the application. Using the application after changes to these
          Terms are posted constitutes acceptance of the revised Terms.
        </p>
      </section>

      <section id="definitions" className="legal-section">
        <h2>2. Definitions</h2>
        <dl className="legal-definitions">
          <dt>Application</dt>
          <dd>The DISCHARGE-SUMMARY web application and related services.</dd>
          <dt>User</dt>
          <dd>An individual who creates an account and accesses the Application.</dd>
          <dt>Hospital</dt>
          <dd>A healthcare organization that subscribes to the Application.</dd>
          <dt>Platform Provider</dt>
          <dd>[PLACEHOLDER: COMPANY NAME], the operator of the Application.</dd>
          <dt>Clinical Content</dt>
          <dd>Patient information, documents, audio recordings, and clinical notes entered or uploaded by Users.</dd>
        </dl>
      </section>

      <section id="eligibility" className="legal-section">
        <h2>3. Eligibility and Account Registration</h2>
        <p>
          You must be at least 18 years old and authorized by a Hospital to use the Application. Account creation requires a
          valid email address, username, and password. Accounts may also be created through invitation by a Hospital
          administrator.
        </p>
        <p>
          You are responsible for maintaining the confidentiality of your account credentials and for all activity under your
          account.
        </p>
      </section>

      <section id="user-responsibilities" className="legal-section">
        <h2>4. User Responsibilities</h2>
        <p>
          As a User, you are responsible for:
        </p>
        <ul>
          <li>Providing accurate and complete information when creating an account</li>
          <li>Using the Application only for authorized clinical documentation purposes</li>
          <li>Reviewing and approving all clinical information before finalization</li>
          <li>Complying with applicable laws and Hospital policies</li>
        </ul>
      </section>

      <section id="hospital-responsibilities" className="legal-section">
        <h2>5. Hospital and Healthcare Organization Responsibilities</h2>
        <p>
          The Hospital is responsible for:
        </p>
        <ul>
          <li>Determining which users may access the Application</li>
          <li>Ensuring lawful collection of patient information</li>
          <li>Reviewing and approving clinical information before finalization</li>
          <li>Configuring retention policies for patient data</li>
          <li>Maintaining control over patient medical records</li>
        </ul>
      </section>

      <section id="authorized-access" className="legal-section">
        <h2>6. Authorized Access to Patient Information</h2>
        <p>
          Access to patient information is restricted to Users with active membership in the relevant Hospital workspace.
          Users may only access patient information for which they have been granted permission by the Hospital administrator.
        </p>
        <p>
          You may not access, view, or share patient information outside the scope of your authorization.
        </p>
      </section>

      <section id="uploads" className="legal-section">
        <h2>7. Patient Document and Audio Uploads</h2>
        <p>
          You may upload medical documents (PDF, DOCX, XLSX) and audio recordings to the Application. You represent that you
          have the right to upload such files and that they do not violate the rights of any third party.
        </p>
        <p>
          Uploaded files are stored privately and held for security scanning before being made available for use. Files that
          fail validation or security scanning may be rejected or quarantined.
        </p>
      </section>

      <section id="acceptable-use" className="legal-section">
        <h2>8. Acceptable Use</h2>
        <p>
          You may use the Application only for lawful purposes related to clinical documentation and discharge summary
          preparation. You agree not to:
        </p>
        <ul>
          <li>Use the Application for any unlawful purpose</li>
          <li>Attempt to access information beyond your authorization</li>
          <li>Interfere with the security or integrity of the Application</li>
          <li>Upload malicious software or harmful content</li>
        </ul>
      </section>

      <section id="prohibited" className="legal-section">
        <h2>9. Prohibited Activities</h2>
        <p>
          The following activities are strictly prohibited:
        </p>
        <ul>
          <li>Accessing patient records without authorization</li>
          <li>Sharing account credentials with unauthorized individuals</li>
          <li>Using the Application to diagnose or treat patients without clinical review</li>
          <li>Reverse engineering or attempting to extract source code</li>
        </ul>
      </section>

      <section id="intellectual-property" className="legal-section">
        <h2>10. Intellectual Property</h2>
        <p>
          The Application, including its design, code, and documentation, is owned by [PLACEHOLDER: COMPANY NAME] or its
          licensors. You may not copy, modify, or distribute any part of the Application without permission.
        </p>
        <p>
          Clinical Content uploaded by Users remains the property of the Hospital or the patient, as applicable. The Platform
          Provider does not claim ownership of Clinical Content.
        </p>
      </section>

      <section id="availability" className="legal-section">
        <h2>11. Service Availability and Maintenance</h2>
        <p>
          The Application is provided on an &quot;as available&quot; basis. We do not guarantee uninterrupted access. Scheduled
          maintenance may result in temporary unavailability.
        </p>
      </section>

      <section id="data-processing" className="legal-section">
        <h2>12. Data Processing and Privacy</h2>
        <p>
          Your use of the Application is also governed by our <Link href="/privacy-policy">Privacy Policy</Link>, which
          explains how we collect, use, and protect personal information.
        </p>
      </section>

      <section id="ai-limitations" className="legal-section">
        <h2>13. AI-Assisted Features and Limitations</h2>
        <p>
          The Application may include AI-assisted features to help prepare discharge summary drafts. These features are
          assistive only and do not replace clinical judgment.
        </p>
        <p>
          Outputs generated by AI-assisted features must be reviewed and approved by a qualified healthcare professional before
          being finalized or used in patient care.
        </p>
        <p>
          We do not represent that AI-assisted outputs are clinically accurate, complete, or suitable for any specific patient
          without independent review.
        </p>
      </section>

      <section id="clinical-review" className="legal-section">
        <h2>14. Clinical Review and Approval Responsibilities</h2>
        <p>
          Qualified healthcare professionals remain solely responsible for reviewing and approving all clinical information,
          including discharge summaries, before finalization. The Application is a documentation tool and does not provide
          medical advice.
        </p>
        <p>
          The Platform Provider is not responsible for clinical decisions made based on information entered into or generated
          by the Application.
        </p>
      </section>

      <section id="suspension" className="legal-section">
        <h2>15. Account Suspension and Termination</h2>
        <p>
          We may suspend or terminate accounts that violate these Terms or applicable law. Hospital administrators may suspend
          or remove user memberships within their workspace.
        </p>
        <p>
          Upon termination, your access to the Application and associated data will end, subject to applicable data retention
          requirements.
        </p>
      </section>

      <section id="liability" className="legal-section">
        <h2>16. Limitation of Liability</h2>
        <p>
          To the extent permitted by applicable law, the Platform Provider is not liable for indirect, incidental, or
          consequential damages arising from your use of or inability to use the Application.
        </p>
        <p>
          This limitation does not apply to liability that cannot be excluded or limited under applicable law.
        </p>
      </section>

      <section id="indemnification" className="legal-section">
        <h2>17. Indemnification</h2>
        <p>
          You agree to indemnify and hold harmless the Platform Provider from claims arising from your misuse of the
          Application, violation of these Terms, or unauthorized access to patient information.
        </p>
      </section>

      <section id="governing-law" className="legal-section">
        <h2>18. Governing Law and Jurisdiction</h2>
        <p>
          These Terms are governed by the laws of [PLACEHOLDER: JURISDICTION], without regard to conflict of laws principles.
          Disputes arising under these Terms are subject to the exclusive jurisdiction of the courts of
          [PLACEHOLDER: COURT LOCATION].
        </p>
      </section>

      <section id="changes" className="legal-section">
        <h2>19. Changes to These Terms</h2>
        <p>
          We may update these Terms from time to time. Material changes will be communicated through the Application, and the
          &quot;Last updated&quot; date will be revised. Continued use after changes are posted constitutes acceptance of the revised
          Terms.
        </p>
      </section>

      <section id="contact" className="legal-section">
        <h2>20. Contact Information</h2>
        <p>
          For questions about these Terms, contact [PLACEHOLDER: CONTACT EMAIL].
        </p>
      </section>
    </LegalPageLayout>
  );
}
