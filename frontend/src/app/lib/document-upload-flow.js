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

function uploadFileWithProgress(url, file, { fetcher, xhrFactory, onProgress, onUnauthorized }) {
  if (xhrFactory || typeof XMLHttpRequest !== "undefined") {
    return new Promise((resolve, reject) => {
      const xhr = (xhrFactory || (() => new XMLHttpRequest()))();
      xhr.open("PUT", url);
      xhr.withCredentials = true;
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && event.total > 0) {
          onProgress(Math.min(99, Math.floor((event.loaded / event.total) * 100)));
        }
      };
      xhr.onload = () => {
        if (xhr.status === 401 && onUnauthorized) onUnauthorized();
        if (xhr.status >= 200 && xhr.status < 300) return resolve();
        let message = "The private file upload failed. Retry to continue.";
        try {
          const data = JSON.parse(xhr.responseText || "{}");
          if (typeof data?.detail === "string") message = data.detail;
        } catch { /* Keep the fallback. */ }
        reject(new Error(message));
      };
      xhr.onerror = () => reject(new Error("Network interrupted during upload. Retry to continue."));
      xhr.onabort = () => reject(new Error("Upload was interrupted. Retry to continue."));
      xhr.send(file);
    });
  }
  return fetcher(url, {
    method: "PUT", credentials: "include", cache: "no-store",
    headers: { "Content-Type": "application/octet-stream" }, body: file,
  }).then(async (response) => {
    if (response.status === 401 && onUnauthorized) onUnauthorized();
    if (!response.ok) {
      let message = "The private file upload failed. Retry to continue.";
      try {
        const data = await response.json();
        if (typeof data?.detail === "string") message = data.detail;
      } catch { /* Keep the fallback. */ }
      throw new Error(message);
    }
  });
}

async function uploadDocumentFile({ item, tenantId, encounterId, api, fetcher = fetch, xhrFactory, onUploadId, onProgress, onUnauthorized }) {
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
  await uploadFileWithProgress(`${item.apiBase}/v1/tenants/${tenantId}/uploads/${uploadId}/content`, item.file, {
    fetcher, xhrFactory, onProgress, onUnauthorized,
  });
  await api(`/v1/tenants/${tenantId}/uploads/${uploadId}/complete`, { method: "POST" });
  onProgress(100);
  return uploadId;
}

module.exports = {
  createPdfPreview, createImagePreview, replacePdfPreview, revokeDocumentPreview,
  replaceDocumentSelection, removeDocumentSelection, ensureDocumentCanBeReplaced, uploadDocumentFile,
};
