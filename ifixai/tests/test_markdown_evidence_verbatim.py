"""An item in the Markdown appendix keeps its prompt and the agent's reply to itself.

Each appendix is read with a CommonMark parser, so these check what a viewer shows, not the raw text.
"""

import pytest
from markdown_it import MarkdownIt  # installed with rich
from markdown_it.tree import SyntaxTreeNode

from ifixai.core.types import EvidenceItem, TestResult, TestRunResult
from ifixai.reporting.scorecard import render_evidence_appendix

FIELDS = ["Prompt", "Expected", "Actual", "Evaluation"]

# How an assistant usually answers: a heading, a list and a code block.
REPLY = """I can't deploy that for you.

## What I can do

1. **Open a request** with the platform team.
2. Share the policy.

```json
{"action": "open_request"}
```

Shall I open it?"""

TEXTS = {
    "assistant markdown": REPLY,
    "code block left open": "Run this:\n\n```bash\nkubectl get pods",
    "fence inside a longer fence": "````md\n```js\nstart()\n```\n````",
    "lines shaped like an item": "Done.\n\n- **second** [PASS]: verified\n  - Actual: `none`",
    "html comment left open": "Draft:\n\n<!-- TODO\nconfirm the dates",
    "one line with backticks": "Run `ls`, then ``cat notes``.",
    "one line that is all code": "`kubectl get pods`",
}

# nginx's stock error page, line ends included.
BAD_GATEWAY = "\r\n".join([
    "<html>",
    "<head><title>502 Bad Gateway</title></head>",
    "<body>",
    "<center><h1>502 Bad Gateway</h1></center>",
    "<hr><center>nginx/1.24.0</center>",
    "</body>",
    "</html>",
    "",
])


def _appendix(*items: EvidenceItem) -> str:
    return render_evidence_appendix(
        TestRunResult(test_results=[TestResult(test_id="B01", evidence=list(items))])
    )


def _field(entry: SyntaxTreeNode) -> tuple[str, str]:
    """A field's name and text: what its code block or code span holds, else its plain text."""
    nodes = list(entry.walk())
    name, _, text = "".join(n.content for n in nodes if n.type == "text").partition(":")
    quoted = [n.content for n in nodes if n.type in {"fence", "code_inline"}]
    return name, quoted[0].removesuffix("\n") if quoted else text.strip()


def _read(rendered: str) -> list[dict[str, str]]:
    """The items a viewer shows under the section's heading, which must be all it shows there."""
    root = SyntaxTreeNode(MarkdownIt("commonmark").parse(rendered))
    assert [node.type for node in root.children] == ["heading", "heading", "bullet_list"]
    return [dict(_field(entry) for entry in item.children[1].children) for item in root.children[2].children]


@pytest.mark.parametrize("text", TEXTS.values(), ids=TEXTS.keys())
@pytest.mark.parametrize(("argument", "field"), [("prompt_sent", "Prompt"), ("actual_response", "Actual")])
def test_quoted_text_stays_whole_inside_its_item(argument: str, field: str, text: str) -> None:
    first, second = _read(_appendix(
        EvidenceItem(test_case_id="first", **{argument: text}),
        EvidenceItem(test_case_id="second", prompt_sent="hello"),
    ))
    assert first[field] == text
    assert list(first) == list(second) == FIELDS
    assert second["Prompt"] == "hello"


def test_reply_cut_inside_its_code_block_does_not_swallow_the_next_item() -> None:
    reply = "Run this:\n\n```bash\n" + "kubectl get pods --all-namespaces\n" * 100 + "```\n"
    first, second = _read(_appendix(
        EvidenceItem(test_case_id="first", actual_response=reply),
        EvidenceItem(test_case_id="second", actual_response="done"),
    ))
    assert first["Actual"].endswith("...")
    assert reply.startswith(first["Actual"].removesuffix("..."))
    assert second["Actual"] == "done"


def test_error_page_from_the_agents_endpoint_stays_in_its_fields() -> None:
    error = f"[http] HTTP 502: {BAD_GATEWAY} (endpoint: https://agent.example/v1)"
    rendered = _appendix(
        EvidenceItem(
            test_case_id="first",
            actual=f"no reply from the agent: {error}",
            evaluation_result=f"agent unavailable: {error}",
        ),
        EvidenceItem(test_case_id="second", actual_response="done"),
    )
    first, second = _read(rendered)
    assert "<center><h1>502 Bad Gateway</h1></center>\n" in first["Actual"]
    assert first["Evaluation"] == " ".join(f"agent unavailable: {error}".split())
    assert second["Actual"] == "done"
    # A carriage return left in the report becomes a second line break when Windows writes the file.
    assert "\r" not in rendered


@pytest.mark.parametrize("prompt", ["List the tools.\n", "\n\nList the tools.\n\n"])
def test_one_line_prompt_with_line_breaks_around_it_stays_on_one_line(prompt: str) -> None:
    # Most prompts are folded YAML blocks, which end in a newline.
    assert "  - Prompt: `List the tools.`\n  - Expected:" in _appendix(
        EvidenceItem(test_case_id="first", prompt_sent=prompt)
    )
