/*
 * Pure helpers for the photo upload (no DOM, no Home Assistant):
 * date of a photo from its EXIF data and plausibility hints for the
 * recognised readings.  Tested with `node --test tests/js`.
 */

const TAG_DATETIME = 0x0132;
const TAG_EXIF_IFD = 0x8769;
const TAG_DATETIME_ORIGINAL = 0x9003;
const TAG_DATETIME_DIGITIZED = 0x9004;

/** "2026:11:02 17:35:30" -> "2026-11-02" (null if not a valid date). */
export const exifDateToIso = (text) => {
  const match = /^(\d{4}):(\d{2}):(\d{2})/.exec(String(text || "").trim());
  if (!match) return null;
  const [, y, m, d] = match.map(Number);
  if (y < 1990 || m < 1 || m > 12 || d < 1 || d > 31) return null;
  const date = new Date(Date.UTC(y, m - 1, d));
  if (date.getUTCMonth() !== m - 1) return null;
  return `${match[1]}-${match[2]}-${match[3]}`;
};

/** Read the IFD entries of a TIFF block: Map tag -> {type, count, valueOffset}. */
const readIfd = (view, tiffStart, offset, little) => {
  const entries = new Map();
  const start = tiffStart + offset;
  if (start + 2 > view.byteLength) return entries;
  const count = view.getUint16(start, little);
  for (let i = 0; i < count; i++) {
    const entry = start + 2 + i * 12;
    if (entry + 12 > view.byteLength) break;
    entries.set(view.getUint16(entry, little), {
      type: view.getUint16(entry + 2, little),
      count: view.getUint32(entry + 4, little),
      valueOffset: view.getUint32(entry + 8, little),
      inline: entry + 8,
    });
  }
  return entries;
};

const readAscii = (view, tiffStart, entry) => {
  if (!entry || entry.type !== 2) return null;
  const start = entry.count <= 4 ? entry.inline : tiffStart + entry.valueOffset;
  let text = "";
  for (let i = 0; i < entry.count && start + i < view.byteLength; i++) {
    const code = view.getUint8(start + i);
    if (code === 0) break;
    text += String.fromCharCode(code);
  }
  return text;
};

/**
 * Date the photo was taken (EXIF DateTimeOriginal, else DateTimeDigitized,
 * else DateTime) of a JPEG file as "YYYY-MM-DD", null if there is none.
 * Must be read from the original file: drawing on a canvas removes EXIF.
 */
export const exifDate = (buffer) => {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (view.byteLength < 4 || view.getUint16(0) !== 0xffd8) return null; // no JPEG
  let pos = 2;
  while (pos + 4 <= view.byteLength) {
    if (view.getUint8(pos) !== 0xff) return null;
    const marker = view.getUint8(pos + 1);
    if (marker === 0xda || marker === 0xd9) return null; // image data / end: no EXIF
    const length = view.getUint16(pos + 2);
    const isExif =
      marker === 0xe1 &&
      pos + 10 <= view.byteLength &&
      String.fromCharCode(...bytes.subarray(pos + 4, pos + 8)) === "Exif";
    if (isExif) {
      const tiff = pos + 10;
      if (tiff + 8 > view.byteLength) return null;
      const order = view.getUint16(tiff);
      if (order !== 0x4949 && order !== 0x4d4d) return null;
      const little = order === 0x4949;
      const ifd0 = readIfd(view, tiff, view.getUint32(tiff + 4, little), little);
      const exifPointer = ifd0.get(TAG_EXIF_IFD);
      const exifIfd = exifPointer ? readIfd(view, tiff, exifPointer.valueOffset, little) : new Map();
      for (const entry of [
        exifIfd.get(TAG_DATETIME_ORIGINAL),
        exifIfd.get(TAG_DATETIME_DIGITIZED),
        ifd0.get(TAG_DATETIME),
      ]) {
        const iso = exifDateToIso(readAscii(view, tiff, entry));
        if (iso) return iso;
      }
      return null;
    }
    pos += 2 + length;
  }
  return null;
};

/** Local calendar date of a timestamp (ms) as "YYYY-MM-DD". */
export const localIsoDate = (ms) => {
  const d = new Date(ms);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
};

/**
 * Date of a reading from a photo: EXIF date, else the file's lastModified,
 * else today.  Dates in the future are replaced by today.
 */
export const photoDate = ({ exif = null, lastModified = null, today }) => {
  let result = { date: today, source: "today" };
  if (exif) result = { date: exif, source: "exif" };
  else if (lastModified) result = { date: localIsoDate(lastModified), source: "file" };
  if (result.date > today) result = { date: today, source: "today" };
  return result;
};

/** Daily consumption more than this factor above or below the average is unusual. */
export const UNUSUAL_FACTOR = 3;

const daysBetween = (a, b) => Math.round((Date.parse(b) - Date.parse(a)) / 86400000);

/**
 * Hints for the rows of the photo overview.
 *
 * rows: [{meter_id, date, value, include}]
 * readings: stored readings [{id, meter_id, date, value, reset}]
 * averageDaily: {meter_id: average consumption per day}
 *
 * Returns one list per row with hints:
 *  {code: "lower_than_previous", date, value}
 *  {code: "higher_than_next", date, value}
 *  {code: "unusual", per_day, average, factor}
 *  {code: "exists", reading_id, value}
 *  {code: "duplicate", rows: [indexes]}
 */
export const checkPhotoRows = (rows, readings, averageDaily = {}) =>
  rows.map((row, index) => {
    const hints = [];
    const value = Number(row.value);
    if (!row.meter_id || !row.date || row.value === "" || row.value === null || !Number.isFinite(value)) {
      return hints;
    }
    const own = readings
      .filter((r) => r.meter_id === row.meter_id)
      .sort((a, b) => (a.date === b.date ? Number(a.reset) - Number(b.reset) : a.date < b.date ? -1 : 1));
    const existing = own.find((r) => r.date === row.date && !r.reset);
    if (existing) hints.push({ code: "exists", reading_id: existing.id, value: existing.value });

    const previous = [...own].reverse().find((r) => r.date < row.date);
    const following = own.find((r) => r.date > row.date);
    if (previous && value < previous.value) {
      hints.push({ code: "lower_than_previous", date: previous.date, value: previous.value });
    }
    if (following && !following.reset && value > following.value) {
      hints.push({ code: "higher_than_next", date: following.date, value: following.value });
    }
    const average = Number(averageDaily[row.meter_id]);
    if (previous && value >= previous.value && average > 0) {
      const days = daysBetween(previous.date, row.date);
      if (days >= 1) {
        const perDay = (value - previous.value) / days;
        if (perDay > average * UNUSUAL_FACTOR || perDay < average / UNUSUAL_FACTOR) {
          hints.push({ code: "unusual", per_day: perDay, average, factor: perDay / average });
        }
      }
    }
    const twins = rows
      .map((other, i) => ({ other, i }))
      .filter(({ other, i }) => i !== index && other.include !== false && other.meter_id === row.meter_id && other.date === row.date)
      .map(({ i }) => i);
    if (twins.length && row.include !== false) hints.push({ code: "duplicate", rows: twins });
    return hints;
  });
