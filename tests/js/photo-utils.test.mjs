// Tests for the photo upload helpers: node --test tests/js
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  addToSelection,
  canEvaluate,
  createSelection,
  fileKey,
  isSelected,
  needsSelectionCancelConfirmation,
  removeFromSelection,
  sortSelection,
  REVIEW_SUMMARY,
  checkPhotoRows,
  confirmStep,
  confirmedIndexes,
  createReview,
  exifDate,
  exifDateToIso,
  isSummary,
  markSaved,
  needsCancelConfirmation,
  openStep,
  photoDate,
  previousIndex,
  previousStep,
  reviewCounts,
  skipStep,
  validateStep,
} from "../../custom_components/energy_tracker/frontend/photo-utils.js";

/** Build a minimal JPEG with an EXIF block (IFD0 DateTime + Exif IFD DateTimeOriginal). */
const jpegWithExif = ({ little = true, original = "2026:11:02 17:35:30", dateTime = "2026:11:05 10:00:00", digitized = null } = {}) => {
  const ascii = (text) => [...text].map((c) => c.charCodeAt(0)).concat(0);
  const entries0 = [];
  const exifEntries = [];
  const data = [];
  // layout: header(8) | IFD0 | ExifIFD | data
  const ifd0Count = (dateTime ? 1 : 0) + 1;
  const exifCount = (original ? 1 : 0) + (digitized ? 1 : 0);
  const ifd0Start = 8;
  const exifStart = ifd0Start + 2 + ifd0Count * 12 + 4;
  let dataPos = exifStart + 2 + exifCount * 12 + 4;
  const addAscii = (list, tag, text) => {
    const bytes = ascii(text);
    list.push({ tag, type: 2, count: bytes.length, value: dataPos });
    data.push(...bytes);
    dataPos += bytes.length;
  };
  if (dateTime) addAscii(entries0, 0x0132, dateTime);
  entries0.push({ tag: 0x8769, type: 4, count: 1, value: exifStart });
  if (original) addAscii(exifEntries, 0x9003, original);
  if (digitized) addAscii(exifEntries, 0x9004, digitized);
  const tiff = new DataView(new ArrayBuffer(dataPos));
  tiff.setUint16(0, little ? 0x4949 : 0x4d4d);
  tiff.setUint16(2, 42, little);
  tiff.setUint32(4, ifd0Start, little);
  const writeIfd = (start, list) => {
    tiff.setUint16(start, list.length, little);
    list.forEach((e, i) => {
      const p = start + 2 + i * 12;
      tiff.setUint16(p, e.tag, little);
      tiff.setUint16(p + 2, e.type, little);
      tiff.setUint32(p + 4, e.count, little);
      tiff.setUint32(p + 8, e.value, little);
    });
    tiff.setUint32(start + 2 + list.length * 12, 0, little);
  };
  writeIfd(ifd0Start, entries0);
  writeIfd(exifStart, exifEntries);
  const tiffBytes = new Uint8Array(tiff.buffer);
  tiffBytes.set(data, exifStart + 2 + exifCount * 12 + 4);
  const app1 = [0xff, 0xe1, ...[(tiffBytes.length + 8) >> 8, (tiffBytes.length + 8) & 0xff], ...ascii("Exif"), 0, ...tiffBytes];
  const jfif = [0xff, 0xe0, 0x00, 0x04, 0x00, 0x00]; // a segment before APP1
  return new Uint8Array([0xff, 0xd8, ...jfif, ...app1, 0xff, 0xda, 0x00, 0x02, 0xff, 0xd9]).buffer;
};

test("EXIF DateTimeOriginal is read from little and big endian JPEGs", () => {
  assert.equal(exifDate(jpegWithExif()), "2026-11-02");
  assert.equal(exifDate(jpegWithExif({ little: false })), "2026-11-02");
});

test("EXIF falls back to DateTimeDigitized and DateTime", () => {
  assert.equal(exifDate(jpegWithExif({ original: null, digitized: "2026:10:01 08:00:00" })), "2026-10-01");
  assert.equal(exifDate(jpegWithExif({ original: null })), "2026-11-05");
  assert.equal(exifDate(jpegWithExif({ original: null, dateTime: null })), null);
});

test("no EXIF or no JPEG gives null", () => {
  assert.equal(exifDate(new Uint8Array([0xff, 0xd8, 0xff, 0xda, 0, 2]).buffer), null);
  assert.equal(exifDate(new TextEncoder().encode("....ftypheic").buffer), null); // HEIC
  assert.equal(exifDate(new ArrayBuffer(0)), null);
  assert.equal(exifDateToIso("0000:00:00 00:00:00"), null);
  assert.equal(exifDateToIso("2026:02:30 10:00:00"), null);
  assert.equal(exifDateToIso("2026:12:24 10:00:00"), "2026-12-24");
});

test("photo date: EXIF, then file date, then today; never in the future", () => {
  const today = "2026-12-02";
  assert.deepEqual(photoDate({ exif: "2026-11-02", lastModified: Date.UTC(2026, 11, 1, 12), today }), { date: "2026-11-02", source: "exif" });
  assert.deepEqual(photoDate({ exif: null, lastModified: new Date(2026, 10, 30, 12).getTime(), today }), { date: "2026-11-30", source: "file" });
  assert.deepEqual(photoDate({ today }), { date: today, source: "today" });
  assert.deepEqual(photoDate({ exif: "2027-01-01", today }), { date: today, source: "today" });
});

const READINGS = [
  { id: "r1", meter_id: "gas", date: "2026-10-01", value: 1000, reset: false },
  { id: "r2", meter_id: "gas", date: "2026-11-01", value: 1100, reset: false },
  { id: "r3", meter_id: "gas", date: "2026-12-01", value: 1200, reset: false },
  { id: "w1", meter_id: "water", date: "2026-11-01", value: 50, reset: false },
];
const AVERAGE = { gas: 100 / 30, water: 0.3 };

const codes = (rows) => checkPhotoRows(rows, READINGS, AVERAGE).map((hints) => hints.map((h) => h.code));

test("plausible readings have no hints", () => {
  assert.deepEqual(codes([{ meter_id: "gas", date: "2026-11-16", value: 1150 }]), [[]]);
  assert.deepEqual(codes([{ meter_id: "water", date: "2026-11-11", value: 53 }]), [[]]);
  // incomplete rows are not checked
  assert.deepEqual(codes([{ meter_id: "", date: "2026-11-16", value: 5 }, { meter_id: "gas", date: "2026-11-16", value: "" }]), [[], []]);
});

test("lower than previous and higher than next reading", () => {
  const hints = checkPhotoRows([{ meter_id: "gas", date: "2026-11-16", value: 1050 }], READINGS, AVERAGE)[0];
  assert.deepEqual(hints[0], { code: "lower_than_previous", date: "2026-11-01", value: 1100 });
  // 160 in 15 days = 3.2x the average: also unusual
  assert.deepEqual(codes([{ meter_id: "gas", date: "2026-11-16", value: 1260 }]), [["higher_than_next", "unusual"]]);
  // exactly 3x the average is still usual
  assert.deepEqual(codes([{ meter_id: "gas", date: "2026-11-16", value: 1250 }]), [["higher_than_next"]]);
});

test("unusual daily consumption (more than 3x or less than 1/3 of the average)", () => {
  // 10 days after 01.12.: average 3.33 per day -> 101 per day is unusual, 0.5 too
  assert.deepEqual(codes([{ meter_id: "gas", date: "2026-12-11", value: 2210 }]), [["unusual"]]);
  assert.deepEqual(codes([{ meter_id: "gas", date: "2026-12-11", value: 1205 }]), [["unusual"]]);
  assert.deepEqual(codes([{ meter_id: "gas", date: "2026-12-11", value: 1240 }]), [[]]);
  const hint = checkPhotoRows([{ meter_id: "gas", date: "2026-12-11", value: 2210 }], READINGS, AVERAGE)[0][0];
  assert.ok(Math.abs(hint.per_day - 101) < 1e-9);
  assert.ok(Math.abs(hint.factor - 30.3) < 1e-9);
  // without an average no check
  assert.deepEqual(checkPhotoRows([{ meter_id: "gas", date: "2026-12-11", value: 2210 }], READINGS, {}).map((h) => h.map((x) => x.code)), [[]]);
});

test("existing reading on the same day and duplicate photos", () => {
  const hints = checkPhotoRows([{ meter_id: "gas", date: "2026-11-01", value: 1100 }], READINGS, AVERAGE)[0];
  assert.deepEqual(hints[0], { code: "exists", reading_id: "r2", value: 1100 });
  assert.deepEqual(
    codes([
      { meter_id: "water", date: "2026-11-21", value: 56, include: true },
      { meter_id: "water", date: "2026-11-21", value: 56.2, include: true },
      { meter_id: "water", date: "2026-11-21", value: 56.1, include: false },
    ]),
    [["duplicate"], ["duplicate"], []]
  );
});

test("a meter replacement is not compared with the old meter", () => {
  // the new meter starts low: no "lower than previous", no "unusual"
  assert.deepEqual(codes([{ meter_id: "gas", date: "2026-11-16", value: 3, reset: true }]), [[]]);
  // an existing ordinary reading on the same day is no conflict for a replacement
  assert.deepEqual(codes([{ meter_id: "gas", date: "2026-11-01", value: 2, reset: true }]), [[]]);
  // reading and replacement on the same day are no duplicates
  assert.deepEqual(
    codes([
      { meter_id: "water", date: "2026-11-21", value: 56 },
      { meter_id: "water", date: "2026-11-21", value: 1, reset: true },
    ]),
    [[], []]
  );
});

// --- review steps ---------------------------------------------------------

test("review walks through the photos and ends with the summary", () => {
  let r = createReview(3);
  assert.equal(r.current, 0);
  assert.equal(previousIndex(r), null);
  r = confirmStep(r);
  assert.equal(r.current, 1);
  r = skipStep(r);
  assert.equal(r.current, 2);
  r = confirmStep(r);
  assert.ok(isSummary(r));
  assert.deepEqual(r.decisions, ["confirmed", "skipped", "confirmed"]);
  assert.deepEqual(confirmedIndexes(r), [0, 2]);
  assert.deepEqual(reviewCounts(r), { open: 0, confirmed: 2, skipped: 1, saved: 0 });
});

test("review functions do not change their argument", () => {
  const r = createReview(2);
  const copy = structuredClone(r);
  confirmStep(r);
  skipStep(r);
  previousStep(r);
  openStep(r, 1);
  markSaved(r, [0]);
  assert.deepEqual(r, copy);
});

test("back goes to the previous photo, from the summary to the last one", () => {
  let r = createReview(3);
  r = confirmStep(confirmStep(r));
  assert.equal(r.current, 2);
  r = previousStep(r);
  assert.equal(r.current, 1);
  assert.equal(r.decisions[1], "confirmed"); // going back keeps the decision
  r = previousStep(previousStep(r));
  assert.equal(r.current, 0); // nothing before the first photo
  r = confirmStep(confirmStep(confirmStep(r)));
  assert.ok(isSummary(r));
  r = previousStep(r);
  assert.equal(r.current, 2);
});

test("a step opened from the summary returns to the summary", () => {
  let r = createReview(3);
  r = confirmStep(confirmStep(confirmStep(r)));
  r = openStep(r, 0);
  assert.equal(r.current, 0);
  assert.equal(r.fromSummary, true);
  r = skipStep(r);
  assert.ok(isSummary(r));
  assert.equal(r.decisions[0], "skipped");
  assert.equal(r.fromSummary, false);
  // back from a step opened from the summary is a normal back step
  r = previousStep(openStep(r, 2));
  assert.equal(r.current, 1);
  assert.equal(r.fromSummary, false);
  assert.equal(confirmStep(r).current, 2);
});

test("an empty review starts with the summary", () => {
  const r = createReview(0);
  assert.ok(isSummary(r));
  assert.equal(r.current, REVIEW_SUMMARY);
  assert.equal(previousIndex(r), null);
  assert.equal(previousStep(r), r);
  assert.equal(confirmStep(r), r);
});

test("saved photos are left out of navigation and cannot be opened", () => {
  let r = createReview(3);
  r = confirmStep(confirmStep(confirmStep(r)));
  r = markSaved(r, [0, 2]);
  assert.deepEqual(confirmedIndexes(r), [1]);
  assert.equal(openStep(r, 0), r);
  assert.equal(openStep(r, 5), r);
  assert.equal(previousStep(r).current, 1);
  r = openStep(r, 1);
  assert.equal(previousIndex(r), null);
  assert.ok(isSummary(confirmStep(r)));
});

test("cancel asks only when confirmed values would be lost", () => {
  let r = createReview(2);
  assert.equal(needsCancelConfirmation(null), false);
  assert.equal(needsCancelConfirmation(r), false);
  r = skipStep(r);
  assert.equal(needsCancelConfirmation(r), false);
  r = confirmStep(r);
  assert.equal(needsCancelConfirmation(r), true);
  assert.equal(needsCancelConfirmation(markSaved(r, [1])), false);
});

test("validateStep lists missing and invalid fields", () => {
  const today = "2026-12-03";
  assert.deepEqual(validateStep({ meter_id: "m1", date: "2026-12-01", value: 12.5 }, today), []);
  assert.deepEqual(validateStep({ meter_id: "m1", date: "2026-12-01", value: 0 }, today), []);
  assert.deepEqual(validateStep({ meter_id: "", date: "", value: undefined }, today), ["meter", "date", "value"]);
  assert.deepEqual(validateStep({ meter_id: "m1", date: "2026-12-04", value: NaN }, today), ["date_future", "value"]);
  assert.deepEqual(validateStep({ meter_id: "m1", date: "2026-12-01", value: -1 }, today), ["value"]);
});

test("fileKey: name, size and lastModified", () => {
  assert.equal(fileKey({ name: "a.jpg", size: 10, lastModified: 5 }), "a.jpg|10|5");
  assert.notEqual(fileKey({ name: "a.jpg", size: 10, lastModified: 5 }), fileKey({ name: "a.jpg", size: 11, lastModified: 5 }));
});

test("selection: add sorts by capture date and drops duplicates", () => {
  const a = { key: "a", name: "a.jpg", date: "2026-03-02", lastModified: 2 };
  const b = { key: "b", name: "b.jpg", date: "2026-03-01", lastModified: 9 };
  const c = { key: "c", name: "c.jpg", date: "2026-03-01", lastModified: 1 };
  let selection = createSelection();
  assert.equal(canEvaluate(selection), false);
  assert.equal(needsSelectionCancelConfirmation(selection), false);
  let result = addToSelection(selection, [a, b]);
  assert.deepEqual(result.selection.items.map((i) => i.key), ["b", "a"]);
  assert.deepEqual(result.added.map((i) => i.key), ["a", "b"]);
  assert.equal(selection.items.length, 0, "argument unchanged");
  selection = result.selection;
  // the same file again (also twice in one pick) is added only once
  result = addToSelection(selection, [{ ...a }, c, { ...c }]);
  assert.deepEqual(result.selection.items.map((i) => i.key), ["c", "b", "a"]);
  assert.deepEqual(result.added.map((i) => i.key), ["c"]);
  assert.equal(result.duplicates.length, 2);
  selection = result.selection;
  assert.equal(isSelected(selection, "c"), true);
  assert.equal(canEvaluate(selection), true);
  assert.equal(needsSelectionCancelConfirmation(selection), true);
});

test("selection: remove", () => {
  const selection = addToSelection(createSelection(), [
    { key: "a", date: "2026-01-02" },
    { key: "b", date: "2026-01-01" },
  ]).selection;
  const { selection: next, removed } = removeFromSelection(selection, "b");
  assert.equal(removed.key, "b");
  assert.deepEqual(next.items.map((i) => i.key), ["a"]);
  assert.equal(selection.items.length, 2, "argument unchanged");
  const none = removeFromSelection(next, "x");
  assert.equal(none.removed, null);
  const empty = removeFromSelection(next, "a").selection;
  assert.equal(canEvaluate(empty), false);
});

test("sortSelection: missing dates first, then name", () => {
  const items = sortSelection([{ key: "b", name: "b", date: "2026-01-01" }, { key: "a", name: "a", date: "2026-01-01" }, { key: "x", name: "x" }]);
  assert.deepEqual(items.map((i) => i.key), ["x", "a", "b"]);
});
