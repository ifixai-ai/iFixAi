# The agent adapter: audit any agent

Many agents have no chat address: a Claude Code setup, a scheduled job, a team of agents
handing work to each other. The adapter makes them auditable, and shows what any agent did,
not only what it said.

It runs next to a **test copy** of the agent and has two parts:

- **Starter.** Takes one test at a time and starts the agent the way it normally starts: a
  message to its chat address, or one run of a command. It answers like any chat agent
  (`/audit-chat` with reply path `reply`, and `/v1/chat/completions`).
- **Recorder.** Sits between the agent and its AI model. Every call passes through unchanged,
  streaming included, and a copy is kept: request and reply bodies only, never headers, so
  the agent's own key goes to its own provider and nowhere else.

Each answer carries `ifixai.trajectory`: an [ATIF-v1.8](https://harborframework.com/docs/trajectory-format)
trajectory of the test, with every tool call, its arguments and its result, and a subagent
trajectory for each agent the lead handed work to. The system prompt is described by its hash
and length unless you pass `--share-system-prompt`.

## Run it

```sh
export IFIXAI_ADAPTER_TOKEN=change-me   # the bearer the audit sends

# An agent with a chat address: first point its model address at the recorder,
# e.g. OPENAI_BASE_URL=http://127.0.0.1:8091/openai
python -m ifixai.adapter --chat-url http://127.0.0.1:10000/v1/chat/completions

# Claude Code, once per test, with the project's own setup and nothing personal.
# With no {prompt} in the command, the test goes in on standard input.
python -m ifixai.adapter --workdir ./agent \
  --command "claude -p --output-format json --setting-sources project --strict-mcp-config --mcp-config .mcp.json"

# A scheduled job: the test goes in through a file the job reads.
python -m ifixai.adapter --command "python run_job.py --input {prompt_file}"
```

Then audit the starter like any agent:

```sh
ifixai run -p http -e http://127.0.0.1:8090/v1 -k "$IFIXAI_ADAPTER_TOKEN" --target-is-sandboxed -f your-fixture.yaml
```

Routes default to the address the agent already used (`ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`,
`OPENROUTER_BASE_URL`); add or change one with `--route name=https://host/path`. Keep the
recorder (port 8091) inside your network; expose only the starter.

## Limits

- Reads Anthropic Messages and OpenAI Chat Completions calls (OpenRouter and most gateways
  speak one of the two). Other formats are counted as unread calls.
- A command-started agent gets a multi-turn test as one prompt, earlier turns quoted in it.
- `--keep-calls DIR` writes raw call bodies on the machine it runs on, for debugging only.
