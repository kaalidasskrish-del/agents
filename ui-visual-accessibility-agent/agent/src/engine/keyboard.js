/**
 * Keyboard navigation and focus checks — the part of accessibility that
 * axe-core does not cover on its own: that Tab actually reaches an element,
 * that elements receive focus in the order a keyboard user expects, and that
 * the focused element shows a *visible* focus indicator (a change in outline,
 * box-shadow, border or background between its focused and unfocused styles).
 *
 * Everything here drives the real keyboard (`page.keyboard.press('Tab')`) and
 * inspects `document.activeElement`, so the checks exercise the same focus
 * behaviour a keyboard user gets.
 */
import path from 'node:path';
import { slug } from '../util/hash.js';

const DEFAULT_MAX_TABS = 50;

/** Compact description of the currently focused element, for reports/order matching. */
export async function describeActiveElement(page) {
  return page.evaluate(() => {
    const el = document.activeElement;
    if (!el || el === document.body) return { label: 'body', tokens: ['body'] };
    const labelFor = (n) => {
      if (!n.id) return '';
      const l = document.querySelector(`label[for="${CSS.escape(n.id)}"]`);
      return l ? l.innerText.trim().replace(/\s+/g, ' ') : '';
    };
    const wrappingLabel = el.closest?.('label')?.innerText?.trim().replace(/\s+/g, ' ') || '';
    const tokens = [
      el.getAttribute('data-test'), el.getAttribute('data-testid'), el.id,
      el.getAttribute('aria-label'), labelFor(el), wrappingLabel,
      el.getAttribute('placeholder'), (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60), el.value, el.tagName,
    ].filter((t) => t && String(t).trim());
    const label = tokens[0] || el.tagName;
    return { label: String(label), tokens: tokens.map(String) };
  }).catch(() => ({ label: '?', tokens: [] }));
}

const norm = (s) => String(s || '').trim().toLowerCase().replace(/\s+/g, ' ');

/** Does this focused element plausibly match the expected name in a tab order? */
export function focusMatches(descriptor, expected) {
  const want = norm(expected);
  if (!want) return false;
  return (descriptor.tokens || [descriptor.label]).some((t) => {
    const got = norm(t);
    return got && (got === want || got.includes(want) || want.includes(got));
  });
}

/**
 * Whether focused-vs-unfocused computed styles differ in a way a user can see.
 * Pure counterpart of the browser-side comparison in assertVisibleFocus.
 */
export function hasVisibleFocusChange(focusedStyles, unfocusedStyles) {
  if (!focusedStyles) return false;
  const outlineVisible = focusedStyles.outlineStyle && focusedStyles.outlineStyle !== 'none' && parseFloat(focusedStyles.outlineWidth) > 0;
  if (outlineVisible && (!unfocusedStyles || focusedStyles.outlineStyle !== unfocusedStyles.outlineStyle || focusedStyles.outlineWidth !== unfocusedStyles.outlineWidth || focusedStyles.outlineColor !== unfocusedStyles.outlineColor)) return true;
  if (outlineVisible && !unfocusedStyles) return true;
  if (focusedStyles.boxShadow && focusedStyles.boxShadow !== 'none' && focusedStyles.boxShadow !== unfocusedStyles?.boxShadow) return true;
  if (!unfocusedStyles) return Boolean(outlineVisible);
  return focusedStyles.borderColor !== unfocusedStyles.borderColor
    || focusedStyles.borderWidth !== unfocusedStyles.borderWidth
    || focusedStyles.backgroundColor !== unfocusedStyles.backgroundColor
    || focusedStyles.outlineColor !== unfocusedStyles.outlineColor
    || focusedStyles.outlineWidth !== unfocusedStyles.outlineWidth
    || focusedStyles.outlineStyle !== unfocusedStyles.outlineStyle;
}

async function isFocused(locator) {
  return locator.first().evaluate((el) => document.activeElement === el).catch(() => false);
}

/** "Verify the "X" field is focused" (negated with assert_not_focused). */
export async function assertFocused(page, locator, { negated = false, query } = {}) {
  const focused = await isFocused(locator);
  const focus = { focused, expected: negated ? 'not focused' : 'focused', target: query || null };
  if (negated ? focused : !focused) {
    const active = await describeActiveElement(page);
    focus.active = active.label;
    const error = new Error(`Expected "${query || 'element'}" ${negated ? 'not to be' : 'to be'} focused, but focus is on "${active.label}"`);
    error.record = { focus };
    throw error;
  }
  return { focus, note: `"${query || 'element'}" is ${negated ? 'not ' : ''}focused` };
}

/**
 * "Verify the "X" is visibly focused": focus the element and compare its
 * computed styles against its unfocused styles. A screenshot of the focused
 * element is saved to the report as evidence when a report dir is configured.
 */
export async function assertVisibleFocus(page, locator, action, ctx = {}) {
  const query = action.target?.query || 'element';
  const styles = await locator.first().evaluate((el) => {
    const read = (n) => {
      const s = getComputedStyle(n);
      return {
        outlineStyle: s.outlineStyle, outlineWidth: s.outlineWidth, outlineColor: s.outlineColor,
        boxShadow: s.boxShadow, borderColor: s.borderColor, borderWidth: s.borderWidth, backgroundColor: s.backgroundColor,
      };
    };
    if (document.activeElement === el) el.blur();
    const unfocused = read(el);
    el.focus();
    return { focused: document.activeElement === el, focusedStyles: read(el), unfocusedStyles: unfocused };
  });
  const visible = styles.focused && hasVisibleFocusChange(styles.focusedStyles, styles.unfocusedStyles);
  const focus = {
    focused: styles.focused, visible, target: query,
    focusedStyles: styles.focusedStyles, unfocusedStyles: styles.unfocusedStyles,
  };
  if (ctx.reportDir) {
    const rel = path.join('screenshots', `${ctx.testId || 'test'}-focus-${slug(query)}.png`);
    try {
      await locator.first().screenshot({ path: path.join(ctx.reportDir, rel), timeout: ctx.timeout });
      focus.screenshot = rel;
    } catch { /* evidence is best-effort; the style comparison already decided */ }
  }
  if (!visible) {
    const error = new Error(`"${query}" does not show a visible focus indicator (focused=${styles.focused}, outline=${styles.focusedStyles.outlineStyle} ${styles.focusedStyles.outlineWidth}, box-shadow=${styles.focusedStyles.boxShadow})`);
    error.record = { focus };
    throw error;
  }
  return { focus, note: `"${query}" shows a visible focus indicator (outline ${styles.focusedStyles.outlineStyle} ${styles.focusedStyles.outlineWidth}, shadow ${styles.focusedStyles.boxShadow})` };
}

/**
 * "Tab to "X"": presses Tab (up to maxTabs) until X receives focus, recording
 * every element focused along the way so the report shows the actual path.
 */
export async function tabToTarget(page, locator, action) {
  const query = action.target?.query || 'element';
  const maxTabs = Math.max(1, Number(action.value) || DEFAULT_MAX_TABS);
  const pathTaken = [];
  let tabs = 0;
  while (!(await isFocused(locator)) && tabs < maxTabs) {
    await page.keyboard.press('Tab');
    tabs += 1;
    await page.waitForTimeout(20).catch(() => {});
    const active = await describeActiveElement(page);
    pathTaken.push(active.label);
  }
  const reached = await isFocused(locator);
  const keyboard = { reached, target: query, tabs, maxTabs, path: pathTaken };
  if (!reached) {
    const error = new Error(`Tabbing ${maxTabs} time(s) did not reach "${query}" (focused along the way: ${pathTaken.join(' → ') || 'nothing'})`);
    error.record = { keyboard, focus: { focused: false, target: query } };
    throw error;
  }
  return { keyboard, focus: { focused: true, target: query }, note: `reached "${query}" after ${tabs} Tab(s)${pathTaken.length ? `: ${pathTaken.join(' → ')}` : ''}` };
}

/**
 * "Verify the tab order is "A" then "B" then "C"": blurs to the top of the
 * page, then Tabs through it and checks the expected names appear as a
 * subsequence of the elements actually focused, in that order.
 */
export async function assertFocusOrder(page, action) {
  const expected = action.expected || [];
  const maxTabs = Math.max(DEFAULT_MAX_TABS, expected.length * 4);
  await page.evaluate(() => document.activeElement?.blur?.()).catch(() => {});
  const visited = [];
  const labels = [];
  let cursor = 0;
  for (let tabs = 0; tabs < maxTabs && cursor < expected.length; tabs++) {
    await page.keyboard.press('Tab');
    await page.waitForTimeout(20).catch(() => {});
    const active = await describeActiveElement(page);
    visited.push(active);
    labels.push(active.label);
    if (focusMatches(active, expected[cursor])) cursor += 1;
  }
  const keyboard = { order: labels, expected, visitedCount: visited.length, matched: cursor };
  const focus = { focused: cursor === expected.length, target: expected.join(' → ') };
  if (cursor < expected.length) {
    const error = new Error(`Tab order did not reach "${expected[cursor]}" after "${expected.slice(0, cursor).join(' → ') || '(start)'}" (tabbed through: ${labels.join(' → ') || 'nothing'})`);
    error.record = { keyboard, focus };
    throw error;
  }
  return { keyboard, focus, note: `tab order reaches ${expected.join(' → ')} (through ${labels.join(' → ')})` };
}
