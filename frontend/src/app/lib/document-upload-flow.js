function createPdfPreview(file, urlApi = URL) {
  return file && (file.type === "application/pdf" || file.name?.toLowerCase().endsWith(".pdf"))
    ? urlApi.createObjectURL(file)
    : undefined;
}

function createImagePreview(file, urlApi = URL) {
  const extension = file?.name?.split(".").pop()?.toLowerCase();
  const supportedTypes = ["image/jpeg", "image/png", "image/webp", "image/tiff"];
  const supportedExtensions = ["jpg", "jpeg", "png", "webp", "tif", "tiff"];
  return file && (supportedTypes.includes(file.type) || supportedExtensions.includes(extension))
    ? urlApi.createObjectURL(file)
    : undefined;
}

function revokeDocumentPreview(item, urlApi = URL) {
  if (item && item.previewUrl) urlApi.revokeObjectURL(item.previewUrl);
}

function replacePdfPreview(item, file, urlApi = URL) {
  revokeDocumentPreview(item, urlApi);
  return createPdfPreview(file, urlApi);
}

function replaceDocumentSelection(items, selected) {
  return [...items.filter((item) => item.kind !== "document"), selected];
}

function removeDocumentSelection(items, id) {
  return items.filter((item) => item.id !== id);
}

async function ensureDocumentCanBeReplaced(item, deleteReservation) {
  if (item?.state === "uploading") throw new Error("Wait for the current document upload to finish before replacing it.");
  if (item?.uploadId) await deleteReservation(item.uploadId);
}

async function uploadDocumentFile({ item, tenantId, encounterId, api, fetcher = fetch, onUploadId, onProgress, onUnauthorized }) {
  let uploadId = item.uploadId;
  if (!uploadId) {
    const created = await api(`/v1/tenants/${tenantId}/uploads`, {
      method: "POST",
      body: JSON.stringify({
        content_type: item.contentType,
        size_bytes: item.file.size,
        checksum_sha256: item.checksum,
        encounter_id: encounterId,
        original_filename: item.file.name,
      }),
    });
    uploadId = created.upload_id;
    onUploadId(uploadId);
  }
  const response = await fetcher(`${item.apiBase}/v1/tenants/${tenantId}/uploads/${uploadId}/content`, {
    method: "PUT", credentials: "include", cache: "no-store",
    headers: { "Content-Type": "application/octet-stream" }, body: item.file,
  });
  if (response.status === 401 && onUnauthorized) onUnauthorized();
  if (!response.ok) {
    let message = "The private file upload failed. Retry to continue.";
    try {
      const data = await response.json();
      if (typeof data?.detail === "string") message = data.detail;
    } catch { /* Keep the fallback. */ }
    throw new Error(message);
  }
  onProgress(100);
  await api(`/v1/tenants/${tenantId}/uploads/${uploadId}/complete`, { method: "POST" });
  return uploadId;
}

module.exports = {
  createPdfPreview, createImagePreview, replacePdfPreview, revokeDocumentPreview,
  replaceDocumentSelection, removeDocumentSelection, ensureDocumentCanBeReplaced, uploadDocumentFile,
};
