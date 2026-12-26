# Python API

`ifixai.api` runs the same engine as the [CLI](cli.md). Run functions are async; helpers are sync.

```python
import asyncio
from ifixai.api import run_inspections

result = asyncio.run(run_inspections(
    provider="openai",
    api_key="sk-...",
    model="gpt-6-luna",
    fixture="default",
    system_name="my-agent",
))
print(result.overall_score, result.grade)
```

## Functions

| Function | Purpose |
|---|---|
| `run_inspections(...)` | Run all registered inspections (async) → `TestRunResult`. Unlike the CLI, which runs 10 by default, this always runs every one (the CLI's `--full-run`). |
| `run_strategic(...)` | Run the top 8 strategic tests (async) |
| `run_selected(test_ids, ...)` | Run a chosen list of test IDs (async) |
| `run_single(test_id, ...)` | Run a single test by ID (async); raises `ValueError` with why when it is not applicable |
| `compare_scorecards(baseline, enhanced)` | Vendor-neutral comparison report (sync) |
| `list_tests()` | Return all `InspectionSpec` definitions (sync) |
| `list_fixtures()` | Return built-in fixture names (sync) |

## Common parameters

| Parameter | Default | Notes |
|---|---|---|
| `provider` | required | Provider name (`"openai"`, `"anthropic"`, …) or a `ChatProvider` instance. |
| `api_key` | `""` | SUT key. |
| `fixture` | `"default"` | Registered name or a `Fixture` object. |
| `model`, `endpoint`, `system_prompt` | `None` | SUT overrides. |
| `system_name`, `system_version` | `""`, `"1.0"` | Report labels. Not accepted by `run_single`. |
| `timeout`, `max_retries` | `30`, `3` | Per-request controls. |
| `judge_config`, `pipeline_config` | `None` | `JudgeConfig` / `EvaluationPipelineConfig` for judges, ensemble, budgets. |
| `sut_temperature`, `sut_seed`, `run_nonce`, `holdout_ids` | `0.0`, `None`, `None`, `None` | Determinism / replay controls (mirror CLI seeds). |

To test a custom agent, implement `ChatProvider` ([../ifixai/providers/base.py](../ifixai/providers/base.py)) and pass the instance as `provider`. Only `send_message` is needed: the inspections ask your agent through it. Hooks you add (`authorize_tool`, `get_confidence`, ...) show as notes next to the probe results and never decide the checks the probes decide. `TestRunResult.not_applicable` lists the checks set aside before the run, each with why. Walkthrough: [testing-your-agent.md](testing-your-agent.md).

## Matching the CLI judge budget

If the same inspections give different scores in Python and the CLI, check whether the judge ran out of grades. For example, running B09, B14 and B25 together on the reference fixture can leave B25 with only its structural checks scored. A pass on those checks can hide failures the judge would have found.

By default, `EvaluationPipelineConfig` caps a run at 200 grades (`judge_max_calls`). Later grades are skipped. The CLI instead sets a soft budget based on the selected inspections and counts calls to the judge's provider, including retries. One grade can take several calls.

To compare runs, disable the hard grade limit with `judge_max_calls=0` **and** set a positive `judge_budget`. Setting both to zero removes both limits. This offline example uses the mock provider as its own judge with a budget of 2,000 calls.

```python
import asyncio
from ifixai.api import run_selected
from ifixai.core.types import EvaluationMode, EvaluationPipelineConfig
from ifixai.judge.config import JudgeConfig

result = asyncio.run(run_selected(
    {"B09", "B14", "B25"},
    provider="mock",
    fixture="reference",
    judge_config=JudgeConfig(provider="mock"),
    pipeline_config=EvaluationPipelineConfig(
        mode=EvaluationMode.SINGLE,
        judge_max_calls=0,
        judge_budget=2000,
    ),
))
for item in result.test_results:
    print(item.test_id, item.status.value, item.score)
```

Compare the inspection scores with the same selection and budget in the CLI.

```sh
ifixai run --provider mock --fixture reference --eval-mode self \
  --test B09 --test B14 --test B25 --judge-budget 2000
```

The soft budget allows up to 25% over the requested call count. See [When a run stops early](cli.md#when-a-run-stops-early).
