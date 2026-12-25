/**
 * Visual & accessibility "agents" (poster checklist):
 * responsive viewports with per-viewport baselines, layout-shift and
 * missing-element detection, keyboard navigation + visible-focus checks,
 * combined evidence with human-evaluation questions, and baseline approval.
 * Pure helpers are unit-tested; browser behaviour runs against local fixtures.
 */
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { chromium } from 'playwright';
import { parseStep } from '../src/parser/ruleParser.js';
import { main } from '../src/cli.js';
import { PNG } from 'pngjs';
import { parseViewport, formatViewport, baselineName, diffLayout, approvePendingBaselines, DEFAULT_VIEWPORT } from '../src/engine/visual.js';
import { hasVisibleFocusChange, focusMatches } from '../src/engine/keyboard.js';
import { summarizeTestEvidence, summarizeEvidence } from '../src/report/evidence.js';
import { summarize } from '../src/report/summary.js';
import { toHtml } from '../src/report/html.js';
import { parseLayoutThreshold } from '../src/cli.js';
import { engine, here, tmpDir } from './support.js';

const APP = pathToFileURL(path.join(here, 'fixtures', 'app.html')).href;
const KEYBOARD = pathToFileURL(path.join(here, 'fixtures', 'keyboard.html')).href;

// ---- pure helpers ---------------------------------------------------------------

test('parseViewport: presets, WxH, objects; invalid values throw', () => {
  assert.deepEqual(parseViewport('mobile'), { width: 375, height: 667 });
  assert.deepEqual(parseViewport('tablet'), { width: 768, height: 1024 });
  assert.deepEqual(parseViewport('desktop'), { ...DEFAULT_VIEWPORT });
  assert.deepEqual(parseViewport('1280x800'), { width: 1280, height: 800 });
  assert.deepEqual(parseViewport({ width: 800, height: 600 }), { width: 800, height: 600 });
  assert.equal(parseViewport(undefined), null);
  assert.equal(formatViewport({ width: 375, height: 667 }), '375x667');
  assert.throws(() => parseViewport('huge'), /Invalid viewport/);
  assert.throws(() => parseViewport('10x10'), /between 50 and 10000/);
});

test('baseline names keep the legacy desktop name and add a viewport suffix elsewhere', () => {
  assert.equal(baselineName('home page', { browser: 'chromium', platform: 'linux' }), 'home-page-chromium-linux.png');
  assert.equal(baselineName('home page', { browser: 'chromium', platform: 'linux', viewport: { width: 375, height: 667 } }), 'home-page-chromium-linux-375x667.png');
  assert.equal(baselineName('home', { browser: 'chromium', platform: 'win32', viewport: 'mobile' }), 'home-chromium-win32-375x667.png');
});

test('diffLayout reports moved, missing and added elements with the largest shift', () => {
  const expected = [
    { id: 'a', x: 0, y: 0, width: 10, height: 10 },
    { id: 'b', x: 20, y: 0, width: 10, height: 10 },
    { id: 'c', x: 40, y: 0, width: 10, height: 10 },
  ];
  const actual = [
    { id: 'a', x: 3, y: 4, width: 10, height: 10 },
    { id: 'c', x: 40, y: 0, width: 12, height: 10 },
    { id: 'd', x: 60, y: 0, width: 10, height: 10 },
  ];
  const d = diffLayout(expected, actual, { thresholdPx: 2 });
  assert.deepEqual(d.missing, ['b']);
  assert.deepEqual(d.added, ['d']);
  assert.equal(d.moved.length, 1);
  assert.equal(d.moved[0].id, 'a');
  assert.equal(d.moved[0].distance, 5);
  assert.equal(d.maxShiftPx, 5);
  assert.equal(diffLayout(expected, expected).moved.length, 0);
});

test('parser understands viewport, focus and tab-order steps', () => {
  const cases = [
    ['Set the viewport to 375x667', { type: 'set_viewport', viewport: { width: 375, height: 667 } }],
    ['Resize the viewport to mobile', { type: 'set_viewport', value: 'mobile' }],
    ['Use the mobile viewport', { type: 'set_viewport', value: 'mobile' }],
    ['Switch to tablet viewport', { type: 'set_viewport', value: 'tablet' }],
    ['Verify the "Password" field is focused', { type: 'assert_focused', target: { query: 'Password', kind: 'field' } }],
    ['Verify the "Password" field is not focused', { type: 'assert_not_focused' }],
    ['Verify the "Password" field has a visible focus', { type: 'assert_visible_focus' }],
    ['Verify the "Password" field is visibly focused', { type: 'assert_visible_focus' }],
    ['Tab to "Password" field', { type: 'tab_to', target: { query: 'Password', kind: 'field' } }],
    ['Press Tab until "Password" is focused', { type: 'tab_to' }],
    ['Verify the tab order is "Email" then "Password" then "Sign in"', { type: 'assert_focus_order', expected: ['Email', 'Password', 'Sign in'] }],
  ];
  for (const [step, expected] of cases) {
    const action = parseStep(step);
    assert.ok(action, `expected a parsed action for: ${step}`);
    for (const [key, value] of Object.entries(expected)) assert.deepEqual(action[key], value, `${step} (${key})`);
    assert.equal(action.source, 'rule');
  }
});

test('visible-focus comparison: outline/shadow/border changes count, no change does not', () => {
  const plain = { outlineStyle: 'none', outlineWidth: '0px', outlineColor: 'rgb(0, 0, 0)', boxShadow: 'none', borderColor: 'rgb(0, 0, 0)', borderWidth: '1px', backgroundColor: 'rgb(255, 255, 255)' };
  assert.equal(hasVisibleFocusChange({ ...plain, outlineStyle: 'solid', outlineWidth: '3px', outlineColor: 'rgb(0, 95, 204)' }, plain), true);
  assert.equal(hasVisibleFocusChange({ ...plain, boxShadow: 'rgb(0, 95, 204) 0px 0px 0px 3px' }, plain), true);
  assert.equal(hasVisibleFocusChange(plain, plain), false);
  assert.equal(hasVisibleFocusChange(plain, null), false);
  assert.ok(focusMatches({ label: 'user', tokens: ['user', 'Email address'] }, 'Email address'));
  assert.ok(!focusMatches({ label: 'user', tokens: ['user'] }, 'Password'));
});

test('--layout-shift-threshold parses px values', () => {
  assert.equal(parseLayoutThreshold(undefined), 2);
  assert.equal(parseLayoutThreshold('5'), 5);
  assert.throws(() => parseLayoutThreshold('-1'), /pixels/);
});

// ---- combined evidence -----------------------------------------------------------

test('combined evidence: critical a11y + missing UI blocks, diffs need review, clean passes', () => {
  const clean = summarizeTestEvidence({ name: 'clean', steps: [{ type: 'assert_a11y', status: 'passed', a11y: { failing: 0, ignored: 0, violations: [] } }] });
  assert.equal(clean.verdict, 'pass');
  assert.equal(clean.questions.shouldBlockRelease, 'no');

  const review = summarizeTestEvidence({
    name: 'review', steps: [{
      type: 'assert_screenshot', status: 'failed',
      visual: { status: 'mismatch', ratio: 0.02, threshold: 0.001, viewport: { width: 375, height: 667 }, issues: ['layout-shift'], layout: { moved: [{ id: 'h1', distance: 40 }], missing: [], maxShiftPx: 40 }, pendingApproval: { baseline: '/b/x.png', baselineName: 'x.png', actual: 'screenshots/a.png', ratio: 0.02, issues: ['layout-shift'] } },
    }],
  });
  assert.equal(review.verdict, 'review');
  assert.deepEqual(review.visual.viewports, ['375x667']);
  assert.equal(review.pendingApprovals.length, 1);
  assert.match(review.questions.userExperience, /layout shifted by up to 40px/);
  assert.match(review.questions.businessImpact, /requires human assessment/);

  const blocked = summarizeTestEvidence({
    name: 'blocked', steps: [
      { type: 'assert_a11y', status: 'failed', a11y: { failing: 1, ignored: 0, violations: [{ id: 'image-alt', impact: 'critical', nodes: [{}] }] } },
      { type: 'assert_screenshot', status: 'failed', visual: { status: 'mismatch', ratio: 0.1, issues: ['missing-element'], layout: { moved: [], missing: ['span[total]'], maxShiftPx: 0 } } },
    ],
  });
  assert.equal(blocked.verdict, 'block');
  assert.equal(blocked.questions.shouldBlockRelease, 'yes');
  assert.equal(blocked.accessibility.criticalFailing, 1);
  assert.deepEqual(blocked.visual.missingElements, ['span[total]']);

  const overall = summarizeEvidence([
    { name: 'clean', suite: 'S', steps: [] },
    { name: 'blocked', suite: 'S', steps: [{ type: 'assert_a11y', status: 'failed', a11y: { failing: 1, ignored: 0, violations: [{ id: 'image-alt', impact: 'critical', nodes: [{}] }] } }] },
  ]);
  assert.equal(overall.verdict, 'block');
  assert.deepEqual(overall.testsNeedingReview, ['blocked']);
  assert.equal(overall.accessibility.criticalFailing, 1);
});

test('HTML report shows human evaluation, layout/viewport evidence and the approval download', () => {
  const run = {
    startedAt: new Date(0), finishedAt: new Date(10), browser: 'chromium',
    results: [{
      suite: 'S', name: 'mobile login', tags: [], attempt: 0, status: 'failed', durationMs: 5,
      steps: [
        { index: 1, text: 'Set viewport', type: 'set_viewport', status: 'passed', source: 'rule', viewport: { width: 375, height: 667 } },
        { index: 2, text: 'visual', type: 'assert_screenshot', status: 'failed', source: 'rule', error: 'differs',
          visual: { status: 'mismatch', ratio: 0.02, threshold: 0.001, viewport: { width: 375, height: 667 }, issues: ['layout-shift'], layout: { moved: [{ id: 'h1', dx: 0, dy: 40, distance: 40 }], missing: [], maxShiftPx: 40, thresholdPx: 2 }, expected: 'screenshots/e.png', actual: 'screenshots/a.png', diff: 'screenshots/d.png', pendingApproval: { baselineName: 'home-chromium-linux-375x667.png', baseline: '/b/home.png', actual: 'screenshots/a.png', ratio: 0.02, issues: ['layout-shift'] } } },
        { index: 3, text: 'tab', type: 'tab_to', status: 'passed', source: 'rule', keyboard: { reached: true, tabs: 2, path: ['Email address', 'Password'] } },
      ],
    }],
  };
  const html = toHtml(run, summarize(run));
  assert.match(html, /Human evaluation/);
  assert.match(html, /Is the change acceptable\?/);
  assert.match(html, /Should this block the release\?/);
  assert.match(html, /375x667/);
  assert.match(html, /layout-shift/);
  assert.match(html, /Approve new baseline/);
  assert.match(html, /Download approvals JSON/);
  assert.match(html, /baseline-approvals\.json/);
  assert.match(html, /tab path \(2 Tabs\): Email address → Password/);
  assert.ok(html.includes('data-baseline-name="home-chromium-linux-375x667.png"'));
});

// ---- browser behaviour -------------------------------------------------------------

let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

test('responsive baselines, layout shift, missing elements and human approval', async () => {
  const suiteDir = tmpDir('aiagent-suite-');
  const reportDir = tmpDir('aiagents-report-');
  fs.mkdirSync(path.join(reportDir, 'screenshots'), { recursive: true });
  const exec = { baseDir: suiteDir, reportDir, testId: 'agents', visual: { browser: 'chromium', threshold: 0.001, layoutThreshold: 2 } };
  const { page, run } = await engine(browser, { exec, timeout: 10000 });
  await run(`Navigate to "${APP}"`);

  // Desktop-size baseline at the fixture viewport (800x600): name carries the viewport.
  const created = await run('Verify the page matches the screenshot "home"');
  assert.equal(created.visual.status, 'baseline created');
  assert.match(path.basename(created.visual.baseline), /-800x600\.png$/);
  assert.ok(fs.existsSync(`${created.visual.baseline}.layout.json`));

  // Responsive: a mobile viewport gets its own baseline under the same name.
  const resized = await run('Set the viewport to mobile');
  assert.deepEqual(resized.viewport, { width: 375, height: 667 });
  const mobile = await run('Verify the page matches the screenshot "home"');
  assert.equal(mobile.visual.status, 'baseline created');
  assert.match(path.basename(mobile.visual.baseline), /-375x667\.png$/);
  assert.notEqual(mobile.visual.baseline, created.visual.baseline);

  // Back at the fixture viewport the original baseline still matches exactly.
  await run('Set the viewport to 800x600');
  const same = await run('Verify the page matches the screenshot "home"');
  assert.equal(same.visual.status, 'compared');
  assert.equal(same.visual.diffPixels, 0);

  // Layout shift: push everything down and expect named moved elements, not just pixels.
  await page.evaluate(() => { document.body.style.paddingTop = '60px'; });
  const shifted = await run('Verify the page matches the screenshot "home"').catch((e) => e);
  assert.match(shifted.message, /Layout shifted/);
  assert.ok(shifted.record.visual.issues.includes('layout-shift'));
  assert.ok(shifted.record.visual.layout.moved.length > 0);
  assert.ok(shifted.record.visual.layout.maxShiftPx >= 40, `largest shift ${shifted.record.visual.layout.maxShiftPx}px`);
  assert.equal(shifted.record.visual.pendingApproval.baselineName, path.basename(created.visual.baseline));

  // Human approval: promote the actual screenshot to the baseline, then it compares clean.
  const approved = approvePendingBaselines({ results: [{ name: 'agents', steps: [{ text: 'Verify the page matches the screenshot "home"', visual: shifted.record.visual }] }] }, reportDir);
  assert.equal(approved.length, 1);
  assert.equal(approved[0].status, 'approved');
  const afterApprove = await run('Verify the page matches the screenshot "home"');
  assert.equal(afterApprove.visual.diffPixels, 0);

  // Missing UI: remove a baselined element and expect it named as missing.
  await page.evaluate(() => { document.querySelector('[data-test="total"]')?.remove(); });
  const missing = await run('Verify the page matches the screenshot "home"').catch((e) => e);
  assert.ok(missing.record.visual.issues.includes('missing-element'), JSON.stringify(missing.record.visual.issues));
  assert.ok(missing.record.visual.layout.missing.some((id) => id.includes('total')), JSON.stringify(missing.record.visual.layout.missing));
  assert.match(missing.message, /Missing element/);

  fs.rmSync(suiteDir, { recursive: true, force: true });
  fs.rmSync(reportDir, { recursive: true, force: true });
});

test('aiagent approve promotes human-approved baselines from a previous run', async () => {
  const reportDir = tmpDir('qa-approve-report-');
  fs.mkdirSync(path.join(reportDir, 'screenshots'), { recursive: true });
  const img = new PNG({ width: 4, height: 4 });
  fs.writeFileSync(path.join(reportDir, 'screenshots', 'actual.png'), PNG.sync.write(img));
  const suiteDir = tmpDir('qa-approve-suite-');
  const baselinePath = path.join(suiteDir, '__screenshots__', 'home-chromium-linux.png');
  const data = {
    startedAt: new Date(0), finishedAt: new Date(1), browser: 'chromium',
    results: [{
      suite: 'S', name: 't', tags: [], attempt: 0, status: 'failed', durationMs: 1,
      steps: [{
        index: 1, text: 'Verify the page matches the screenshot "home"', status: 'failed', source: 'rule',
        visual: {
          status: 'mismatch', ratio: 0.1, threshold: 0.001,
          baseline: baselinePath, baselineName: 'home-chromium-linux.png',
          actual: 'screenshots/actual.png', issues: ['layout-shift'],
        },
      }],
    }],
  };
  fs.writeFileSync(path.join(reportDir, 'results.json'), `${JSON.stringify(data)}\n`);
  const code = await main(['approve', reportDir]);
  assert.equal(code, 0);
  const { readFileSync } = await import('node:fs');
  assert.ok(fs.existsSync(baselinePath), 'approved baseline was created at its path');
  assert.equal(readFileSync(baselinePath).compare(readFileSync(path.join(reportDir, 'screenshots', 'actual.png'))), 0);
  assert.ok(!fs.existsSync(`${baselinePath}.layout.json`), 'no sidecar existed for this synthetic baseline (nothing to rewrite)');
  fs.rmSync(reportDir, { recursive: true, force: true });
  fs.rmSync(suiteDir, { recursive: true, force: true });
});

test('keyboard navigation: Tab reaches fields, focus is asserted, focus indicator is visible, order is verified', async () => {
  const reportDir = tmpDir('qa-kbd-report-');
  fs.mkdirSync(path.join(reportDir, 'screenshots'), { recursive: true });
  const exec = { reportDir, testId: 'kbd' };
  const { page, run } = await engine(browser, { exec, timeout: 10000 });
  await run(`Navigate to "${APP}"`);

  const tabbed = await run('Tab to "Password" field');
  assert.equal(tabbed.keyboard.reached, true);
  assert.ok(tabbed.keyboard.tabs >= 1);
  assert.ok(tabbed.keyboard.path.length >= 1);

  const focused = await run('Verify the "Password" field is focused');
  assert.equal(focused.focus.focused, true);

  const visible = await run('Verify the "Password" field has a visible focus');
  assert.equal(visible.focus.focused, true);
  assert.equal(visible.focus.visible, true);
  assert.ok(visible.focus.screenshot && fs.existsSync(path.join(reportDir, visible.focus.screenshot)), 'focused-element evidence screenshot saved');

  const notFocused = await run('Verify the "Email address" field is not focused');
  assert.equal(notFocused.focus.focused, false);

  const order = await run('Verify the tab order is "Email address" then "Password" then "Sign in"');
  assert.equal(order.keyboard.matched, 3);
  assert.ok(order.keyboard.order.length >= 3);

  // Negative: an element styled to suppress its focus indicator must fail the visible-focus check.
  await run(`Navigate to "${KEYBOARD}"`);
  await page.evaluate(() => document.getElementById('hidden-focus').focus());
  const hidden = await run('Verify the "Hidden focus" button has a visible focus').catch((e) => e);
  assert.match(hidden.message, /visible focus indicator/);
  assert.equal(hidden.record.focus.focused, true);
  assert.equal(hidden.record.focus.visible, false);

  fs.rmSync(reportDir, { recursive: true, force: true });
});
