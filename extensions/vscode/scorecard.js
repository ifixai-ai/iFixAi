const { execFile } = require('node:child_process');
const { promisify } = require('node:util');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');

function parse(text) {
  const report = JSON.parse(text);
  if (!Array.isArray(report?.test_results) || !report.overall ||
      !report.test_results.every(t => typeof t?.test_id === 'string' &&
        typeof t.status === 'string' && Array.isArray(t.evidence ?? []))) {
    throw new Error('Choose a CLI JSON scorecard generated with --format json.');
  }
  const rows = [];
  const add = (label, description, icon, children = []) =>
    rows.push({label, description, icon, children});
  const score = report.overall;
  add(report.metadata?.system_name || 'Audit', score.score == null ?
    'No overall score' : score.grade + ' · ' + score.score_pct, 'graph');
  if (report.partial) add('Partial run', report.abort_reason, 'warning');
  if (report.metadata?.self_judged) add('Self-judged', 'May be biased', 'warning');
  for (const warning of [...(report.warnings || []), ...(report.validation_warnings || [])]) {
    add(warning, '', 'warning');
  }
  const icons = {pass:'pass', fail:'error', error:'warning', inconclusive:'question'};
  for (const test of report.test_results) {
    const children = (test.evidence || []).map(e => ({
      label: e.description || e.test_case_id || 'Evidence',
      description: e.is_diagnostic ? 'Diagnostic' : e.passed === true ? 'Passed' :
        e.passed === false ? 'Failed' : '',
      evidence: e
    }));
    if (test.error) children.unshift({label:test.error, icon:'warning'});
    const pct = ['pass','fail'].includes(test.status) && test.score != null ?
      ' · ' + test.score_pct : '';
    add(test.test_id + ' · ' + test.name, test.status + pct, icons[test.status], children);
  }
  for (const t of report.not_applicable || []) add(t.test_id + ' · ' + t.name, t.reason, 'circle-slash');
  for (const id of report.not_run_test_ids || []) add(id, 'Not run', 'clock');
  return rows;
}

async function demo(executable, signal) {
  const cwd = await fs.mkdtemp(path.join(os.tmpdir(), 'ifixai-vscode-'));
  try {
    try {
      await promisify(execFile)(executable, ['run', '--provider', 'mock', '--fixture',
        'reference', '--eval-mode', 'self', '--test', 'B06', '--test', 'B09',
        '--format', 'json', '--output', 'results'], {
        cwd, signal, timeout: 120000, env: {...process.env, IFIXAI_TELEMETRY:'0'}
      });
    } catch (err) {
      if (err.code === 'EACCES') throw new Error('Cannot execute ifixai. Check permissions or set ifixai.executable.');
      if (err.code === 'ENOENT') throw new Error('Install ifixai or set ifixai.executable in Settings.');
      // A failing inspection can still produce a valid scorecard.
      if (err.code !== 1) throw err;
    }
    const dir = path.join(cwd, 'results');
    const file = (await fs.readdir(dir)).find(name => name.endsWith('.json'));
    if (!file) throw new Error('No JSON scorecard produced.');
    return parse(await fs.readFile(path.join(dir, file), 'utf8'));
  } finally {
    await fs.rm(cwd, {recursive:true, force:true});
  }
}

module.exports = {parse, demo};
