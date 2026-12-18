export const images = ".jpg,.jpeg,.png,.webp";
export const cloudFiles = images + ",.mp4,.mp3,.m4a,.aac,.amr,.ogg,.opus,.pdf";

export function kindOf(file: File) {
  const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  if (!cloudFiles.split(",").includes(ext)) return null;
  if (images.split(",").includes(ext)) return "image";
  if (ext === ".pdf") return "document";
  if (ext === ".mp4") return "video";
  return "audio";
}

export function validateAttachment(file: File, cloud: boolean) {
  const kind = kindOf(file);
  if (!kind || (!cloud && kind !== "image")) {
    return cloud
      ? "Elige JPG, PNG, WebP, MP4, MP3, M4A, AAC, AMR, OGG Opus o PDF."
      : "Selecciona una imagen JPG, PNG o WebP.";
  }
  const limit = !cloud ? 8 : kind === "image" ? 5 : 16;
  if (!file.size) return "El archivo está vacío.";
  if (file.size > limit * 1024 * 1024) return `El archivo supera los ${limit} MB.`;
  return "";
}
