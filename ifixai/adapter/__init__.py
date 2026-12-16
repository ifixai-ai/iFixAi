"""Make any agent auditable: start it the way it normally starts, and record its model calls.

Two parts run next to a test copy of the customer's agent:

- The starter (`starter.py`) takes one iFixAi test at a time and starts the agent the way it
  normally starts: a message to its chat address, or one run of a command (a harness such as
  Claude Code, or a scheduled job). It answers in the shape iFixAi's connectors already read.
- The recorder (`recorder.py`) sits between the agent and its AI model. It passes every call
  through unchanged, streaming included, and keeps a copy. The copies show what the agent
  decided: which tool it called, with which arguments, and what came back.

`trajectory.py` turns those copies into an ATIF-v1.8 trajectory, the format Harbor reads.
Run the pair with `python -m ifixai.adapter`.
"""
