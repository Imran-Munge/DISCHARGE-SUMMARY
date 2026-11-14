const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {
  createPdfPreview, createImagePreview, replacePdfPreview, revokeDocumentPreview,
  replaceDocumentSelection, removeDocumentSelection, ensureDocumentCanBeReplaced, uploadDocumentFile,
} = require("../src/app/lib/document-upload-flow.js");

test("PDF selection creates a local preview URL; replacement and removal revoke the old URL", () => {
  const created = [];
  const revoked = [];
  const urls = {
    createObjectURL(file) { const url = `blob:${file.name}`; created.push(url); return url; },
    revokeObjectURL(url) { revoked.push(url); },
  };
  const first = createPdfPreview({ name: "first.pdf", type: "application/pdf" }, urls);
  const second = replacePdfPreview({ previewUrl: first }, { name: "second.pdf", type: "application/pdf" }, urls);
  revokeDocumentPreview({ previewUrl: second }, urls);
  assert.deepEqual(created, ["blob:first.pdf", "blob:second.pdf"]);
  assert.deepEqual(revoked, created);
  assert.equal(createPdfPreview({ type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" }, urls), undefined);
});

test("supported raster images receive a local preview and unsupported formats do not", () => {
  const created = [];
  const urls = { createObjectURL(file) { const url = `blob:${file.name}`; created.push(url); return url; } };
  assert.equal(createImagePreview({ name: "scan.png", type: "image/png" }, urls), "blob:scan.png");
  assert.equal(createImagePreview({ name: "photo.jpeg", type: "" }, urls), "blob:photo.jpeg");
  assert.equal(createImagePreview({ name: "scan.tiff", type: "image/tiff" }, urls), undefined);
  assert.equal(createImagePreview({ name: "notes.docx", type: "" }, urls), undefined);
  assert.deepEqual(created, ["blob:scan.png", "blob:photo.jpeg"]);
});

test("a second supported document replaces the current selection; remove leaves other queue items alone", () => {
  const first = { id: "first", kind: "document", file: { name: "first.pdf" } };
  const audio = { id: "audio", kind: "audio", file: { name: "note.mp3" } };
  const second = { id: "second", kind: "document", file: { name: "second.docx" } };
  const selection = replaceDocumentSelection([first, audio], second);
  assert.deepEqual(selection.map((item) => item.id), ["audio", "second"]);
  assert.deepEqual(removeDocumentSelection(selection, "second").map((item) => item.id), ["audio"]);
  assert.deepEqual(removeDocumentSelection([second], "second"), []);
});

test("empty and selected states render inside the same dropzone without a second preview card", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  const start = page.indexOf("className={`summary-upload-zone");
  const end = page.indexOf("{documentQueue.some((item) => item.state !== \"uploaded\")", start);
  const dropzone = page.slice(start, end);
  assert.ok(start >= 0 && end > start, "dropzone and upload action should be present");
  // Check for the ternary pattern (may be multiline)
  assert.match(dropzone, /documentQueue\.length === 0\s*\?\s*\(?\s*<div className="summary-upload-empty-state"/);
  assert.match(dropzone, /Drop documents here/);
  assert.match(dropzone, /Browse files/);
  assert.match(dropzone, /summary-selected-document/);
  assert.match(dropzone, /summary-pdf-preview"><iframe/);
  assert.match(dropzone, /summary-document-action-replace/);
  assert.match(dropzone, /refresh-ccw/);
  assert.match(dropzone, /summary-document-action-remove/);
  assert.match(dropzone, /trash-2/);
  assert.doesNotMatch(page.slice(end), /summary-selected-document/, "there must not be another preview card below the dropzone");
});

test("replacing a reserved document deletes only its reservation and blocks replacement while uploading", async () => {
  const deleted = [];
  await ensureDocumentCanBeReplaced({ state: "uploaded", uploadId: "selected-upload" }, async (id) => deleted.push(id));
  assert.deepEqual(deleted, ["selected-upload"]);
  await assert.rejects(ensureDocumentCanBeReplaced({ state: "uploading", uploadId: "busy-upload" }, async () => {}), /Wait for the current document upload/);
});

test("PDF preview styles constrain width and height and clip viewer overflow", () => {
  const css = fs.readFileSync(path.join(__dirname, "../src/app/globals.css"), "utf8");
  const container = css.match(/\.summary-pdf-preview \{([^}]*)\}/)?.[1] || "";
  const viewer = css.match(/\.summary-pdf-preview iframe \{([^}]*)\}/)?.[1] || "";
  assert.match(container, /max-width:\s*100%/);
  assert.match(container, /max-height:\s*280px/);
  assert.match(container, /overflow:\s*hidden/);
  assert.match(viewer, /width:\s*100%/);
  assert.match(viewer, /height:\s*100%/);
});

test("upload success reserves, uploads, then completes", async () => {
  const calls = [];
  const item = { file: { name: "note.pdf", size: 12 }, contentType: "application/pdf", checksum: "hash", apiBase: "https://api.test" };
  const id = await uploadDocumentFile({
    item, tenantId: "tenant", encounterId: "encounter",
    api: async (path, init) => { calls.push([path, init]); return { upload_id: "upload-id" }; },
    fetcher: async (url, init) => { calls.push([url, init]); return { ok: true, status: 200 }; },
    onUploadId() {}, onProgress() {},
  });
  assert.equal(id, "upload-id");
  assert.equal(calls.length, 3);
  assert.match(calls[1][0], /\/upload-id\/content$/);
  assert.equal(calls[1][1].method, "PUT");
  assert.match(calls[2][0], /\/upload-id\/complete$/);
});

test("failed upload keeps the reservation so retry does not create a duplicate", async () => {
  let reservationCount = 0;
  let uploadedId;
  let fail = true;
  const item = { file: { name: "note.pdf", size: 12 }, contentType: "application/pdf", checksum: "hash", apiBase: "https://api.test" };
  const options = {
    item, tenantId: "tenant", encounterId: "encounter",
    api: async (path, init) => {
      if (init?.method === "POST" && path.endsWith("/uploads")) reservationCount += 1;
      return { upload_id: "upload-id" };
    },
    fetcher: async () => fail ? { ok: false, status: 503, json: async () => ({ detail: "Storage unavailable" }) } : { ok: true, status: 200 },
    onUploadId(id) { uploadedId = id; }, onProgress() {},
  };
  await assert.rejects(uploadDocumentFile(options), /Storage unavailable/);
  assert.equal(uploadedId, "upload-id");
  fail = false;
  await uploadDocumentFile({ ...options, item: { ...item, uploadId: uploadedId } });
  assert.equal(reservationCount, 1);
});

test("queued audio files have preview URLs for local playback", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Check that addFiles creates previewUrl for audio
  assert.match(page, /const previewUrl = createAudioPreview\(file\);/);
  // ES6 shorthand property syntax
  assert.match(page, /previewUrl\s*[,:]/);
  assert.match(page, /function createAudioPreview\(file: File\): string/);
});

test("audio playback uses per-file audio elements with cleanup", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Check audio element management
  assert.match(page, /audioElementsRef\.current\.forEach/);
  assert.match(page, /function getAudioElement/);
  assert.match(page, /function handleAudioPlay/);
  assert.match(page, /function handleAudioEnded/);
  assert.match(page, /function handleAudioError/);
  // Check cleanup on unmount
  assert.match(page, /audioElementsRef\.current\.forEach\(\(audioEl\) => \{/);
  assert.match(page, /audioEl\.pause\(\);/);
  assert.match(page, /audioEl\.src = "";/);
  assert.match(page, /audioElementsRef\.current\.clear\(\);/);
});

test("uploaded audio uses authenticated download endpoint", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Check that uploaded audio uses the private download endpoint
  assert.match(page, /\/v1\/tenants\/\$\{encounter\.tenant_id\}\/uploads\/\$\{upload\.upload_id\}\/download/);
});

test("audio player UI has accessible controls and red remove action", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Check for accessible play button
  assert.match(page, /className="audio-play-button"/);
  assert.match(page, /aria-label=\{isPlaying \? `Pause/);
  assert.match(page, /aria-pressed=\{isPlaying\}/);
  assert.match(page, /name=\{isPlaying \? "pause" : "play"\}/);
  // Check for status badge for unavailable audio
  assert.match(page, /audio-playback-unavailable/);
  assert.match(page, /shield-alert/);
  // Check for accessible red remove button
  assert.match(page, /className="summary-remove-audio"/);
  assert.match(page, /aria-label=\{`Remove audio: \$\{/);
});

test("recorded audio creates a local preview URL for immediate playback", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Check that browser recorded audio creates a local previewUrl
  assert.match(page, /recorder\.onstop = \(\) => \{[\s\S]*?const previewUrl = createAudioPreview\(file\);/);
});

test("audio removal presents confirmation dialog before deleting and handles failure safely", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Check confirmation dialog state & triggers
  assert.match(page, /openConfirmRemoveAudio/);
  assert.match(page, /closeConfirmRemoveAudio/);
  assert.match(page, /confirmRemoveAudio/);
  // Dialog content assertions
  assert.match(page, /Remove this audio recording\?/);
  assert.match(page, /This audio file will be removed from this encounter/);
  assert.match(page, /Remove audio/);
  // Error handling assertion
  assert.match(page, /showErrorToast\(error instanceof Error \? error\.message : "Audio could not be removed\."\)/);
  // Clean up playback state on confirm deletion
  assert.match(page, /if \(playingAudioId === confirmAudioId\) setPlayingAudioId\(null\);/);
});

test("trash button opens confirmation dialog and confirm removes item for both queued and uploaded audio", () => {
  const page = fs.readFileSync(path.join(__dirname, "../src/app/create-summary/page.tsx"), "utf8");
  // Check trash button wired to openConfirmRemoveAudio for uploaded audio
  assert.match(page, /audioUploads\.map\(\(upload\) => \{[\s\S]*?onClick=\{\(\) => openConfirmRemoveAudio\(upload\.upload_id, "uploaded"\)\}/);
  // Check trash button wired for queued audio
  assert.match(page, /audioQueue\.map\(\(item\) => \{[\s\S]*?onClick=\{\(\) => openConfirmRemoveAudio\(item\.id, "queued"\)\}/);
  // Dialog shows filename for both types (ternary: queued ? queuedFiles.find : audioUploads.find)
  assert.match(page, /confirmAudioType === "queued"[\s\S]*?queuedFiles\.find\(\(q\) => q\.id === confirmAudioId\)\?\.file\.name/);
  assert.match(page, /audioUploads\.find\(\(u\) => u\.upload_id === confirmAudioId\)\?\.original_filename/);
  // Confirmation removes queued via deleteQueuedReservation + discardQueuedLocally
  assert.match(page, /confirmAudioType === "queued"[\s\S]*?await deleteQueuedReservation\(item\)[\s\S]*?discardQueuedLocally\(confirmAudioId\)/);
  // Confirmation removes uploaded via requestNoContent + storedUploads filter + audioElements cleanup
  assert.match(page, /requestNoContent\(`\/v1\/tenants\/\$\{encounter\.tenant_id\}\/uploads\/\$\{confirmAudioId\}`/);
  assert.match(page, /audioElementsRef\.current\.delete\(confirmAudioId\)/);
  assert.match(page, /setStoredUploads\(\(current\) => current\.filter\(\(upload\) => upload\.upload_id !== confirmAudioId\)\)/);
});

test("audio row CSS defines readable typography, increased padding, and 44px touch targets", () => {
  const css = fs.readFileSync(path.join(__dirname, "../src/app/globals.css"), "utf8");
  assert.match(css, /\.summary-audio-row\s*\{[^}]*padding:\s*16px 18px;/);
  assert.match(css, /\.audio-play-button\s*\{[^}]*width:\s*44px;\s*height:\s*44px;/);
  assert.match(css, /\.summary-remove-audio\s*\{[^}]*width:\s*44px;\s*height:\s*44px;/);
  assert.match(css, /\.summary-remove-audio\s*\{[^}]*background:\s*#fff5f3;/);
  assert.match(css, /\.summary-remove-audio\s*\{[^}]*color:\s*#b53a2e;/);
  assert.match(css, /\.audio-player-info strong\s*\{[^}]*font-size:\s*15px;/);
  assert.match(css, /\.audio-player-meta small\s*\{[^}]*font-size:\s*13px;/);
  assert.match(css, /\.summary-file-status\s*\{[^}]*font-size:\s*13px;/);
});
