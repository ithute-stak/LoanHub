// Read only small slices. Document contents stay in this tab until submission.
const formats = {
  pdf: { mime: "application/pdf", start: "%PDF-", end: "%%EOF" },
  jpg: { mime: "image/jpeg", start: "\xff\xd8\xff", end: "\xff\xd9" },
  png: { mime: "image/png", start: "\x89PNG\r\n\x1a\n", end: "IEND\xaeB\x60\x82" },
};

export async function registrationFileError(file: File): Promise<string | null> {
  if (!file.size || file.size > 25 * 1024 * 1024) return "Choose a non-empty file up to 25 MB.";
  const suffix = file.name.toLowerCase().match(/\.(pdf|jpe?g|png)$/)?.[1];
  if (!suffix) return "Choose a PDF, JPG or PNG.";
  const format = formats[suffix === "pdf" ? "pdf" : suffix === "png" ? "png" : "jpg"];
  if (file.type && file.type !== "application/octet-stream" && file.type !== format.mime) {
    return "The file type does not match its extension.";
  }
  try {
    const read = async (slice: Blob) => String.fromCharCode(...new Uint8Array(await slice.arrayBuffer()));
    const [header, tail] = await Promise.all([read(file.slice(0, 8)), read(file.slice(-1024))]);
    if (!header.startsWith(format.start)) return "The contents do not match the file extension.";
    if (!tail.includes(format.end)) return "This file appears incomplete. Choose another copy.";
    return null;
  } catch {
    return "This file could not be read. Select it again.";
  }
}
