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
 * rows: [{meter_id, date, value, include, reset}]
 *   reset: meter replaced on that day (no comparison with the old meter)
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
    const reset = Boolean(row.reset);
    const existing = own.find((r) => r.date === row.date && Boolean(r.reset) === reset);
    if (existing) hints.push({ code: "exists", reading_id: existing.id, value: existing.value });

    const previous = [...own].reverse().find((r) => r.date < row.date);
    const following = own.find((r) => r.date > row.date);
    if (previous && !reset && value < previous.value) {
      hints.push({ code: "lower_than_previous", date: previous.date, value: previous.value });
    }
    if (following && !following.reset && value > following.value) {
      hints.push({ code: "higher_than_next", date: following.date, value: following.value });
    }
    const average = Number(averageDaily[row.meter_id]);
    if (previous && !reset && value >= previous.value && average > 0) {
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
      .filter(
        ({ other, i }) =>
          i !== index &&
          other.include !== false &&
          other.meter_id === row.meter_id &&
          other.date === row.date &&
          Boolean(other.reset) === reset
      )
      .map(({ i }) => i);
    if (twins.length && row.include !== false) hints.push({ code: "duplicate", rows: twins });
    return hints;
  });

/*
 * Review of the recognised photos, one step per photo followed by a summary.
 *
 * review = {current, decisions, fromSummary}
 *  current: index of the photo shown, or REVIEW_SUMMARY
 *  decisions: per photo "open" | "confirmed" | "skipped" | "saved"
 *  fromSummary: the step was opened from the summary, so confirming or
 *    skipping it returns there instead of moving on to the next photo
 * All functions return a new object and never change their argument.
 */

export const REVIEW_SUMMARY = "summary";

const editable = (review, index) =>
  index >= 0 && index < review.decisions.length && review.decisions[index] !== "saved";

const firstEditable = (review, from, step) => {
  for (let i = from; i >= 0 && i < review.decisions.length; i += step) {
    if (editable(review, i)) return i;
  }
  return null;
};

/** Review of `count` photos, starting with the first one. */
export const createReview = (count) => ({
  current: count > 0 ? 0 : REVIEW_SUMMARY,
  decisions: Array.from({ length: count }, () => "open"),
  fromSummary: false,
});

export const isSummary = (review) => review.current === REVIEW_SUMMARY;

const decide = (review, decision) => {
  if (isSummary(review) || !editable(review, review.current)) return review;
  const decisions = [...review.decisions];
  decisions[review.current] = decision;
  const next = review.fromSummary ? null : firstEditable(review, review.current + 1, 1);
  return { ...review, decisions, current: next ?? REVIEW_SUMMARY, fromSummary: false };
};

/** "Bestätigen": keep the values of the current photo and go on. */
export const confirmStep = (review) => decide(review, "confirmed");

/** "Überspringen": do not take over the current photo and go on. */
export const skipStep = (review) => decide(review, "skipped");

/** Step that "Zurück" leads to, null if there is none. */
export const previousIndex = (review) =>
  isSummary(review)
    ? firstEditable(review, review.decisions.length - 1, -1)
    : firstEditable(review, review.current - 1, -1);

/** "Zurück": previous photo (from the summary: the last photo). */
export const previousStep = (review) => {
  const index = previousIndex(review);
  return index === null ? review : { ...review, current: index, fromSummary: false };
};

/** Tap on a row of the summary: open that photo again (not for saved ones). */
export const openStep = (review, index) =>
  editable(review, index) ? { ...review, current: index, fromSummary: isSummary(review) || review.fromSummary } : review;

/** Mark photos as saved; they cannot be opened or saved again. */
export const markSaved = (review, indexes) => {
  const decisions = [...review.decisions];
  for (const i of indexes) if (i >= 0 && i < decisions.length) decisions[i] = "saved";
  return { ...review, decisions };
};

/** Number of photos per decision. */
export const reviewCounts = (review) => {
  const counts = { open: 0, confirmed: 0, skipped: 0, saved: 0 };
  for (const d of review.decisions) counts[d] = (counts[d] || 0) + 1;
  return counts;
};

/** Indexes of the photos "Alle speichern" stores. */
export const confirmedIndexes = (review) =>
  review.decisions.flatMap((d, i) => (d === "confirmed" ? [i] : []));

/** Cancelling asks first if values were confirmed but not saved yet. */
export const needsCancelConfirmation = (review) => Boolean(review) && reviewCounts(review).confirmed > 0;

/**
 * Missing or invalid fields of a step before it can be confirmed:
 * "meter", "date", "date_future", "value" (value already parsed to a number).
 */
export const validateStep = ({ meter_id, date, value }, today) => {
  const errors = [];
  if (!meter_id) errors.push("meter");
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(date || ""))) errors.push("date");
  else if (today && date > today) errors.push("date_future");
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) errors.push("value");
  return errors;
};

/*
 * Selection of photos before the recognition starts.
 *
 * selection = { items: [{ key, name, date, lastModified, ... }] }, always
 * sorted by capture date (oldest first).  The same file (name, size,
 * lastModified) is only added once.  Functions return a new object.
 */

/** Identity of a file for the duplicate check. */
export const fileKey = (file) => `${file?.name ?? ""}|${file?.size ?? ""}|${file?.lastModified ?? ""}`;

export const createSelection = () => ({ items: [] });

const byCaptureDate = (a, b) =>
  String(a.date || "").localeCompare(String(b.date || "")) ||
  (a.lastModified || 0) - (b.lastModified || 0) ||
  String(a.name || "").localeCompare(String(b.name || ""));

/** Sorted copy of the items: capture date, then file time, then name. */
export const sortSelection = (items) => [...(items || [])].sort(byCaptureDate);

/** True if a file with this key is already selected. */
export const isSelected = (selection, key) => (selection?.items || []).some((item) => item.key === key);

/**
 * Add items (each with a `key`); duplicates of selected items or within the
 * new items are dropped.  Returns { selection, added, duplicates }.
 */
export const addToSelection = (selection, newItems) => {
  const items = [...(selection?.items || [])];
  const keys = new Set(items.map((item) => item.key));
  const added = [];
  const duplicates = [];
  for (const item of newItems || []) {
    if (keys.has(item.key)) {
      duplicates.push(item);
      continue;
    }
    keys.add(item.key);
    items.push(item);
    added.push(item);
  }
  return { selection: { ...selection, items: sortSelection(items) }, added, duplicates };
};

/** Remove the item with this key; returns { selection, removed } (removed: the item or null). */
export const removeFromSelection = (selection, key) => {
  const items = selection?.items || [];
  const removed = items.find((item) => item.key === key) || null;
  return { selection: { ...selection, items: items.filter((item) => item.key !== key) }, removed };
};

/** The recognition can start with at least one photo. */
export const canEvaluate = (selection) => (selection?.items || []).length > 0;

/** Cancelling asks first as soon as one photo is selected. */
export const needsSelectionCancelConfirmation = (selection) => (selection?.items || []).length >= 1;
