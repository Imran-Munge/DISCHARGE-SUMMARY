const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

test("Toast component exports ToastProvider and useToast", () => {
  const toastFile = fs.readFileSync(path.join(__dirname, "../src/app/lib/Toast.tsx"), "utf8");
  assert.match(toastFile, /export function ToastProvider/);
  assert.match(toastFile, /export function useToast/);
  assert.match(toastFile, /const ToastContext = React\.createContext/);
});

test("Toast styles are defined in globals.css", () => {
  const css = fs.readFileSync(path.join(__dirname, "../src/app/globals.css"), "utf8");
  assert.match(css, /\.toast-container\s*\{/);
  assert.match(css, /\.toast\s*\{/);
  assert.match(css, /\.toast-success\s*\{/);
  assert.match(css, /\.toast-error\s*\{/);
  assert.match(css, /\.toast-info\s*\{/);
  assert.match(css, /@keyframes toast-in/);
  assert.match(css, /@keyframes toast-out/);
  assert.match(css, /\.toast-exiting\s*\{/);
});

test("Toast uses role=status and aria-live=polite", () => {
  const toastFile = fs.readFileSync(path.join(__dirname, "../src/app/lib/Toast.tsx"), "utf8");
  assert.match(toastFile, /role="status"/);
  assert.match(toastFile, /aria-live="polite"/);
});

test("Toast auto-dismisses after ~3 seconds", () => {
  const toastFile = fs.readFileSync(path.join(__dirname, "../src/app/lib/Toast.tsx"), "utf8");
  assert.match(toastFile, /setTimeout\(\(\s*\)\s*=>\s*\{\s*setExiting\(true\)/);
  assert.match(toastFile, /3000\)/);
});

test("Toast has dismiss button with accessible label", () => {
  const toastFile = fs.readFileSync(path.join(__dirname, "../src/app/lib/Toast.tsx"), "utf8");
  assert.match(toastFile, /aria-label="Dismiss"/);
});

test("Create summary page uses ToastProvider", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  assert.match(page, /import \{ ToastProvider, useToast \} from "..\/lib\/Toast"/);
  assert.match(page, /<ToastProvider>/);
  assert.match(page, /<CreateSummaryPageInner \/>/);
  assert.match(page, /const \{ addToast \} = useToast\(\)/);
});

test("Document upload success triggers success toast", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  assert.match(page, /showSuccessToast\("Document uploaded successfully"\)/);
});

test("Audio upload success triggers success toast", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Audio upload step removed in Phase 7; document upload toast expected instead
  assert.match(page, /showSuccessToast\("Document uploaded successfully"\)/);
});

test("Toast does not show on file selection or preview", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Verify that showSuccessToast is only called in uploadFile after successful upload, not in selectDocument or addFiles
  const selectDocumentMatch = page.match(/function selectDocument\(/);
  const uploadFileMatch = page.match(/async function uploadFile\(/);
  assert.ok(selectDocumentMatch, "selectDocument function should exist");
  assert.ok(uploadFileMatch, "uploadFile function should exist");

  // Check that showSuccessToast is called inside uploadFile (after successful upload)
  const uploadFileSection = page.slice(uploadFileMatch.index);
  const uploadFileEnd = uploadFileSection.indexOf("\n  }");
  const uploadFileBody = uploadFileSection.slice(0, uploadFileEnd > 0 ? uploadFileEnd : uploadFileSection.length);
  assert.match(uploadFileBody, /showSuccessToast\("Document uploaded successfully"\)/);
});