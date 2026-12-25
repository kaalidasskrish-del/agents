/**
 * Visual regression: compares a screenshot of the page (or one element) with a
 * stored baseline PNG using a pixel diff, and diffs element boxes against a
 * committed layout sidecar so layout shifts and missing elements are named,
 * not just counted as differing pixels.
 *
 * Baselines live next to the suite in __screenshots__/<name>-<browser>-<platform>.png
 * at the default (desktop) viewport, and
 * __screenshots__/<name>-<browser>-<platform>-<width>x<height>.png at any other
 * viewport, because font rendering differs between browsers/OSes and a mobile
 * layout can never match a desktop baseline. Each returned `{...}.png.layout.json`
 * sidecar stores the visible element boxes captured with the baseline.
 *
 * The first run for a name writes the baseline and passes ("baseline created").
 * `--update-snapshots` (or an approved human decision, see approvePendingBaselines)
 * overwrites baselines instead of comparing. A comparison fails when more than
 * `threshold` (a fraction, default 0.001 = 0.1%) of pixels differ, the size
 * changed, an element moved by more than `layoutThreshold` px, or an element
 * present in the baseline is now missing. The actual, expected and diff images
 * are copied into the report so the HTML dashboard can show them side by side,
 * together with the layout/missing evidence and a pending-approval record.
 *
 * Legacy baselines committed before layout sidecars existed still compare by
 * pixels; the first comparison backfills their sidecar from the current page
 * instead of failing on layout it never recorded.
 */
import fs from 'node:fs';
import path from 'node:path';
import pixelmatch from 'pixelmatch';
import { PNG } from 'pngjs';
import { slug } from '../util/hash.js';

export const DEFAULT_VISUAL_THRESHOLD = 0.001;
export const DEFAULT_LAYOUT_THRESHOLD_PX = 2;
export const DEFAULT_VIEWPORT = Object.freeze({ width: 1440, height: 900 });
export const VIEWPORT_PRESETS = Object.freeze({
  mobile: Object.freeze({ width: 375, height: 667 }),
  tablet: Object.freeze({ width: 768, height: 1024 }),
  desktop: DEFAULT_VIEWPORT,
});

/** Parses "375x667", a preset name, or a {width,height} object. Throws on junk. */
export function parseViewport(input) {
  if (input == null || input === '') return null;
  if (typeof input === 'object') {
    const width = Number(input.width);
    const height = Number(input.height);
    if (!Number.isInteger(width) || !Number.isInteger(height) || width < 50 || width > 10000 || height < 50 || height > 10000) {
      throw new Error(`Invalid viewport ${JSON.stringify(input)}: width and height must be integers between 50 and 10000`);
    }
    return { width, height };
  }
  const text = String(input).trim().toLowerCase();
  if (VIEWPORT_PRESETS[text]) return { ...VIEWPORT_PRESETS[text] };
  const m = text.match(/^(\d{2,5})\s*[x×]\s*(\d{2,5})$/);
  if (m) return parseViewport({ width: Number(m[1]), height: Number(m[2]) });
  throw new Error(`Invalid viewport "${input}": use a preset (mobile, tablet, desktop) or "<width>x<height>"`);
}

export const formatViewport = (v) => (v ? `${v.width}x${v.height}` : null);
export const isDefaultViewport = (v) => Boolean(v) && v.width === DEFAULT_VIEWPORT.width && v.height === DEFAULT_VIEWPORT.height;

/** File-system-safe baseline name that still reads like what the user wrote. */
export function baselineName(name, { browser = 'chromium', platform = process.platform, viewport } = {}) {
  const safe = String(name).trim().replace(/\.png$/i, '').replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '') || 'screenshot';
  const vp = viewport ? `-${formatViewport(parseViewport(viewport))}` : '';
  return `${safe}-${browser}-${platform}${vp}.png`;
}

export const layoutSidecarPath = (baselinePath) => `${baselinePath}.layout.json`;

/**
 * Pixel-diffs two PNG buffers. Images of different sizes are compared on a
 * canvas of the larger size, so the size change itself shows up as diff pixels.
 * `colorThreshold` is pixelmatch's per-pixel colour tolerance (0..1).
 */
export function comparePngs(expectedBuf, actualBuf, { colorThreshold = 0.1 } = {}) {
  const expected = PNG.sync.read(expectedBuf);
  const actual = PNG.sync.read(actualBuf);
  const width = Math.max(expected.width, actual.width);
  const height = Math.max(expected.height, actual.height);
  const pad = (img) => {
    if (img.width === width && img.height === height) return img.data;
    const out = new PNG({ width, height });
    out.data.fill(0);
    PNG.bitblt(img, out, 0, 0, img.width, img.height, 0, 0);
    return out.data;
  };
  const diff = new PNG({ width, height });
  const diffPixels = pixelmatch(pad(expected), pad(actual), diff.data, width, height, { threshold: colorThreshold });
  return {
    diffPixels,
    totalPixels: width * height,
    ratio: diffPixels / (width * height),
    sizeMismatch: expected.width !== actual.width || expected.height !== actual.height
      ? { expected: `${expected.width}x${expected.height}`, actual: `${actual.width}x${actual.height}` }
      : null,
    diffPng: PNG.sync.write(diff),
  };
}

/**
 * Diffs two box lists ({id,x,y,width,height}) into moved / missing / added
 * layout evidence. Pure, so the shift rules are unit-testable without a browser.
 */
export function diffLayout(expected = [], actual = [], { thresholdPx = DEFAULT_LAYOUT_THRESHOLD_PX } = {}) {
  const round = (n) => Math.round(n * 100) / 100;
  const actualById = new Map();
  for (const b of actual) if (!actualById.has(b.id)) actualById.set(b.id, b);
  const expectedIds = new Set(expected.map((b) => b.id));
  const moved = [];
  const missing = [];
  for (const e of expected) {
    const a = actualById.get(e.id);
    if (!a) { missing.push(e.id); continue; }
    const dx = Math.round(a.x - e.x);
    const dy = Math.round(a.y - e.y);
    const dw = Math.round(a.width - e.width);
    const dh = Math.round(a.height - e.height);
    const distance = round(Math.hypot(dx, dy));
    if (distance > thresholdPx || Math.abs(dw) > thresholdPx || Math.abs(dh) > thresholdPx) {
      moved.push({ id: e.id, dx, dy, dw, dh, distance, expected: { x: e.x, y: e.y, width: e.width, height: e.height }, actual: { x: a.x, y: a.y, width: a.width, height: a.height } });
    }
  }
  const added = actual.filter((b) => !expectedIds.has(b.id)).map((b) => b.id);
  const maxShiftPx = moved.reduce((max, m) => Math.max(max, m.distance), 0);
  return {
    moved, missing, added, maxShiftPx, thresholdPx,
    expectedCount: expected.length, actualCount: actual.length,
    shiftScore: round(moved.reduce((sum, m) => sum + m.distance, 0)),
  };
}

/** Boxes of the visible landmark/interactive elements (full-page checks). */
async function capturePageBoxes(page) {
  return page.evaluate(() => {
    const round = (n) => Math.round(n);
    const seen = new Map();
    const boxes = [];
    const els = document.querySelectorAll('[data-test],[data-testid],[data-qa],h1,h2,h3,h4,h5,h6,header,main,nav,footer,button,a[href],input,select,textarea,[id]');
    for (const el of els) {
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height) continue;
      const s = getComputedStyle(el);
      if (s.display === 'none' || s.visibility === 'hidden') continue;
      const key = el.getAttribute('data-test') || el.getAttribute('data-testid') || el.getAttribute('data-qa') || el.id || '';
      const label = (el.getAttribute('aria-label') || el.getAttribute('placeholder') || (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 40) || el.value || el.tagName).trim();
      let id = key ? `${el.tagName.toLowerCase()}[${key}]` : `${el.tagName.toLowerCase()}:${label}`;
      const n = (seen.get(id) || 0) + 1;
      seen.set(id, n);
      if (n > 1) id = `${id}#${n}`;
      boxes.push({ id, x: round(r.x), y: round(r.y), width: round(r.width), height: round(r.height) });
      if (boxes.length >= 200) break;
    }
    return boxes;
  }).catch(() => []);
}

/** Layout boxes for one visual check: the element itself, or the page's key boxes. */
export async function captureLayoutBoxes(page, locator, name) {
  if (locator) {
    try {
      const box = await locator.first().boundingBox();
      if (box) return [{ id: name, x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.width), height: Math.round(box.height) }];
    } catch { /* fall through to an empty list: pixels still decide */ }
    return [];
  }
  return capturePageBoxes(page);
}

function readLayoutSidecar(baselinePath) {
  try {
    const data = JSON.parse(fs.readFileSync(layoutSidecarPath(baselinePath), 'utf8'));
    return Array.isArray(data.boxes) ? data : (Array.isArray(data) ? { boxes: data } : null);
  } catch { return null; }
}

function writeLayoutSidecar(baselinePath, viewport, boxes) {
  fs.writeFileSync(layoutSidecarPath(baselinePath), `${JSON.stringify({ viewport, boxes }, null, 2)}\n`);
}

/** Resizes the page viewport (responsive checks); presets and "WxH" both work. */
export async function resizeViewport(page, input) {
  const viewport = parseViewport(input);
  if (!viewport) throw new Error('No viewport given: use mobile, tablet, desktop or "<width>x<height>"');
  await page.setViewportSize(viewport);
  return { viewport, note: `viewport set to ${formatViewport(viewport)}` };
}

/**
 * Runs one visual assertion. `locator` is null for a full-viewport check.
 * Returns a step outcome ({ visual, note }); throws with `error.record.visual`
 * set when the images differ, elements moved/vanished, or the target element
 * itself is missing, so the report can still show the evidence.
 */
export async function assertScreenshot(page, locator, name, ctx) {
  const v = ctx.visual || {};
  const viewport = (() => { try { return page.viewportSize() || null; } catch { return null; } })();
  const file = baselineName(name, { browser: v.browser, viewport: viewport && !isDefaultViewport(viewport) ? viewport : undefined });
  const baselineDir = path.join(ctx.baseDir || '.', '__screenshots__');
  const baselinePath = path.join(baselineDir, file);
  const options = { animations: 'disabled', caret: 'hide', timeout: ctx.timeout };

  const reportFile = (kind) => path.join('screenshots', `${ctx.testId || 'test'}-visual-${slug(name)}-${kind}.png`);
  const save = (kind, buf) => {
    const rel = reportFile(kind);
    if (ctx.reportDir) fs.writeFileSync(path.join(ctx.reportDir, rel), buf);
    return rel;
  };

  let actualBuf;
  let actualBoxes = [];
  try {
    actualBuf = locator ? await locator.first().screenshot(options) : await page.screenshot(options);
    actualBoxes = await captureLayoutBoxes(page, locator, name);
  } catch (cause) {
    // A targeted element that cannot be screenshotted is missing/broken UI,
    // and should be reported as such instead of a bare Playwright timeout.
    if (locator) {
      const visual = {
        status: 'missing', baseline: baselinePath, baselineName: file, viewport, issues: ['missing-element'],
        missingElements: [name],
        layout: { moved: [], missing: [name], added: [], maxShiftPx: 0, thresholdPx: v.layoutThreshold ?? DEFAULT_LAYOUT_THRESHOLD_PX, expectedCount: 1, actualCount: 0, actualBoxes: [] },
        pendingApproval: null,
      };
      const error = new Error(`Screenshot "${name}" could not be taken: the element is missing or not visible (${String(cause?.message || cause).split('\n')[0]})`);
      error.record = { visual };
      throw error;
    }
    throw cause;
  }

  const exists = fs.existsSync(baselinePath);
  if (!exists || v.update) {
    fs.mkdirSync(baselineDir, { recursive: true });
    fs.writeFileSync(baselinePath, actualBuf);
    writeLayoutSidecar(baselinePath, viewport, actualBoxes);
    const status = exists ? 'baseline updated' : 'baseline created';
    const visual = {
      status, baseline: baselinePath, baselineName: file, viewport, issues: [],
      layout: { moved: [], missing: [], added: [], maxShiftPx: 0, thresholdPx: v.layoutThreshold ?? DEFAULT_LAYOUT_THRESHOLD_PX, expectedCount: 0, actualCount: actualBoxes.length, actualBoxes },
      actual: save('actual', actualBuf),
    };
    return { note: `${status}: ${path.relative(process.cwd(), baselinePath)}`, visual };
  }

  const threshold = v.threshold ?? DEFAULT_VISUAL_THRESHOLD;
  const layoutThreshold = v.layoutThreshold ?? DEFAULT_LAYOUT_THRESHOLD_PX;
  const result = comparePngs(fs.readFileSync(baselinePath), actualBuf);
  const pct = (n) => `${(n * 100).toFixed(3)}%`;

  const sidecar = readLayoutSidecar(baselinePath);
  let layout;
  let sidecarCreated = false;
  if (sidecar?.boxes?.length) {
    layout = diffLayout(sidecar.boxes, actualBoxes, { thresholdPx: layoutThreshold });
  } else {
    // Legacy baseline without a recorded layout: backfill from this run
    // rather than failing on evidence that was never captured.
    writeLayoutSidecar(baselinePath, viewport, actualBoxes);
    sidecarCreated = true;
    layout = diffLayout(actualBoxes, actualBoxes, { thresholdPx: layoutThreshold });
  }
  layout.actualBoxes = actualBoxes;

  const issues = [];
  if (result.ratio > threshold) issues.push('pixel-diff');
  if (result.sizeMismatch) issues.push('size-change');
  if (layout.missing.length) issues.push('missing-element');
  if (layout.moved.length) issues.push('layout-shift');

  const visual = {
    status: 'compared', baseline: baselinePath, baselineName: file, viewport,
    diffPixels: result.diffPixels, ratio: result.ratio, threshold, layoutThreshold,
    issues, sidecarCreated, layout,
    actual: save('actual', actualBuf),
  };
  if (!issues.length) {
    const shift = layout.maxShiftPx > 0 ? `, largest layout shift ${layout.maxShiftPx}px (limit ${layoutThreshold}px)` : '';
    return { note: `matches baseline (${pct(result.ratio)} of pixels differ, limit ${pct(threshold)}${shift})`, visual };
  }

  visual.status = 'mismatch';
  visual.expected = save('expected', fs.readFileSync(baselinePath));
  visual.diff = save('diff', result.diffPng);
  visual.missingElements = layout.missing;
  visual.pendingApproval = { baseline: baselinePath, baselineName: file, actual: visual.actual, ratio: result.ratio, issues: [...issues] };
  const size = result.sizeMismatch ? ` Size changed from ${result.sizeMismatch.expected} to ${result.sizeMismatch.actual}.` : '';
  const shiftText = layout.moved.length ? ` Layout shifted: ${layout.moved.length} element(s) moved (largest ${layout.maxShiftPx}px, limit ${layoutThreshold}px: ${layout.moved.slice(0, 5).map((m) => `${m.id} dx=${m.dx} dy=${m.dy}`).join(', ')}).` : '';
  const missingText = layout.missing.length ? ` Missing element(s): ${layout.missing.slice(0, 5).join(', ')}.` : '';
  const error = new Error(`Screenshot "${name}" differs from its baseline: ${result.diffPixels} pixels (${pct(result.ratio)}) differ, limit ${pct(threshold)}.${size}${shiftText}${missingText}\nBaseline: ${baselinePath}\nApprove the new look with \`aiagent approve reports\` (or re-run with --update-snapshots).`);
  error.record = { visual };
  throw error;
}

/**
 * Human approval loop: copies the actual screenshots recorded for mismatched
 * visual steps over their baselines (and rewrites the layout sidecars from the
 * recorded boxes), so a reviewed UI change becomes the new baseline without
 * re-running the suite with -u. Accepts a run object, its results array, an
 * approvals file (the JSON the dashboard downloads), and/or baseline filters.
 * Returns the baselines that were (or, with dryRun, would be) approved.
 */
export function approvePendingBaselines(runData, reportDir, { approvals = null, baselines = [], dryRun = false } = {}) {
  const results = Array.isArray(runData) ? runData : runData?.results || [];
  const pending = [];
  for (const t of results) for (const s of t.steps || []) {
    const v = s.visual;
    if (v?.status === 'mismatch' && v.actual && v.baseline) {
      pending.push({
        baseline: v.baseline, baselineName: v.baselineName || path.basename(v.baseline),
        actual: v.actual, ratio: v.ratio, issues: v.issues || [], layout: v.layout, viewport: v.viewport,
        test: t.name, step: s.text,
      });
    }
  }

  let wanted = null;
  const wantedNames = new Set((baselines || []).map((b) => path.basename(String(b))));
  if (approvals != null) {
    const entries = typeof approvals === 'string'
      ? (JSON.parse(fs.readFileSync(approvals, 'utf8')).approvals || [])
      : (approvals.approvals || approvals);
    wanted = new Set((entries || []).map((e) => path.basename(String(e.baselineName || e.baseline || e.name || ''))));
  }
  const selected = pending.filter((p) => (!wanted || wanted.has(p.baselineName)) && (!wantedNames.size || wantedNames.has(p.baselineName)));

  return selected.map((p) => {
    const src = path.isAbsolute(p.actual) ? p.actual : path.join(reportDir, p.actual);
    const dest = path.isAbsolute(p.baseline) ? p.baseline : path.resolve(p.baseline);
    if (!fs.existsSync(src)) throw new Error(`Cannot approve ${p.baselineName}: actual screenshot not found at ${src} (re-run the suite first)`);
    if (!dryRun) {
      fs.mkdirSync(path.dirname(dest), { recursive: true });
      fs.copyFileSync(src, dest);
      if (p.layout?.actualBoxes?.length) writeLayoutSidecar(dest, p.viewport || p.layout.viewport || null, p.layout.actualBoxes);
    }
    return { baseline: dest, baselineName: p.baselineName, actual: src, status: dryRun ? 'dry-run' : 'approved', issues: p.issues, test: p.test, step: p.step };
  });
}
