import { LegalPageLayout, type LegalSection } from "@/app/lib/legal/LegalPageLayout";

const SECTIONS: LegalSection[] = [
  { id: "introduction", title: "1. Introduction" },
  { id: "scope", title: "2. Scope of the Policy" },
  { id: "information-collected", title: "3. Information We Collect" },
  { id: "how-we-use", title: "4. How We Use Information" },
  { id: "patient-processing", title: "5. How Patient Information Is Processed" },
  { id: "data-storage", title: "6. Data Storage and Hosting" },
  { id: "third-party", title: "7. Third-Party Service Providers" },
  { id: "data-access", title: "8. Data Access and Permissions" },
  { id: "retention", title: "9. Data Retention" },
  { id: "deletion-correction", title: "10. Data Deletion and Correction Requests" },
  { id: "security", title: "11. Security Safeguards" },
  { id: "breach", title: "12. Data Breach Handling" },
  { id: "cookies", title: "13. Cookies and Similar Technologies" },
  { id: "user-rights", title: "14. User Rights and Grievance Handling" },
  { id: "updates", title: "15. Policy Updates" },
  { id: "contact", title: "16. Contact Information" },
];

export default function PrivacyPolicyPage() {
  return (
    <LegalPageLayout
      title="Privacy Policy"
      subtitle="How we collect, use, and protect your information"
      lastUpdated="[PLACEHOLDER: DATE]"
      sections={SECTIONS}
    >
      <section id="introduction" className="legal-section">
        <h2>1. Introduction</h2>
        <p>
          DISCHARGE-SUMMARY (&quot;we,&quot; &quot;us,&quot; or &quot;our&quot;) operates a clinical documentation workspace that assists hospitals and
          healthcare professionals in preparing discharge summary drafts. This Privacy Policy explains how we collect, use,
          store, and protect personal information when you use our application.
        </p>
        <p>
          This application handles sensitive healthcare-related information. We describe our practices below so that you can
          make informed decisions about your data. Where specific details depend on the business arrangement between a hospital
          and the platform provider, we use clearly identified placeholders.
        </p>
      </section>

      <section id="scope" className="legal-section">
        <h2>2. Scope of the Policy</h2>
        <p>
          This policy applies to all users of the DISCHARGE-SUMMARY application, including hospital administrators, medical
          staff, doctors, and platform administrators. It covers personal information collected through the website, the
          application, and related services.
        </p>
        <p>
          This policy does not govern the clinical content you enter into the application. Patient medical records remain under
          the responsibility and control of the hospital or healthcare organization that creates them.
        </p>
      </section>

      <section id="information-collected" className="legal-section">
        <h2>3. Information We Collect</h2>

        <h3>Account information</h3>
        <p>
          When you create an account, we may collect your email address, username, phone number, and a hashed password. We do
          not store your password in plain text.
        </p>

        <h3>Staff and user information</h3>
        <p>
          We collect information about users who access the application, including name, role, and hospital workspace
          membership. This information is used to manage access and permissions within the application.
        </p>

        <h3>Patient personal information</h3>
        <p>
          Users may enter patient information into the application, including patient name, patient code, phone number, email
          address, and photo. This information is provided by the hospital or healthcare professional using the application.
          DISCHARGE-SUMMARY does not independently collect patient information from patients themselves.
        </p>

        <h3>Medical documents and clinical records</h3>
        <p>
          Users may upload medical documents (PDF, DOCX, XLSX) and related clinical files through the application. These files
          are stored privately and held for security scanning. The content of these documents is not reviewed by the platform
          provider except as required for security scanning or at the direction of the hospital.
        </p>

        <h3>Audio recordings and clinical notes</h3>
        <p>
          Users may record or upload audio recordings and enter clinical notes. These are stored privately and held for
          security scanning. Audio playback is available only to authorized users within the application.
        </p>

        <h3>Technical information and security logs</h3>
        <p>
          We automatically collect technical information such as IP addresses, browser type, access times, and pages visited.
          This information is used for security, fraud prevention, and application maintenance. Audit logs record actions such
          as logins, logouts, and document access, but do not contain the content of patient records.
        </p>
      </section>

      <section id="how-we-use" className="legal-section">
        <h2>4. How We Use Information</h2>
        <p>We use the information we collect to:</p>
        <ul>
          <li>Authenticate users and manage sessions</li>
          <li>Provide access to hospital workspaces and patient records</li>
          <li>Store and retrieve uploaded documents, audio recordings, and clinical notes</li>
          <li>Detect and prevent security threats and unauthorized access</li>
          <li>Maintain audit trails for accountability</li>
          <li>Communicate with users about account security and service updates</li>
        </ul>
        <p>
          We do not use patient medical information, documents, or audio recordings for advertising, marketing, or training
          artificial intelligence models without explicit, separate authorization from the hospital.
        </p>
      </section>

      <section id="patient-processing" className="legal-section">
        <h2>5. How Patient Information Is Processed</h2>
        <p>
          Patient information is entered into the application by authorized hospital staff or healthcare professionals. The
          hospital or healthcare organization remains responsible for the accuracy and lawful collection of that information.
          DISCHARGE-SUMMARY provides the technical infrastructure to store and manage that information but does not determine
          the purposes or means of processing patient clinical data on its own initiative.
        </p>
        <p>
          Depending on the business arrangement between a hospital and the platform provider, either party may act as a data
          controller, data processor, or data fiduciary under applicable law. The specific role is defined by the written
          agreement between the parties, not by this policy alone.
        </p>
      </section>

      <section id="data-storage" className="legal-section">
        <h2>6. Data Storage and Hosting</h2>
        <p>
          Application data is hosted on infrastructure managed by [PLACEHOLDER: HOSTING PROVIDER NAME]. Patient documents,
          audio recordings, and clinical notes are stored in [PLACEHOLDER: STORAGE BUCKET OR SERVICE NAME] with access
          restricted to authorized users of the relevant hospital workspace.
        </p>
        <p>
          We do not claim specific encryption standards, certifications, or compliance with named regulatory frameworks unless
          verified by independent assessment.
        </p>
      </section>

      <section id="third-party" className="legal-section">
        <h2>7. Third-Party Service Providers</h2>
        <p>
          The application may use third-party service providers for infrastructure, authentication, messaging, and email
          delivery. These providers process information only on our behalf and under our instructions.
        </p>
        <p>
          Current service categories include:
        </p>
        <ul>
          <li>Cloud infrastructure and hosting: [PLACEHOLDER: PROVIDER]</li>
          <li>Object storage for documents and audio: [PLACEHOLDER: PROVIDER]</li>
          <li>Email delivery: Resend or SES (provider selected at deployment)</li>
          <li>SMS messaging: AWS SNS or test mode</li>
        </ul>
        <p>
          We do not add advertising trackers, analytics scripts, or marketing cookies to the application without your consent.
        </p>
      </section>

      <section id="data-access" className="legal-section">
        <h2>8. Data Access and Permissions</h2>
        <p>
          Access to patient information is restricted to users with active membership in the relevant hospital workspace.
          Access is enforced at the application level using tenant-scoped queries. Hospital administrators can manage user
          memberships and roles within their workspace.
        </p>
        <p>
          Platform administrators have access to system administration functions but do not access patient clinical content
          except as required for security incident response or with explicit hospital authorization.
        </p>
      </section>

      <section id="retention" className="legal-section">
        <h2>9. Data Retention</h2>
        <p>
          Patient data is retained according to the retention policy configured for each hospital workspace. The default
          retention settings are defined by [PLACEHOLDER: HOSPITAL OR PLATFORM POLICY]. Retention periods may be modified by
          the hospital administrator within the limits of applicable law.
        </p>
        <p>
          Account information is retained while the user account is active. Upon account deletion, personal account
          information is removed or anonymized in accordance with applicable law.
        </p>
      </section>

      <section id="deletion-correction" className="legal-section">
        <h2>10. Data Deletion and Correction Requests</h2>
        <p>
          You may request access to, correction of, or deletion of your personal account information by contacting
          [PLACEHOLDER: CONTACT EMAIL]. For patient medical records, requests should be directed to the hospital or
          healthcare organization that holds the records, as they maintain control over clinical content.
        </p>
        <p>
          We will respond to verifiable requests within the timeframes required by applicable law,           including India&apos;s Digital
          Personal Data Protection Act, 2023, where applicable.
        </p>
      </section>

      <section id="security" className="legal-section">
        <h2>11. Security Safeguards</h2>
        <p>
          We implement access controls, session management, and audit logging to protect information against unauthorized
          access, alteration, or disclosure. Authentication sessions are managed using secure, HttpOnly cookies.
        </p>
        <p>
          All documents and audio files uploaded to the application are held in quarantine and subjected to security scanning
          before being made available for use within the application.
        </p>
        <p>
          We do not claim specific security certifications or compliance with named standards unless verified by independent
          assessment.
        </p>
      </section>

      <section id="breach" className="legal-section">
        <h2>12. Data Breach Handling</h2>
        <p>
          In the event of a confirmed security breach affecting personal information, we will take steps to contain the
          incident, assess the impact, and notify affected users and relevant authorities as required by applicable law.
        </p>
        <p>
          Breach response procedures are documented internally and reviewed periodically.
        </p>
      </section>

      <section id="cookies" className="legal-section">
        <h2>13. Cookies and Similar Technologies</h2>
        <p>
          We use cookies for authentication, session security, and optional analytics.
        </p>
      </section>

      <section id="user-rights" className="legal-section">
        <h2>14. User Rights and Grievance Handling</h2>
        <p>
          Depending on applicable law, you may have the right to access, correct, delete, or withdraw consent for the
          processing of your personal information. To exercise these rights, contact [PLACEHOLDER: CONTACT EMAIL].
        </p>
        <p>
          Grievances related to data processing may be directed to [PLACEHOLDER: GRIEVANCE OFFICER EMAIL]. We will acknowledge
          and respond to grievances within the timeframes required by applicable law.
        </p>
      </section>

      <section id="updates" className="legal-section">
        <h2>15. Policy Updates</h2>
        <p>
          We may update this Privacy Policy from time to time. When we make material changes, we will notify users through the
          application and update the &quot;Last updated&quot; date at the top of this page. Continued use of the application after such
          changes constitutes acceptance of the updated policy.
        </p>
      </section>

      <section id="contact" className="legal-section">
        <h2>16. Contact Information</h2>
        <p>
          For questions about this Privacy Policy or about your personal information, contact:
        </p>
        <ul>
          <li>Email: [PLACEHOLDER: CONTACT EMAIL]</li>
          <li>Data protection inquiries: [PLACEHOLDER: DATA PROTECTION EMAIL]</li>
        </ul>
      </section>
    </LegalPageLayout>
  );
}
