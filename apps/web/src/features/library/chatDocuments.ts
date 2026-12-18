export const CSV_MIME = "text/csv";
export const XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
export const CHAT_DOCUMENT_MAX_BYTES = 8 * 1024 * 1024;

export function chatDocumentFormat(name: string) {
  return /^.+\.(docx|xlsx|csv)$/i.exec(name)?.[1]?.toLowerCase();
}

export function chatDocumentMaxBytes(name: string) {
  return chatDocumentFormat(name) === "csv" ? 64 * 1024 : CHAT_DOCUMENT_MAX_BYTES;
}

export function chatDocumentSizeError(name: string) {
  const format = chatDocumentFormat(name);
  if (format === "csv") return "errors.read.csvLimit";
  return format === "xlsx"
    ? "errors.read.xlsxLimit"
    : "errors.upload.docxSize";
}
