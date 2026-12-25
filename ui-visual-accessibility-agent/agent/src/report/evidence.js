/**
 * Combined visual + accessibility + keyboard evidence for one test/run.
 *
 * The engines find facts (pixels differed, elements moved/vanished, axe
 * violations by impact, focus problems); this module combines them into the
 * questions a human reviewer actually answers — is the change acceptable,
 * does it affect users, should it block the release — as a deterministic
 * recommendation derived only from those facts. Business impact is never
 * invented: it is reported as requiring human assessment whenever there is
 * anything to review.
 */

const KEYBOARD_TYPES = new Set(['tab_to', 'assert_focus_order', 'assert_focused', 'assert_not_focused', 'assert_visible_focus']);

export function summarizeTestEvidence(test) {
  const steps = test.steps || [];
  const visualSteps = steps.filter((s) => s.visual);
  const mismatches = visualSteps.filter((s) => s.visual.status === 'mismatch' || s.visual.status === 'missing');
  const ratios = visualSteps.map((s) => s.visual.ratio).filter((r) => r != null);
  const movedCount = visualSteps.reduce((n, s) => n + (s.visual.layout?.moved?.length || 0), 0);
  const maxLayoutShiftPx = visualSteps.reduce((max, s) => Math.max(max, s.visual.layout?.maxShiftPx || 0), 0);
  const missingElements = [...new Set(visualSteps.flatMap((s) => s.visual.layout?.missing || s.visual.missingElements || []))];
  const viewports = [...new Set(steps.flatMap((s) => {
    const v = s.visual?.viewport || s.viewport;
    return v ? [`${v.width}x${v.height}`] : [];
  }))];
  const issues = [...new Set(visualSteps.flatMap((s) => s.visual.issues || []))];

  const a11ySteps = steps.filter((s) => s.a11y);
  const byImpact = {};
  let failingViolations = 0;
  let criticalFailing = 0;
  let seriousOrCritical = 0;
  for (const s of a11ySteps) {
    failingViolations += s.a11y.failing || 0;
    for (const v of s.a11y.violations || []) {
      byImpact[v.impact || 'unknown'] = (byImpact[v.impact || 'unknown'] || 0) + (v.nodes?.length || 1);
      if ((s.a11y.failing || 0) > 0 && v.impact === 'critical') criticalFailing += v.nodes?.length || 1;
      if ((s.a11y.failing || 0) > 0 && (v.impact === 'serious' || v.impact === 'critical')) seriousOrCritical += v.nodes?.length || 1;
    }
  }

  const keyboardSteps = steps.filter((s) => KEYBOARD_TYPES.has(s.type) || s.keyboard || s.focus);
  const keyboardFailures = keyboardSteps.filter((s) => s.status === 'failed').length;
  const focusInvisible = steps.filter((s) => s.type === 'assert_visible_focus' && (s.status === 'failed' || s.focus?.visible === false)).length;

  const pendingApprovals = mismatches
    .filter((s) => s.visual.pendingApproval?.baselineName)
    .map((s) => ({
      baseline: s.visual.pendingApproval.baseline,
      baselineName: s.visual.pendingApproval.baselineName,
      actual: s.visual.pendingApproval.actual,
      ratio: s.visual.pendingApproval.ratio,
      issues: s.visual.pendingApproval.issues || s.visual.issues || [],
      test: test.name, step: s.text,
    }));

  const blockers = [];
  if (criticalFailing) blockers.push(`${criticalFailing} critical accessibility violation(s)`);
  if (missingElements.length) blockers.push(`${missingElements.length} missing element(s): ${missingElements.slice(0, 3).join(', ')}`);
  const needsReview = mismatches.length > 0 || failingViolations > 0 || movedCount > 0 || keyboardFailures > 0 || focusInvisible > 0;
  const verdict = blockers.length ? 'block' : needsReview ? 'review' : 'pass';

  const uxParts = [];
  if (maxLayoutShiftPx) uxParts.push(`layout shifted by up to ${maxLayoutShiftPx}px (${movedCount} element(s) moved)`);
  if (missingElements.length) uxParts.push(`${missingElements.length} element(s) missing from the page`);
  if (seriousOrCritical) uxParts.push(`${seriousOrCritical} serious/critical accessibility violation(s)`);
  if (focusInvisible) uxParts.push('focus is not visibly shown to keyboard users');
  if (keyboardFailures) uxParts.push('keyboard navigation did not reach its target');
  if (mismatches.length && !uxParts.length) uxParts.push('pixels changed without a layout or accessibility explanation');

  return {
    verdict,
    recommendation: verdict === 'block'
      ? `Block the release until a human has reviewed: ${blockers.join('; ')}.`
      : verdict === 'review'
        ? 'Human review required before accepting: inspect the diff/violations evidence, then fix the cause or approve the new baselines.'
        : 'No visual, accessibility or keyboard evidence needs a human decision.',
    questions: {
      acceptable: verdict === 'pass' ? 'yes — nothing is pending a decision' : 'pending human decision (see evidence below)',
      userExperience: uxParts.length ? uxParts.join('; ') : 'no user-facing change detected',
      businessImpact: verdict === 'pass' ? 'none detected' : 'requires human assessment — the tools measure the change, not its business value',
      shouldBlockRelease: verdict === 'block' ? 'yes' : verdict === 'review' ? 'until fixed or explicitly approved' : 'no',
    },
    visual: {
      checks: visualSteps.length,
      mismatches: mismatches.length,
      baselinesCreated: visualSteps.filter((s) => s.visual.status === 'baseline created').length,
      baselinesUpdated: visualSteps.filter((s) => s.visual.status === 'baseline updated').length,
      worstRatio: ratios.length ? Math.max(...ratios) : null,
      viewports, issues, movedCount, maxLayoutShiftPx, missingElements,
    },
    accessibility: {
      checks: a11ySteps.length,
      failingViolations,
      ignored: a11ySteps.reduce((n, s) => n + (s.a11y.ignored || 0), 0),
      criticalFailing, seriousOrCritical, byImpact,
    },
    keyboard: { checks: keyboardSteps.length, failures: keyboardFailures, focusInvisible },
    pendingApprovals,
  };
}

const VERDICT_RANK = { pass: 0, review: 1, block: 2 };

export function summarizeEvidence(results = []) {
  const perTest = results.map((t) => ({ suite: t.suite, name: t.name, status: t.status, evidence: t.evidence || summarizeTestEvidence(t) }));
  const worst = perTest.reduce((worst, t) => (VERDICT_RANK[t.evidence.verdict] > VERDICT_RANK[worst] ? t.evidence.verdict : worst), 'pass');
  return {
    verdict: worst,
    tests: perTest,
    testsNeedingReview: perTest.filter((t) => t.evidence.verdict !== 'pass').map((t) => t.name),
    pendingApprovals: perTest.flatMap((t) => t.evidence.pendingApprovals),
    visual: {
      checks: perTest.reduce((n, t) => n + t.evidence.visual.checks, 0),
      mismatches: perTest.reduce((n, t) => n + t.evidence.visual.mismatches, 0),
      viewports: [...new Set(perTest.flatMap((t) => t.evidence.visual.viewports))],
      maxLayoutShiftPx: perTest.reduce((max, t) => Math.max(max, t.evidence.visual.maxLayoutShiftPx), 0),
      missingElements: [...new Set(perTest.flatMap((t) => t.evidence.visual.missingElements))],
    },
    accessibility: {
      checks: perTest.reduce((n, t) => n + t.evidence.accessibility.checks, 0),
      failingViolations: perTest.reduce((n, t) => n + t.evidence.accessibility.failingViolations, 0),
      criticalFailing: perTest.reduce((n, t) => n + t.evidence.accessibility.criticalFailing, 0),
      byImpact: perTest.reduce((acc, t) => {
        for (const [k, v] of Object.entries(t.evidence.accessibility.byImpact)) acc[k] = (acc[k] || 0) + v;
        return acc;
      }, {}),
    },
    keyboard: {
      checks: perTest.reduce((n, t) => n + t.evidence.keyboard.checks, 0),
      failures: perTest.reduce((n, t) => n + t.evidence.keyboard.failures, 0),
    },
  };
}
