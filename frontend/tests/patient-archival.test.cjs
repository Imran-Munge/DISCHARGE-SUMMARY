const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const page = fs.readFileSync(path.join(__dirname, "../src/app/patients/page.tsx"), "utf8");

test("patient directory uses archive and restore APIs with immediate local list updates", () => {
  assert.match(page, /\/v1\/patients\/archived/);
  assert.match(page, /\$\{API\}\/v1\/patients\/\$\{patient\.id\}\/\$\{action\}/);
  assert.match(page, /setPatients\(current => current\.filter\(item => item\.id !== updated\.id\)\)/);
  assert.match(page, /setArchivedPatients\(current => \[updated/);
  assert.match(page, /setPatients\(current => \[updated/);
  assert.match(page, /archiveBusyRef\.current/);
});

test("archive and restore require confirmation, expose destructive action and retain history", () => {
  assert.match(page, /className="danger patient-archive-menu-action"[\s\S]*?Remove patient/);
  assert.match(page, /role="dialog" aria-modal="true" aria-labelledby="patient-archive-title"/);
  assert.match(page, /medical history, encounters, documents, summaries and audit history will be retained/);
  assert.match(page, /Cancel/);
  assert.match(page, /Remove patient/);
  assert.match(page, /Restore patient/);
});

test("archived patient cards do not offer new encounters", () => {
  assert.ok(page.includes('!showArchived && <Link href={"/create-summary?patient_id=" + patient.id}'));
  assert.match(page, /Archived records are retained and cannot be used to start new encounters/);
});
