/** Longest edge of an uploaded selfie. */
export const SELFIE_UPLOAD_MAX_EDGE = 1600;

interface DecodedImage {
  source: CanvasImageSource;
  width: number;
  height: number;
  close: () => void;
}

/** Decode a photo upright (the camera's rotation flag applied). */
async function decodeImage(file: File): Promise<DecodedImage> {
  if (typeof createImageBitmap === "function") {
    try {
      const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
      return { source: bitmap, width: bitmap.width, height: bitmap.height, close: () => bitmap.close() };
    } catch {
      // Older browsers: fall through to <img>, which also applies rotation.
    }
  }

  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return { source: image, width: image.naturalWidth, height: image.naturalHeight, close: () => {} };
  } finally {
    URL.revokeObjectURL(url);
  }
}

/**
 * Prepares a selfie before upload: at most SELFIE_UPLOAD_MAX_EDGE px on its
 * long edge, re-encoded as JPEG. Re-encoding drops the file's EXIF data
 * (location, device, time), so it is done even for small photos.
 *
 * Throws when the browser cannot read the photo; the original file is never
 * returned, so EXIF data is never uploaded.
 */
export async function resizeImageForUpload(
  file: File,
  maxEdge = SELFIE_UPLOAD_MAX_EDGE,
  quality = 0.9
): Promise<File> {
  const decoded = await decodeImage(file);

  try {
    const scale = Math.min(1, maxEdge / Math.max(decoded.width, decoded.height));
    const width = Math.max(1, Math.round(decoded.width * scale));
    const height = Math.max(1, Math.round(decoded.height * scale));

    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;

    const context = canvas.getContext("2d");
    if (!context) throw new Error("Canvas is not available.");

    context.drawImage(decoded.source, 0, 0, width, height);

    const blob = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob(resolve, "image/jpeg", quality)
    );
    if (!blob) throw new Error("Couldn't encode the photo.");

    return new File([blob], "selfie.jpg", { type: "image/jpeg" });
  } finally {
    decoded.close();
  }
}
