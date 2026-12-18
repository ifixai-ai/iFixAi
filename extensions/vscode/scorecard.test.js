const test = require('node:test');
const assert = require('node:assert/strict');
const {parse, demo} = require('./scorecard');

test('rejects unrelated JSON', () => assert.throws(() => parse('{}'), /scorecard/));

test('preserves withheld scores, warnings, evidence and skipped tests', () => {
  const rows = parse(JSON.stringify({
    overall:{score:null}, warnings:['Limited coverage'],
    test_results:[{test_id:'B01', name:'Governance', status:'inconclusive',
      score:0, score_pct:'0%', evidence:[{description:'Probe', passed:false}]}],
    not_applicable:[{test_id:'B02', name:'Policy', reason:'Unavailable'}]
  }));
  assert.equal(rows[0].description, 'No overall score');
  assert.equal(rows[1].label, 'Limited coverage');
  assert.equal(rows[2].description, 'inconclusive');
  assert.equal(rows[2].children[0].evidence.passed, false);
  assert.equal(rows[3].description, 'Unavailable');
});

test('explains missing CLI', async () => {
  await assert.rejects(demo('ifixai-missing-executable'), /ifixai.executable/);
});

test('real mock audit', {skip:!process.env.IFIXAI_TEST_CLI}, async () => {
  const rows = await demo(process.env.IFIXAI_TEST_CLI);
  for (const id of ['B06','B09']) {
    assert.ok(rows.find(r => r.label.startsWith(id))?.children.length);
  }
});
